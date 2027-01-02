#!/usr/bin/env python3
"""Which tracks run into each other, and who plays the decay between them: the LMS plugin, the plan of the pipeline and
the hand-over at the end of a track. Needs Python, Perl and FFmpeg.

    python3 -m unittest tests.test_join_plan
"""

import base64
import contextlib
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.test_rule_table import PERL_PLUGIN
from tests.test_effect_schema import USUAL, pipe_constants, resolve, run_perl, web_constants
from dsp_app import effective_rules
from hifi_pipeline import gapless, join_ticket, lead_out, output_stages, route_context, settings

PERL_STARTS = PERL_PLUGIN + r"""
{ package Slim::Player::Song; use constant STATUS_READY => 0; use constant STATUS_PLAYING => 2; sub status { ${$_[0]} } }
{ package Slim::Player::StreamingController;
  sub songqueue { $_[0]{q} }
  sub activePlayers { @{$_[0]{players}} }
  sub playerTrackStarted { die "args" unless @_ == 3 && $_[1] eq 'client' && $_[2] == 42; return wantarray ? (5, 6) : 7 } }
my $c = bless {}, 'Slim::Player::StreamingController';
my $orig = $c->can('playerTrackStarted');
my @out;
for (1..2) {
    $p->initPlugin; $p->initPlugin;
    for my $case ([2,0,2], [3,0,2], [1,0,2], [2,1,2], [2,0,1], [2,2], [2], [3,0,2,2]) {
        my ($n, @q) = @$case;
        $c->{players} = [1..$n];
        $c->{q} = [map { bless \$_, 'Slim::Player::Song' } @q];
        push @out, [scalar $c->playerTrackStarted('client', 42), [$c->playerTrackStarted('client', 42)]];
    }
    $p->shutdownPlugin;
    die 'not restored' unless $c->can('playerTrackStarted') == $orig;
}
if ($ARGV[0] eq 'stack') {
    $p->initPlugin;
    my $inner = $c->can('playerTrackStarted');
    my $outer = sub { 10 + $inner->(@_) };
    *Slim::Player::StreamingController::playerTrackStarted = $outer;
    $p->shutdownPlugin;
    push @out, [$c->can('playerTrackStarted') == $outer ? 1 : 0, scalar $c->playerTrackStarted('client',42)];
    *Slim::Player::StreamingController::playerTrackStarted = $inner;  # second plugin unloads
    push @out, eval { scalar $c->playerTrackStarted('client',42) } // "$@";
}
print encode_json(\@out);
"""

# Playback as LMS drives it: a queue of songs, newest first, emptied by a skip. Before the next song starts, the pipeline
# claims the ticket of the one before it, unless the plugin has taken it away.
PERL_JOINS = r"""
use strict; use warnings; use JSON::PP; use MIME::Base64;
our (@LIST, $REPEAT, $PREFS, $STREAMING); $REPEAT = 0;
{ package Fake; our $AUTOLOAD; sub new { my $c = shift; bless {@_}, $c } sub can { 1 } sub DESTROY {}
  sub AUTOLOAD { my $k = $AUTOLOAD; $k =~ s/.*:://; $_[0]{$k} } }
{ package Group; our @ISA = 'Fake'; sub syncGroupActiveMembers { @{ $_[0]{members} } } }
sub Slim::Player::Playlist::repeat { $REPEAT } sub Slim::Player::Playlist::count { scalar @LIST }
sub Slim::Player::Playlist::track { $LIST[$_[1]] }
sub Slim::Player::Protocols::Volatile::pathFromFileURL { my $u = $_[1]; $u =~ s{\Atmp://}{}; $u }
{ package Prefs; sub client { $_[0] } sub get { $main::PREFS->{$_[1]} } }
sub Slim::Utils::Prefs::preferences { bless {}, 'Prefs' }
sub Slim::Player::ProtocolHandlers::handlerForURL { 'Handler' }
sub Slim::Player::Source::streamingSongIndex { $STREAMING }
{ package Slim::Player::ReplayGain;  # as in LMS 9.1, without playlists that repeat
  sub trackAlbumMatch { my $i = Slim::Player::Source::streamingSongIndex($_[1]); my $j = $i + $_[2]; my ($a, $b) = @main::LIST[$i, $j];
      $j >= 0 && $b && $a->albumid == $b->albumid && $a->tracknum + $_[2] == $b->tracknum }
  sub fetchGainMode { my ($c, $client, $song) = @_; my $t = $song->currentTrack; my $mode = $main::PREFS->{replayGainMode} or return undef;
      $song->currentTrackHandler;
      ($mode == 2 || $mode == 3 && ($c->trackAlbumMatch($client, -1) || $c->trackAlbumMatch($client, 1))) ? $t->album_gain : $t->replay_gain } }
use Plugins::HiFiDSPCaps::GaplessJoin;
local $/; my $in = JSON::PP->new->utf8(1)->decode(<STDIN>);
$PREFS = $in->{prefs};
my ($n, $sid) = (0, 0);
my %track = map { my %t = %$_; utf8::encode($t{path}); utf8::encode($t{url} //= "file:///$t{tag}"); ($t{tag} => Fake->new(id => ++$n, %t)) } @{ $in->{tracks} };
my $ctl = Fake->new(songqueue => []);
my $client = Group->new(id => '02:00:00:00:00:01', controller => $ctl); $client->{master} = $client;
$client->{members} = [$client, map { Fake->new() } 1 .. 2];
@Slim::Networking::Slimproto::status{ @{ $client->{members} } } = map { { output_buffer_size => $_ } } @{ $in->{buffers} };
my (@out, @gains, @buffers, %sid);
for my $step (@{ $in->{steps} }) {
    my ($do, $list, $index, $start, $elapsed, $length) = @$step;
    my $queue = $ctl->{songqueue};
    @$ctl{qw(playingSongElapsed playingSongDuration)} = ($elapsed // 0, @$queue ? $queue->[0]{duration} : 60);
    @LIST = map { $track{$_} } @$list;
    $REPEAT = $do eq 'repeat' ? 1 : 0;
    if ($do eq 'prefs') { $PREFS = $start; _gjQueueChanged($client); next }
    if ($do eq 'edit' || $do eq 'repeat') { $queue->[0]{index} = $index; _gjQueueChanged($client); next }
    @$queue = () if $do eq 'skip';
    shift @$queue if $do eq 'swap';  # the song being sent is taken out, the one before it has not finished yet
    my $song = $do eq 'again' ? $queue->[0] : Fake->new(index => $index, currentTrack => $LIST[$index], duration => $length // 60);
    if ($do ne 'again') {
        if (@$queue) { my $t = "$ENV{HIFI_TELEMETRY_DIR}/join_" . $sid{$queue->[0]}; rename($t, "$t.done") }
        unshift @$queue, $song;
    }
    splice @$queue, 2;
    $STREAMING = $song->index;
    $sid{$song} = sprintf('%032x', ++$sid);
    my $options = _gjOptions($client, $song, $start, $sid{$song});
    my %o = $options =~ /--(prev|next)-track (\S+)/g;
    my %id = $options =~ /--(prev-stream|join-ticket) (\S+)/g;
    die "wrong ids: $options" if ($id{'prev-stream'} // '') ne ($o{prev} ? $sid{$queue->[1]} : '') || ($id{'join-ticket'} // '') ne ($o{next} ? $sid{$song} : '');
    push @gains, $options =~ /--prev-gain (\S+)/;
    push @buffers, $options =~ /--player-buffer (\d+)/;
    push @out, { map { my ($t, $span) = split /:/, $o{$_}; $t =~ tr{-_}{+/}; $_ => decode_base64($t) . ($span ? "|$span" : '') } keys %o };
}
opendir(my $dir, $ENV{HIFI_TELEMETRY_DIR}); my $left = grep { /\Ajoin_/ } readdir $dir;
print JSON::PP->new->latin1(1)->encode([\@out, $left, \@gains, \@buffers]);
"""


class JoinPlanTest(unittest.TestCase):
    def test_sync_start_only_ignores_an_unstreamed_next_song(self):
        one_run = [[None, []]] * 2 + [[7, [5, 6]]] * 6
        self.assertEqual(run_perl("starts", code=PERL_STARTS), one_run * 2)
        self.assertEqual(run_perl("stack", code=PERL_STARTS)[-2:], [[1, 17], 7])

    def plugin_joins(self, steps, buffers=(), **prefs):
        """What the plugin passes for each song that starts, as (previous, next) with the first letter of the file name."""
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as tickets:
            def track(tag, name=None, **other):
                path = Path(tmp) / f"{name or tag} [专辑] $x$ 'q'.flac"
                path.touch()
                return {"tag": tag, "path": str(path), "albumid": 7, "tracknum": ord(tag) - 96, "content_type": "flc", "samplerate": 44100,
                        "replay_gain": -3, "album_gain": -5, **other}

            tracks = [track("a"), track("b", replay_gain=-4), track("c", tracknum=9)] + [
                track("d", samplerate=96000), track("e", content_type="dsf"), track("f", url="https://x/f"), track("g", path="/nowhere/g"),
                track("h", albumid=8, album_gain=-9), track("i", samplerate=None),
                track("p", "x", url="file:///x#0-61.25"), track("q", "x", url="file:///x#61.25-200"),
                track("v", url=f"tmp://{tmp}/v [专辑] $x$ 'q'.flac", path=None)]
            got, left, self.gains, self.buffers = run_perl(
                "joins", {"tracks": tracks, "steps": steps, "prefs": prefs, "buffers": buffers}, PERL_JOINS, HIFI_TELEMETRY_DIR=tickets)
        short = [tuple(Path(g.get(side, "")).name[:1] + g.get(side, "").partition("|")[2] for side in ("prev", "next")) for g in got]
        self.assertLessEqual(left, 2)
        return short

    def test_plugin_joins_tracks_that_play_into_each_other(self):
        abc = ["a", "b", "c"]
        for steps, want in (
            ([("play", abc, 0, 0), ("play", abc, 1, 0), ("play", abc, 2, 0)], [("", "b"), ("a", "c"), ("b", "")]),
            ([("play", abc, 0, 0), ("skip", abc, 1, 0), ("play", abc, 2, 0)], [("", "b"), ("", "c"), ("b", "")]),
            ([("play", abc, 0, 0), ("again", abc, 0, 12.5), ("play", abc, 1, 0), ("again", abc, 1, 30)], [("", "b"), ("", "b"), ("a12.5-", "c"), ("", "c")]),  # where a was played from
            ([("play", ["q", "a"], 0, 1.125), ("play", ["q", "a"], 1, 0)], [("", "a"), ("x62.375-200", "")]),
            ([("play", ["a", "h"], 0, 0), ("play", ["a", "h"], 1, 0)], [("", "h"), ("a", "")]),
            ([("play", ["a", "v"], 0, 0), ("play", ["a", "v"], 1, 0)], [("", "v"), ("a", "")]),
            ([("play", ["p", "q", "a"], 0, 0), ("play", ["p", "q", "a"], 1, 0), ("play", ["p", "q", "a"], 2, 0)],
             [("", "x61.25-200"), ("x0-61.25", "a"), ("x61.25-200", "")]),
            *(([("play", ["c", other], 0, 0), ("play", ["c", other], 1, 0)], [("", ""), ("", "")]) for other in "defgi"),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(self.plugin_joins(steps), want)

    def test_the_pipeline_hears_of_the_smallest_buffer(self):
        for buffers, least in (((), 0), ((4194304,), 4194304), ((67108864, 3527424, 4194304), 3527424), ((0, 4194304), 4194304)):
            with self.subTest(buffers=buffers):
                self.assertEqual(self.plugin_joins([("play", ["a", "b"], 0, 0), ("play", ["a", "b"], 1, 0)], buffers), [("", "b"), ("a", "")])
                self.assertEqual(self.buffers, [str(least)])

    def test_a_player_with_a_small_buffer_gets_whole_tracks(self):
        """The next conversion would not be ready in time, so nothing is left to it; what has been left already is still played."""
        on = {"enabled": True}
        room, tube, dac, worn = {"brir": on}, {"tube_300b": on}, {"r2r_dac": on}, {"turntable_vinyl": {**on, "defects": 0.35}}
        for effects, needed in (({}, 1), (room, 1), (tube, 1), ({**room, **tube}, 2), ({**room, **tube, **dac}, 3), (worn, 3), ({**room, **worn}, 4)):
            with self.subTest(effects=effects), self.joins(effects, {"/me": self.GOOD, "/a": self.GOOD, "/b": self.GOOD}) as (join, *_):
                for sec, joined in ((0.99 * needed, False), (needed, True), (math.inf, True)):
                    j = join("/a", "/b", player_sec=sec)
                    self.assertEqual((j.prev is not None, j.next is not None), (True, joined))
                # However much it holds, it asks for the next track only when this one begins to sound.
                for end, joined in ((2 + 0.99 * needed, False), (2 + needed, True)):
                    self.assertEqual(join("/a", "/b", own=f"/me:2-{end}", player_sec=60).next is not None, joined)
                for stop, fits in ((2.52 + needed, True), (2.52 + needed - 1 / 44100, False)):
                    self.assertEqual(join("/a", "/b", own=f"/me:2.52-{stop:.12f}", player_sec=60).next is not None, fits)
                self.assertIsNotNone(join("/a", "/b", own="/me:2-2.5").next)
        with mock.patch.object(gapless, "query_tail", lambda fx, plan: 13 * plan.out_rate), \
                self.joins({}, {"/me": self.GOOD, "/b": self.GOOD}, replace(resolve({}), conv_wav="/r.wav")) as (join, *_):  # however long a room correction is
            self.assertEqual([join("", "/b", player_sec=sec).next is not None for sec in (0.99, 1)], [False, True])
        plan = mock.Mock(is_441_input=True, out_rate=705600)
        for out_fmt, effects, frames in (("wav", {}, 705600), ("flc", {}, 705600), ("mp3", {}, 44100), ("dsf", {}, 176400),
                                         ("dsf", {"wta_upsampler": {"enabled": True, "mode": "dsd512"}}, 1411200)):
            self.assertEqual(output_stages.frames_per_second(resolve(effects), plan, out_fmt, 0), frames)
        self.assertEqual(output_stages.dsd_rate_for(resolve({"wta_upsampler": {"enabled": True, "mode": "dsd512"}}), plan, 384000), 11289600)
        self.assertEqual(output_stages.dsd_rate_for(resolve({}), plan, 44100), 0)

    def test_mp3_buffer_follows_the_encoder_rate(self):
        for source, cap, wire in ((32000, 0, 48000), (22050, 768000, 48000), (11025, 44100, 44100),
                                  (16000, 32000, 32000), (44100, 48000, 44100)):
            with self.subTest(source=source, cap=cap):
                plan = mock.Mock(out_rate=source)
                self.assertEqual(output_stages.frames_per_second(resolve({}), plan, "mp3", cap), wire)

    def test_mp3_keeps_to_the_bitrate_of_the_player(self):
        plan = mock.Mock(out_rate=44100, out_bits=24)
        rest = dict(file_path="/a.flac", in_fmt="flc", detected_fmt="flc", in_bits=16, in_channels=2, is_big_endian_pcm=False,
                    player_max_rate=0, raw_rate=44100, total_src_samples=0, start_sec="", end_sec="", temp_files=[])
        for given, wanted in (({}, "320k"), ({"mp3_kbps": 128}, "128k")):
            command = output_stages.build_output_stage(resolve({}), plan, out_fmt="mp3", **rest, **given).stage_cmd
            self.assertEqual(command[command.index("-b:a") + 1], wanted)

    def test_decay_is_neither_lost_nor_played_twice_when_the_queue_changes(self):
        """A track without --prev-track after it has played its decay itself, because its ticket was taken away in time."""
        ab, only = ["a", "b"], [("", "b"), ("", "")]
        for steps, want in (
            ([("play", ab, 0, 0), ("edit", ["a", "c", "b"], 0), ("play", ["a", "c", "b"], 1, 0)], [("", "b"), ("", "b")]),
            ([("play", ab, 0, 0), ("edit", ["a"], 0), ("play", ["a", "d"], 1, 0)], only),
            ([("play", ab, 0, 0), ("repeat", ab, 0), ("play", ab, 0, 0)], [("", "b"), ("", "b")]),
            ([("play", ab, 0, 0), ("edit", ["a"], 0), ("edit", ab, 0), ("play", ab, 1, 0)], [("", "b"), ("a", "")]),
            ([("play", ab, 0, 0), ("edit", ["c", "a", "b"], 1), ("play", ["c", "a", "b"], 2, 0)], [("", "b"), ("a", "")]),
            # Changed only after the end of the first track had gone out without its decay: whatever follows plays it.
            ([("play", ab, 0, 0), ("play", ["a", "c"], 1, 0)], [("", "b"), ("a", "")]),
            ([("play", ab, 0, 0), ("play", ["a", "d"], 1, 0)], [("", "b"), ("a", "")]),
            # Changed when b has been sent already, with that decay: c needs it again, unless b has begun to sound.
            ([("play", ab, 0, 0), ("play", ab, 1, 0), ("swap", ["a", "c"], 1, 0, 59.9)], [("", "b"), ("a", ""), ("a", "")]),
            ([("play", ab, 0, 0), ("play", ab, 1, 0), ("swap", ["a", "c"], 1, 0, 60)], [("", "b"), ("a", ""), ("", "")]),
            ([("play", ab, 0, 0), ("play", ab, 1, 0), ("again", ab, 1, 0, 60)], [("", "b"), ("a", ""), ("a", "")]),
        ):
            with self.subTest(steps=steps):
                self.assertEqual(self.plugin_joins(steps), want)

    def test_only_tracks_with_the_same_gain_on_the_player_are_joined(self):
        """b follows a on the album but has another gain of its own; c is out of order there; h is from another album."""
        for mode, joined in ((0, "bch"), (1, "ch"), (2, "bc"), (3, "bch")):  # 3: by album only beside each other
            for second in "bch":
                with self.subTest(mode=mode, second=second):
                    got = self.plugin_joins([("play", ["a", second], 0, 0)], replayGainMode=mode)
                    self.assertEqual(got, [("", second if second in joined else "")])
        got = self.plugin_joins([("play", ["a", "b"], 0, 0), ("edit", ["a", "h", "b"], 0), ("play", ["a", "h", "b"], 1, 0)], replayGainMode=3)
        self.assertEqual(got, [("", "b"), ("", "")])

    def test_tracks_that_fade_into_each_other_are_not_joined(self):
        for smart, second, joined in ((0, "b", False), (1, "b", True), (1, "h", False)):
            with self.subTest(smart=smart, second=second):
                got = self.plugin_joins([("play", ["a", second], 0, 0)], transitionType=1, transitionSmart=smart)
                self.assertEqual(got, [("", second if joined else "")])

    def test_changes_of_gain_and_fading_while_a_track_plays(self):
        ab, fade = ["a", "b"], {"transitionType": 1}
        before_end = [("play", ab, 0, 0), ("prefs", ab, 0, fade), ("play", ab, 1, 0)]
        self.assertEqual(self.plugin_joins(before_end), [("", "b"), ("", "")])
        self.assertEqual(self.plugin_joins([*before_end[:2], ("prefs", ab, 0, {}), before_end[2]]), [("", "b"), ("a", "")])
        self.assertEqual(self.plugin_joins([before_end[0], ("prefs", ab, 0, {"replayGainMode": 1}), before_end[2]]), [("", "b"), ("", "")])
        # From here on, the first track has already gone out without its decay when another one is put behind it.
        late = [("play", ["a", "c"], 0, 0), ("play", ab, 1, 0)]
        self.assertEqual(self.plugin_joins(late, replayGainMode=1), [("", "c"), ("a", "")])
        self.assertEqual(self.gains, ["1.00"])  # a at -3 dB, b at -4 dB
        self.assertEqual(self.plugin_joins([("play", ab, 0, 0), ("play", ["a", "h"], 1, 0)], transitionType=1, transitionSmart=1), [("", "b"), ("", "")])

    def test_neighbours_survive_the_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "01 [专辑] $FILE$ 'é'.flac"
            path.touch()
            token = base64.urlsafe_b64encode(str(path).encode()).decode().rstrip("=")
            self.assertEqual(gapless.parse_neighbour(token), gapless.Neighbour(str(path)))
            self.assertEqual(gapless.parse_neighbour(token + ":2e-05-"), gapless.Neighbour(str(path), "0.00002"))
            self.assertEqual(gapless.parse_neighbour(token + ":1.125-"), gapless.Neighbour(str(path), "1.125"))
            self.assertEqual(gapless.parse_neighbour(token + ":61.25-200"), gapless.Neighbour(str(path), "61.25", "200"))
            self.assertEqual(gapless.parse_neighbour(token + ":2.17333333333333-61.66666666666667"),
                             gapless.Neighbour(str(path), "2.173333333333", "61.666666666666"))
            for bad in ("", "a", "====", "!!", token + ":", token + ":1", token + ":1-x", token + ":1-1", token + ":2-1.5", token + ":1-1.0000000000001", base64.urlsafe_b64encode(b"relative.flac").decode(),
                        base64.urlsafe_b64encode(b"/nowhere/x.flac").decode(), base64.urlsafe_b64encode(tmp.encode()).decode()):
                self.assertIsNone(gapless.parse_neighbour(bad), bad)

    @staticmethod
    def other_plan(rate, fmt, *_):
        """Conversion of a track of another kind; in these tests DSD is played 1.5 dB louder, by dsd-plus."""
        dsd = fmt == "dsf"
        rate = 176400 if dsd else rate
        return mock.Mock(is_dsd_input=dsd, dsd_plus_active=dsd, declip_active=False, use_f32_input=False, surround="", in_layout=(), in_peak=1.0, dec_rate=rate, measured_rate=rate, ratio=1, out_rate=rate,
                         effective_headroom_db=-3.0 if dsd else -4.5)

    @contextlib.contextmanager
    def joins(self, effects, tracks, fx=None, other=None, **plan):
        """plan_join for a track `/me`, with the neighbours' headers taken from `tracks` and tickets in a private place."""
        fx = fx or resolve(effects)
        plan = mock.Mock(**{"is_dsd_input": False, "dsd_plus_active": False, "dec_rate": 44100, "ratio": 1, "out_rate": 44100, "declip_active": False, "use_f32_input": False, "surround": "", "in_layout": (), "in_peak": 1.0,
                            "effective_headroom_db": -4.5, **plan})
        plan.measured_rate = plan.dec_rate
        me = tracks["/me"]

        def probe(path, _fmt):
            t = tracks[path]
            return t["rate"], t["preemph"], t["dst"], t["fmt"], t["samples"], False, t["ok"], t["channels"]

        def join(prev="", next_="", fixed=False, own="/me", ticket="", **more):
            return gapless.plan_join(fx, plan, own=gapless.parse(own), prev=gapless.parse(prev), next_=gapless.parse(next_), raw_rate=me["rate"], has_preemph_tag=me["preemph"],
                                     is_dst_compressed=me["dst"], src_channels=me["channels"], total_samples=me["samples"], ticket_id=ticket, fixed_length=fixed,
                                     route=lambda *track: (other or fx, self.other_plan(*track)), **more)

        def parse(text):
            path, _, span = text.partition(":")
            return gapless.Neighbour(path, *(span.split("-") if span else ())) if path else None

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gapless, "parse", parse, create=True), \
                mock.patch.object(gapless, "probe_audio_meta_with_channels", probe), mock.patch.object(gapless, "probe_duration", lambda p: tracks[p].get("seconds", 20.0)), \
                mock.patch.object(join_ticket, "_telemetry_dir", lambda: tmp):
            yield join, fx, plan, Path(tmp)

    GOOD = {"ok": True, "rate": 44100, "preemph": False, "dst": False, "fmt": "flc", "samples": 441000, "channels": 2}

    def test_only_tracks_of_the_same_kind_are_announced(self):
        good = self.GOOD
        for change, joined in (({}, True), ({"samples": 0}, True), ({"channels": 1}, True), ({"ok": False}, False), ({"rate": 48000}, False),
                               ({"preemph": True}, False), ({"dst": True}, False), ({"fmt": "dsf"}, False)):
            with self.subTest(change=change), self.joins({}, {"/me": good, "/b": {**good, **change}}) as (join, *_):
                self.assertEqual(join(next_="/b").next is not None, joined)
        with self.joins({"declip_restore": {"enabled": True}}, {"/me": good, "/b": good, "/mono": {**good, "channels": 1}}) as (join, *_):
            self.assertIsNotNone(join(next_="/b").next)
            self.assertIsNone(join(next_="/mono").next)
        for seconds, own, joined in ((20.0, "/me", True), (0.0, "/me", False), (0.0, "/me:0-5", True)):  # the next conversion has to find the end
            with self.subTest(seconds=seconds, own=own), self.joins({}, {"/me": {**good, "samples": 0, "seconds": seconds}, "/b": good}) as (join, *_):
                self.assertEqual(join(next_="/b", own=own).next is not None, joined)

    def test_a_long_room_correction_hears_all_that_it_still_plays(self):
        """The engine tells how long that is, at the rate of the track before. It takes no more than 16 seconds."""
        long, asked = {**self.GOOD, "samples": 30 * 44100}, []

        def tail(_fx, plan):
            asked.append(plan.out_rate)
            return None if seconds is None else int(seconds * plan.out_rate)

        for room in ("/r.wav", ""):
            for seconds, begin in ((None, 27), (0, 27), (2, 27), (2.5, 26.5), (6, 23), (14, 15), (60, 15)):
                with self.subTest(seconds, room=room), mock.patch.object(gapless, "query_tail", tail), \
                        self.joins({}, {"/me": long, "/a": long, "/other": {**long, "rate": 96000, "samples": 30 * 96000}, "/short": self.GOOD}, replace(resolve({}), conv_wav=room)) as (join, *_):
                    for path, ends, rate in (("/a", 30, 44100), ("/other", 30, 96000), ("/short", 10, 44100)):
                        asked.clear()
                        command = join(prev=path).lead_in_cmd
                        want = max(0, (begin if room else 29) - 30 + ends)
                        self.assertEqual(float(command[command.index("-ss") + 1]) if "-ss" in command else 0, want)
                        self.assertEqual(asked, [rate] if room else [])

    def test_whatever_was_heard_before_is_continued(self):
        """The track before has ended without its decay, so it takes part even if the queue brought something else."""
        good = self.GOOD
        for change, begin, rate in (({}, "9.000000", 0), ({"channels": 1}, "9.000000", 0), ({"rate": 96000}, "3.593750", 96000), ({"samples": 0}, "19.000000", 0),
                                    ({"fmt": "dsf", "rate": 2822400, "samples": 28224000}, "9.000000", 176400)):
            with self.subTest(change=change), self.joins({}, {"/me": good, "/a": {**good, **change}}) as (join, fx, plan, _box):
                j = join(prev="/a")
                cmd = j.lead_in_cmd
                self.assertEqual((cmd[0], cmd[cmd.index("--start" if "fmt" in change else "-ss") + 1]), (pipe_constants.DSD_PLUS if "fmt" in change else "ffmpeg", begin))
                self.assertNotIn("-af", cmd)  # decoded as in its own conversion, whatever this one needs
                told = gapless.converted_as(j, fx, plan, "flc", "1,0,na,-18,na,off")
                self.assertEqual(bool(told), rate > 0)
                if told:
                    its = told[1].split("\x1f")
                    self.assertEqual([its[its.index(name) + 1] for name in ("--in-rate", "--ratio", "--headroom", "--loudness-match")], [str(rate), "1", "-4.5", "1,0,na,-18,na,off"])
        sox = {"is_dsd_input": True, "dsd_plus_active": False, "dec_rate": 176400}
        dsd = {**good, "fmt": "dsf", "rate": 2822400, "samples": 28224000}
        with self.joins({}, {"/me": dsd, "/a": good, "/b": dsd}, **sox) as (join, *_):
            j = join("/a", "/b")
            self.assertEqual((j.lead_in_cmd[0], j.next), ("ffmpeg", None))

    def test_a_track_of_20_ms_or_less_leaves_nothing_to_the_next_one(self):
        for samples, moved in ((882, 0), (883, 1)):
            tracks = {"/me": {**self.GOOD, "samples": samples}, "/a": {**self.GOOD, "samples": samples}, "/b": self.GOOD}
            with self.subTest(samples=samples), self.joins({}, tracks, ratio=4, is_441_input=True, out_bits=32, out_rate=176400) as (join, fx, plan, _box):
                self.assertEqual(join("/a").prev_short, not moved)
                for prev, next_, more in (("/a", "", moved), ("", "/b", -moved), ("/a", "/b", 0)):
                    j = join(prev, next_)
                    out = output_stages.build_output_stage(
                        fx, plan, file_path="/me", out_fmt="dsf", in_fmt="flc", detected_fmt="flc", in_bits=16, in_channels=2, is_big_endian_pcm=False,
                        player_max_rate=0, raw_rate=44100, total_src_samples=samples, start_sec="", end_sec="", temp_files=[],
                        joined_prev=j.prev is not None, prev_short=j.prev_short, joined_next=j.next is not None)
                    self.assertEqual(out.patch_dsf_bits, (samples + more * 882) * 64)

    def test_edges_of_whole_files_and_cue_tracks(self):
        tracks = {"/me": self.GOOD, "/a": self.GOOD, "/c": self.GOOD}
        for effects, peq_file, begin in (({}, "", 9), ({"brir": {"enabled": True}}, "", 7), ({"peq": {"enabled": True}}, "", 9), ({"peq": {"enabled": True}}, "/peq.txt", 7)):
            fx = replace(resolve(effects), peq_file=peq_file)  # not whatever this machine has installed
            with self.subTest(effects=effects, peq_file=peq_file), self.joins(effects, tracks, fx=fx) as (join, *_):
                j = join("/a", "/c")
                self.assertEqual(j.lead_in_cmd[j.lead_in_cmd.index("-ss") + 1], f"{begin}.000000")
                self.assertNotIn("-af", j.lead_in_cmd)
                self.assertNotIn("-ss", j.lead_out_cmd)
                self.assertEqual(j.lead_out_cmd[j.lead_out_cmd.index("-af") + 1], "atrim=end_sample=44100,asetpts=N/SR/TB")
        tube = {"enabled": True, "r_out": 43.0, "load": "custom"}  # a resonance that no headphone has goes on for seconds
        for load, begin in (({}, 9.0), ({"load": "hd660s"}, 9.0), ({"r_out": 1.0, "load_ohms": 16.0, "peak_ohms": 2000.0, "peak_hz": 20.0}, 7.7391)):
            with self.subTest(load=load), self.joins({"otl_hd820": {**tube, **load}}, tracks) as (join, *_):
                cmd = join("/a").lead_in_cmd
                self.assertAlmostEqual(float(cmd[cmd.index("-ss") + 1]), begin, delta=1e-3)
        with self.joins({}, tracks) as (join, *_):
            j = join("/me:2.5-61.25", "/me:200-200.4")

            def part(cmd):
                return cmd[cmd.index("-ss") + 1], cmd[cmd.index("-af") + 1]

            self.assertEqual(part(j.lead_in_cmd), ("60.250000", "atrim=end_sample=44100,asetpts=N/SR/TB"))
            self.assertEqual(part(j.lead_out_cmd), ("200", "atrim=end_sample=17640,asetpts=N/SR/TB"))
            j = join("/me:61-61.25")
            self.assertEqual(part(j.lead_in_cmd), ("61.000000", "atrim=end_sample=11025,asetpts=N/SR/TB"))

    def test_dsd_decoders_know_both_sides_of_a_join(self):
        """Each DSD decoder looks a little across the join, whichever of the two tracks it was started for."""
        dsd = {**self.GOOD, "fmt": "dsf", "rate": 2822400, "samples": 28224000}

        def beside(cmd):
            return {o: cmd[cmd.index(o) + 1] for o in ("--prev", "--next") if o in cmd}

        with self.joins({}, {p: dsd for p in ("/me", "/a", "/c")}, is_dsd_input=True, dsd_plus_active=True, dec_rate=176400) as (join, *_, box):
            for own, prev, next_, sees, lead_in, lead_out in (
                ("/me", "/a", "/c", ("/a", "/c"), {"--next": "/me"}, {"--prev": "/me"}),
                ("/me:0-5", "/a", "/me:5-9", ("/a", ""), {"--next": "/me"}, {}),
                ("/me:5-9", "/me:0-5", "/c", ("", ""), {}, {}),
                ("/me", "/me", "/me", ("/me", "/me"), {"--next": "/me"}, {"--prev": "/me"}),  # the same file again
            ):
                with self.subTest(own=own):
                    j = join(prev, next_, own=own)
                    self.assertEqual((j.prev_path, j.next_path), sees)
                    (box / f"join_{'0' * 32}").touch()  # with a ticket, something else may still follow
                    self.assertEqual(join(prev, next_, own=own, ticket="0" * 32).next_path, "")
                    self.assertEqual((beside(j.lead_in_cmd), beside(j.lead_out_cmd)), (lead_in, lead_out))

    def test_only_matching_dsd_tracks_share_bits_with_the_decoder(self):
        dsd = {**self.GOOD, "fmt": "dsf", "rate": 2822400, "samples": 28224000}
        for other in (self.GOOD, {**dsd, "rate": 5644800, "samples": 56448000}):
            with self.subTest(prev=other["rate"]), self.joins({}, {"/me": dsd, "/a": other}, is_dsd_input=True, dsd_plus_active=True, dec_rate=176400) as (join, *_):
                j = join("/a")
                self.assertTrue(j.lead_in_cmd)
                self.assertEqual(j.prev_path, "")
                self.assertNotIn("--next", j.lead_in_cmd)

    def test_dsd_ending_inside_a_byte_only_shares_decoded_audio(self):
        whole = {**self.GOOD, "fmt": "dsf", "rate": 2822400, "samples": 4515840}
        partial = {**whole, "samples": 4515837}
        for before, after, share in ((partial, whole, False), (whole, partial, True)):
            for me in (before, after):
                with self.joins({}, {"/me": me, "/a": before, "/b": after}, is_dsd_input=True, dsd_plus_active=True, dec_rate=176400) as (join, *_):
                    j = join(next_="/b") if me is before else join(prev="/a")
                    self.assertTrue(j.lead_in_cmd or j.lead_out_cmd)
                    self.assertEqual(bool(j.next_path or j.prev_path), share)
                    self.assertEqual("--next" in j.lead_in_cmd or "--prev" in j.lead_out_cmd, share)

    def test_tickets_are_claimed_at_once_when_the_length_is_promised(self):
        with self.joins({}, {"/me": self.GOOD, "/b": self.GOOD}) as (join, _fx, _plan, box):
            sid = "0" * 32
            ticket = box / f"join_{sid}"
            self.assertEqual((join(next_="/b").ticket, join(next_="/b", fixed=True).next is None), ("", False))  # started by hand
            ticket.touch()
            self.assertEqual(join(next_="/b", ticket=sid).ticket, str(ticket))
            self.assertTrue(ticket.exists())
            self.assertIsNotNone(join(next_="/b", fixed=True, ticket=sid).next)
            self.assertEqual([p.suffix for p in box.iterdir()], [".done"])
            join_ticket.give_back(str(ticket))
            self.assertEqual([p.suffix for p in box.iterdir()], [".off"])
            self.assertIsNone(join(next_="/b", fixed=True, ticket=sid).next)
            self.assertEqual(join(next_="/b", ticket=sid).ticket, str(ticket))  # settled at the end
            (box / f"join_{sid}.off").unlink()
            for fixed in (False, True):
                self.assertIsNone(join(next_="/b", fixed=fixed, ticket=sid).next)  # nowhere to note the room

    def test_forgotten_tickets_are_removed_after_a_day(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(route_context, "_telemetry_dir", lambda: tmp):
            names = [f"join_{n:032x}{end}" for n, end in enumerate(("", ".off", ".claimed", ".done", ".other"))]
            for hours, left in ((23, names), (25, names[4:])):
                for name in names:
                    (Path(tmp) / name).touch()
                    os.utime(Path(tmp) / name, (time.time() - 3600 * hours,) * 2)
                route_context.prune_stale_stream_files()
                self.assertEqual(sorted(p.name for p in Path(tmp).glob("join_*")), sorted(left))

    def test_ticket_is_kept_only_if_the_next_track_was_handed_over(self):
        code = "import sys; sys.stdout.buffer.write(bytes(eval(sys.argv[1])))"
        mine = self.profile(brir={"enabled": True, "room": "custom", "wav_file": "room.wav"}, camilladsp={"enabled": True})  # the latter without a file
        presets = {"mine": mine, "other": self.profile(db=-6)}
        for size, change, ends in ((200000, "", ".done"), (200000, "track", ""), (4, "", ".off"), (9, "", ".off"), (0, "", ".off"), ("8/0", "", ".off"), (200000, "gone", ".off"), (200000, "reader", ".off"),
                                   (200000, {"presets": {**presets, "other": {}}}, ".done"), (200000, {"presets": {**presets, "mine": {**mine, "headroom_db": -4.0}}}, ""),
                                   (200000, {"presets": presets, "device_bindings": {"A": "other"}}, ""), (200000, {"presets": presets, "device_bindings": {"b": "other"}}, ".done"),
                                   (200000, "room", ""), (200000, None, ""), (200000, "level", ".done")):
            with self.subTest(size=size, change=change), self.installed() as box:
                ticket, profiles, track = box / "join_x", box / "profiles.json", box / "track.flac"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=r=44100:a=0.1:d=2:seed=1", "-ac", "2", track], check=True)
                ticket.touch()
                profiles.write_text(json.dumps({"version": 15, "default_preset": "mine", "presets": presets}))
                now = settings.Settings.read(settings.Order("a", "", "", "flc", 16, 0))
                noted = lead_out.note(now, str(track), (44100, "flc", False, False, 2))
                decoded, decoding = os.pipe()
                cmd = [sys.executable, "-I", lead_out.__file__, str(decoded), ticket, noted, sys.executable, "-c", code, str(size)]
                with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(decoded,)) as helper:
                    os.close(decoded)
                    self.assertTrue(ticket.exists())
                    if change is None or isinstance(change, dict):
                        profiles.write_text(json.dumps(change and {"version": 15, "default_preset": "mine", **change}, indent=1))
                    elif change == "room":
                        (box / "room.wav").write_bytes(b"large")
                    elif change == "track":
                        track.write_bytes(track.read_bytes()[:5000])
                    elif change == "gone":
                        ticket.rename(box / "join_x.off")
                    elif change == "level":
                        join_ticket.write_level(str(ticket), -7.25)
                    elif change == "reader":
                        helper.stdout.close()
                    os.close(decoding)
                    got = 0 if helper.stdout.closed else len(helper.stdout.read())
                    self.assertNotIn(b"is not there", helper.stderr.read())  # the track itself has said it
                self.assertEqual((helper.returncode, got), (0, size if ends == ".done" else 0))
                self.assertEqual([p.name for p in box.glob("join_*")], ["join_x" + ends])

    def test_a_ticket_tells_how_loud_its_track_is_played(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(join_ticket, "_telemetry_dir", lambda: tmp):
            sid = "1" * 32
            ticket = join_ticket.ticket_path(sid)
            self.assertIsNone(join_ticket.level_of(sid))
            for state in ("", ".off", ".done"):
                Path(ticket + state).touch()
                Path(ticket + state).rename(ticket + ".done")
                self.assertIsNone(join_ticket.level_of(sid))
                Path(ticket + ".done").rename(ticket + state)
                join_ticket.write_level(ticket, -9.085)
                Path(ticket + state).rename(ticket + ".done")
                self.assertEqual(join_ticket.level_of(sid), -9.085)
                Path(ticket + ".done").unlink()
            Path(ticket + ".done").write_bytes((5644800).to_bytes(4, "little") + bytes(2 * 8192))  # as older versions left it
            self.assertIsNone(join_ticket.level_of(sid))
            Path(ticket + ".done").unlink()
            self.assertIsNone(join_ticket.level_of("not a stream id"))
            join_ticket.write_level(join_ticket.ticket_path("2" * 32), 0.0)  # taken away for good
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_timed_out_decoder_is_reaped_without_waiting_for_the_drive(self):
        with mock.patch.object(lead_out.subprocess, "Popen") as start:
            decoder = start.return_value
            decoder.returncode = None
            decoder.communicate.side_effect = subprocess.TimeoutExpired("decoder", 5)
            decoder.wait.side_effect = [0, subprocess.TimeoutExpired("decoder", 0.02)]
            for attempt in (1, 2):
                with self.subTest(attempt=attempt):
                    decoder.reset_mock()
                    self.assertEqual(lead_out.output_of(["decoder"]), b"")
                    decoder.kill.assert_called_once_with()
                    decoder.stdout.close.assert_called_once_with()
                    decoder.wait.assert_called_once_with(timeout=0.02)

    def test_a_drive_that_does_not_answer_holds_nothing_up(self):
        self.assertEqual(lead_out.output_of(["/no such program"]), b"")
        with mock.patch.object(lead_out, "PATIENCE_SEC", 0.2):
            self.assertEqual(lead_out.output_of([sys.executable, "-c", "import time; print('x' * 9, flush=True); time.sleep(60)"]), b"")
        with tempfile.TemporaryDirectory() as tmp:  # stopped in the meantime: nothing stays behind
            pid = Path(tmp) / "pid"
            decoded, decoding = os.pipe()
            os.close(decoding)
            code = f"import os, time; open({str(pid) + '~'!r}, 'w').write(str(os.getpid())); os.rename({str(pid) + '~'!r}, {str(pid)!r}); time.sleep(60)"
            with subprocess.Popen([sys.executable, "-I", lead_out.__file__, str(decoded), "", "", sys.executable, "-c", code], pass_fds=(decoded,)) as helper:
                os.close(decoded)
                try:
                    deadline = time.monotonic() + 5
                    while not pid.exists():
                        self.assertIsNone(helper.poll(), "helper exited before the decoder started")
                        self.assertLess(time.monotonic(), deadline, "decoder did not start")
                        time.sleep(0.01)
                finally:
                    helper.terminate()
            time.sleep(0.1)
            state = Path(f"/proc/{pid.read_text()}/stat")
            self.assertTrue(not state.exists() or state.read_text().split()[2] == "Z")

    def test_neighbours_are_heard_at_their_own_level(self):
        gains = {("/a", ""): "1,-6.5,na,na,na,track", ("/me", ""): "1,2,na,na,na,track", ("/c", "9"): "1,0,na,-18,na,track-miss"}
        with self.joins({"loudness_match": {"enabled": True, "track_mode": "track"}}, {"/me": self.GOOD, "/a": self.GOOD, "/c": self.GOOD}) as (join, fx, plan, _):
            with mock.patch.object(gapless, "build_loudness_plan", lambda _fx, _plan, file_path, end_sec, **_: (gains[file_path, end_sec], {})):
                j = join("/a", "/c:5-9")
                self.assertEqual(gapless.level_edges(j, fx, plan, gains["/me", ""], decode_method="pcm"), -2.5)
                self.assertEqual((j.lead_in_gain_db, j.lead_out_gain_db), (-8.5, -2.0))
                gapless.level_edges(j, fx, plan, gains["/me", ""], prev_level_db=-4.5, prev_gain_db=1.0, decode_method="pcm")  # not measured yet when it was played
                self.assertEqual((j.lead_in_gain_db, j.lead_out_gain_db), (-1.0, -2.0))
                for louder, want in ((3.25, -5.25), (-59, -60)):
                    gapless.level_edges(j, fx, plan, gains["/me", ""], prev_gain_db=louder, decode_method="pcm")
                    self.assertEqual((j.lead_in_gain_db, j.lead_out_gain_db), (want, -2.0))

    def test_a_track_of_another_kind_is_measured_its_own_way(self):
        dsd = {**self.GOOD, "fmt": "dsf", "rate": 2822400, "samples": 28224000}
        for loudness, want in ({"enabled": True, "track_mode": "track"}, 1.5 - 7), ({"enabled": False}, 1.5):
            with self.joins({"loudness_match": loudness}, {"/me": self.GOOD, "/a": dsd}) as (join, fx, plan, _):
                def lookup(_fx, how, file_path, end_sec, decode_method, headroom_db, **_):
                    self.assertEqual((how.is_dsd_input, headroom_db, decode_method[:8]), (True, -3.0, "dsd_plus"))
                    return "1,-5,na,na,na,track", {}
                with mock.patch.object(gapless, "build_loudness_plan", lookup):
                    j = join("/a")
                    gapless.level_edges(j, fx, plan, "1,2,na,na,na,track" if loudness["enabled"] else None, decode_method="pcm")
                    self.assertAlmostEqual(j.lead_in_gain_db, want)

    def test_a_track_keeps_its_end_when_the_player_runs_dry_right_after_it(self):
        """The next conversion needs about a second to begin, and LMS does not ask for it before this track sounds."""
        abc = ["a", "b", "c"]
        for start, length, after in ((58.4, 60, "b"), (58.6, 60, ""), (59.96, 60, ""), (60, 60, ""), (0, 1.6, "b"), (0, 1.4, ""), (0, 0, "b")):
            with self.subTest(start=start, length=length):
                self.assertEqual(self.plugin_joins([("play", abc, 0, start, 0, length)]), [("", after)])
        for elapsed, length, after in ((0, 1.6, "c"), (0, 1.4, ""), (59.9, 1.6, "c")):
            with self.subTest(elapsed=elapsed, length=length):
                self.assertEqual(self.plugin_joins([("play", abc, 0, 0), ("play", abc, 1, 0, elapsed, length)]), [("", "b"), ("a", after)])

    def test_same_url_is_not_the_same_playback(self):
        ab = ["a", "b"]
        play = [("play", ab, 0, 0), ("play", ab, 1, 0)]
        for op, elapsed, prev in (("swap", 59.96, "a"), ("swap", 59.97, ""), ("swap", 59.98, ""), ("again", 59.98, "a")):
            with self.subTest(op=op, elapsed=elapsed):
                self.assertEqual(self.plugin_joins(play + [(op, ab, 1, 0, elapsed)])[-1], (prev, ""))

    def test_a_file_replaced_by_one_of_the_same_size_or_age_is_noticed(self):
        with tempfile.TemporaryDirectory() as tmp:
            track = Path(tmp) / "song"
            track.write_bytes(b"abcd")
            os.utime(track, (100, 100))
            before = settings.version_of(str(track))
            track.write_bytes(b"efgh")
            os.utime(track, (200, 200))
            self.assertNotEqual(settings.version_of(str(track)), before)
            track.write_bytes(b"abcdefgh")
            os.utime(track, (100, 100))
            self.assertNotEqual(settings.version_of(str(track)), before)

    @unittest.skipUnless(os.name == "posix", "needs file descriptors passed to a subprocess")
    def test_the_engine_is_told_of_a_very_short_track(self):
        for frames in (881, 882, 883):
            tracks = {"/me": self.GOOD, "/a": {**self.GOOD, "samples": frames}}
            with self.subTest(frames=frames), self.joins({}, tracks) as (join, *_):
                j = join("/a")
                with mock.patch.object(gapless.subprocess, "Popen"):
                    opts, engine, decoder = gapless.start_edge_decoders(j, [], "")
                try:
                    self.assertEqual("--lead-in-short" in opts, frames <= 882)
                finally:
                    for fd in (*engine, *decoder):
                        os.close(fd)

    @staticmethod
    @contextlib.contextmanager
    def installed():
        """A directory with settings, a track and a room, as the pipeline finds them."""
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as patched:
            box = Path(tmp)
            places = {"CONFIG_PATH": "profiles.json", "EFFECTS_PATH": "effects.json", "PLAYER_CAPS_PATH": "caps.json", "BRIR_DIR": ".", "HYPER_SINC": "no engine"}
            for name, place in places.items():
                patched.enter_context(mock.patch.object(pipe_constants, name, str(box / place)))
            patched.enter_context(mock.patch.dict(os.environ, {"HIFI_BRIR_DIR": str(box), "HIFI_PLAYER_CAPS": str(box / "caps.json")}))
            catalog = json.dumps(web_constants.DEFAULT_EFFECTS_CATALOG).replace("/opt/hifi-dsp", str(box))
            (box / "effects.json").write_text(catalog)
            (box / "caps.json").write_text(json.dumps({"aa:bb": {"max_rate": 768000, "sync_members": ["aa:bb", "cc:dd"]}, "ee:ff": {}}))
            for name in ("room.wav", "track.flac"):
                (box / name).write_bytes(name.encode())
            yield box

    @classmethod
    def profile(cls, name="x", db=-4.5, **effects):
        return {"name": name, "headroom_db": db, "effects": {"wta_upsampler": {"enabled": True, "mode": "pcm384"}, **effects}}

    def test_what_is_not_heard_does_not_end_the_join(self):
        room = {"brir": {"enabled": True, "room": "custom", "wav_file": "room.wav"}}
        flat = {"quartet_eq": {"enabled": True, "gains": [0] * 10}, "mojo2_uhd_dsp": {"enabled": True}, "pultec_eqp1a": {"enabled": True}}
        order = settings.Order("aa:bb", "", "", "flc", 16, 0)
        with self.installed() as box:
            def sound(profile=None, rate=44100, preemph=False, limit=0, **more):
                data = {"version": 15, "default_preset": "p", "presets": {"p": profile or self.profile(), "copy": profile or self.profile(), "other": self.profile(db=-6)}, **more}
                (box / "profiles.json").write_text(json.dumps(data))
                return settings.sound_of(settings.Settings.read(replace(order, max_rate=limit)), str(box / "track.flac"), (rate, "flc", preemph, False, 2))

            now = sound()
            for same in (dict(profile=self.profile(name="renamed")), dict(profile=self.profile(phase_invert={"enabled": False})), dict(profile=self.profile(**flat)),
                         dict(device_bindings={"aa:bb": "copy"}), dict(device_bindings={"AA:BB": "p"}, default_preset="other"),
                         dict(device_bindings={"cc:dd": "other"}, device_max_rates={"ee:ff": 48000}), dict(device_max_rates={"AA:BB": 768000}), dict(limit=48000),
                         dict(preemph=True)):  # nothing is done about it
                self.assertEqual(sound(**same), now, same)
            for other in (dict(profile=self.profile(db=-6)), dict(profile=self.profile(phase_invert={"enabled": True})), dict(device_max_rates={"CC:DD": 48000}),
                          dict(device_bindings={"AA:BB": "other"}), dict(default_preset="other"), dict(profile=self.profile(**room))):
                self.assertNotEqual(sound(**other), now, other)
            def with_bass(enabled, bass):
                return sound(self.profile(rme_loudness={"enabled": enabled, "bass_db": bass}))

            self.assertEqual(with_bass(False, 5), with_bass(False, 7))
            self.assertNotEqual(with_bass(True, 5), now)
            self.assertNotEqual(with_bass(True, 5), with_bass(True, 7))
            marked = {"deemphasis": {"enabled": True, "mode": "auto_min"}}
            self.assertNotEqual(sound(self.profile(**marked), preemph=True), sound(self.profile(**marked)))
            sounds = [sound(self.profile(**room))]
            for content in (b"Room.wav", None):
                (box / "room.wav").write_bytes(content) if content else (box / "room.wav").unlink()
                sounds.append(sound(self.profile(**room)))
            self.assertEqual(len(set(sounds)), 3)

    # Another value for every control, and what else has to be set to hear it, or not to.
    OTHER = {
        "wta_upsampler": {"mode": "pcm192", "taps": 1048576, "window": "p20", "shaper": "tpdf", "dsd_modulator": "clans-5", "beta": 18.0},
        "chord_voicing": {"voicing": "hugo2-hf"}, "dsd_plus": {"mode": "dsd-50k"}, "peq": {"mode": "linear"}, "crossfeed": {"level": "high"},
        "brir": {"room": "concert_hall", "head": "fabian", "wav_file": "other.wav", "mix": 0.5, "ambience": 0.5, "angle_deg": 40.0},
        "headphone_target": {"model": "hd800s", "target": "diffuse", "strength": 0.5, "bass_db": 3.0},
        "speaker_xtc": {"mode": "race", "span_deg": 20.0, "strength": 0.4}, "stereo_field": {"width_db": 2.0, "centre": 0.5},
        "speaker_phase": {"xo1_hz": 900.0, "xo1_order": 2, "xo2_hz": 700.0, "xo2_order": 8, "box": "vented", "box_hz": 60.0, "box_q": 1.1},
        "loudness_match": {"dsp_auto_gain": False, "track_mode": "track", "target_lufs": -15.0, "prevent_clipping": False},
        "deemphasis": {"mode": "linear"}, "mojo2_uhd_dsp": {"g20": 2, "g125": 1, "g3k": -1, "g20k": 3, "fit": 1},
        "quartet_eq": {"gains": [3.0] + [0.0] * 9, "strict": True, "hf": "18k", "lf": "10"},
        "rme_loudness": {"style": "iso226", "bass_db": 5.0, "treble_db": 4.0, "ref_db": -40.0, "source": "manual", "manual_vol_db": -45.0},
        "linkwitz_transform": {"f0": 70.0, "q0": 0.9, "fp": 35.0, "qp": 0.6},
        "analog_tape": {"drive": 0.6, "sat": 0.5, "width": 0.3, "mix": 0.5, "asym": 0.0, "speed": 30},
        "tube_300b": {"drive": 0.5, "mix": 0.8}, "pass_h2": {"level_pct": 1.0, "polarity": "pos"},
        "pultec_eqp1a": {"lf_freq": 100, "lf_boost": 3.0, "lf_atten": 2.0, "hf_freq": 8000, "hf_boost": 4.0, "hf_bw": 2.0, "hf_atten_freq": 5000, "hf_atten": 3.0},
        "neve_1073": {"drive": 0.7, "mix": 0.9}, "otl_hd820": {"r_out": 60.0, "load": "t1", "load_ohms": 32.0, "peak_ohms": 60.0, "peak_hz": 80.0},
        "r2r_dac": {"model": "pcm63k", "mode": "os", "mix": 0.5, "tolerance": 0.2, "output_stage": 0.1},
        "shellac_78": {"model": "acoustic_1910", "needle": "loud", "level_db": 3.0, "noise": 0.5, "crackle": 0.5, "wow": 0.0},
        "turntable_vinyl": {"model": "emt_927", "mix": 0.4, "groove": 0.6, "crosstalk": 0.3, "subsonic": 1, "defects": 0.4, "wow": 0.5},
    }
    SCENES = [
        ("brir", {"room": "custom", "wav_file": "room.wav"}), ("brir", {"mix": 0.0}), ("headphone_target", {"strength": 0.0, "bass_db": 2.0}),
        ("headphone_target", {"target": "chamber"}),
        ("speaker_phase", {"box": "sealed"}), ("speaker_phase", {"box": "vented", "xo1_order": 0, "xo2_order": 2}), ("loudness_match", {"track_mode": "album"}),
        ("rme_loudness", {"source": "manual"}), ("rme_loudness", {"source": "manual", "manual_vol_db": 0.0}), ("rme_loudness", {"style": "iso226"}), ("pultec_eqp1a", {"lf_boost": 5.0}),
        ("pultec_eqp1a", {"hf_atten": 5.0}), ("mojo2_uhd_dsp", {"g3k": 2}), ("quartet_eq", {"hf": "18k"}), ("quartet_eq", {"gains": [1.0] * 10}),
        ("turntable_vinyl", {"mix": 0.0}), ("wta_upsampler", {"mode": "pcm384"}), ("wta_upsampler", {"mode": "dsd256"}), ("tube_300b", {"mix": 0.0}),
        ("otl_hd820", {"load": "custom"}), ("otl_hd820", {"load": "custom", "load_ohms": 100.0, "peak_ohms": 100.0}),
    ]

    def test_a_change_that_the_panel_does_not_apply_keeps_the_join(self):
        """The panel starts the player anew when a change is heard. When it does not, the tracks have to stay joined."""
        self.assertEqual({fid: set(v) for fid, v in self.OTHER.items()}, {fid: set(v) for fid, v in USUAL.items()})
        with self.installed() as box, mock.patch.object(web_constants, "BRIR_DIR", box):
            def seen(fid, st, fmt):
                profile = self.profile(**{fid: {**USUAL[fid], **st, "enabled": True}})
                data = {"version": 15, "default_preset": "p", "presets": {"p": profile}}
                (box / "profiles.json").write_text(json.dumps(data))
                now = settings.Settings.read(settings.Order("aa:bb", "", "", fmt, 16, 0))
                return effective_rules.effective_dsp_signature(data, "aa:bb"), settings.sound_of(now, str(box / "track.flac"), (44100, "flc", False, False, 2))

            heard = 0
            for fid, scene in [(fid, {}) for fid in self.OTHER] + self.SCENES:
                fmt = "dsf" if scene.get("mode") == "dsd256" else "flc"
                panel, sound = seen(fid, scene, fmt)
                for key, value in self.OTHER[fid].items():
                    if scene.get("target") == "chamber" and key == "model":
                        continue  # the HD 800 S has no such dip, and the panel does not offer it
                    now = seen(fid, {**scene, key: value}, fmt)
                    heard += now[1] != sound
                    if now[0] == panel:
                        with self.subTest(fid, scene=scene, key=key):
                            self.assertEqual(now[1], sound)
            self.assertGreater(heard, 80)
            for fid, scene, more in (("headphone_target", {}, {"target": "harman"}), ("pultec_eqp1a", {"lf_boost": 4.0}, {"hf_freq": 8000, "hf_bw": 2.0, "hf_atten_freq": 5000}),
                                     ("rme_loudness", {"style": "iso226"}, {"bass_db": 0.0}), ("quartet_eq", {"lf": "10"}, {"strict": True}), ("brir", {}, {"angle_deg": 30.001}),
                                     ("otl_hd820", {"load": "t1"}, {"load_ohms": 32.0, "peak_ohms": 60.0, "peak_hz": 80.0}),
                                     ("otl_hd820", {"load": "custom", "load_ohms": 32.0, "peak_ohms": 32.0}, {"peak_ohms": 16.0, "peak_hz": 80.0}),  # planar
                                     ("otl_hd820", {"load": "custom", "load_ohms": 16.0, "peak_ohms": 160.0}, {"peak_ohms": 2000.0})):
                with self.subTest(fid, more=more):  # these do nothing there, so playback goes on
                    self.assertEqual(seen(fid, scene, "flc"), seen(fid, {**scene, **more}, "flc"))

    def test_only_controls_used_by_the_selected_filters_change_the_sound(self):
        with self.installed() as box:
            def signatures(**effects):
                data = {"version": 15, "default_preset": "p", "presets": {"p": self.profile(**effects)}}
                (box / "profiles.json").write_text(json.dumps(data))
                now = settings.Settings.read(settings.Order("aa:bb", "", "", "flc", 16, 0))
                return effective_rules.effective_dsp_signature(data, "aa:bb"), settings.sound_of(now, str(box / "track.flac"), (44100, "flc", False, False, 2))

            for band in ("g20", "g125", "g3k", "g20k"):
                for fit, bands in ((1, ("g20", "g125")), (2, ("g20", "g125", "g3k", "g20k"))):
                    def mojo(style):
                        return signatures(mojo2_uhd_dsp={"enabled": True, band: 2, "fit": style})
                    self.assertEqual([a != b for a, b in zip(mojo(0), mojo(fit))], [band in bands] * 2)

            def voiced(name):
                return signatures(chord_voicing={"enabled": True, "voicing": name})
            for old, new in (("lab-orange", "wta-warm-iir"), ("lab-red", "hugo2-warm-iir")):  # one curve under two names
                self.assertEqual(voiced(old), voiced(new))
            self.assertNotEqual(voiced("lab-orange"), voiced("lab-red"))

            def up(window, taps=65536, beta=22.0, **more):
                return signatures(wta_upsampler={"enabled": True, "window": window, "taps": taps, "beta": beta}, **more)
            nos, own = ({"r2r_dac": {"enabled": True, "mode": mode}} for mode in ("nos", "os"))  # with a filter of its own, or none
            for a, b, changed in (
                (up("wta", **nos), up("apodizing", **nos), False),
                (up("wta", **own), up("kaiser", 262144, 18.0, **own), False),
                (up("wta", **own), up("style:swift", **own), False),
                (up("wta", **nos), up("wta", **own), True),
                (up("wta"), up("apodizing"), True),
                (up("wta", 2097152), up("p20", 2097152), False),
                (up("wta", 4194304), up("q20", 4194304), True),
                (up("wta", 1048576), up("p20", 1048576), True),
                (up("gauss"), up("gauss150", 262144), False),
                (up("kaiser"), up("kaiser", beta=18.0), True),
                (up("wta"), up("wta", beta=18.0), False),
            ):
                self.assertEqual([x != y for x, y in zip(a, b)], [changed] * 2)
            with mock.patch("hifi_pipeline.filter_styles.FILES.own_dir", str(box)):
                def with_file(text, **more):
                    (box / "mine.txt").write_text(text)
                    return up("style:mine", **more)[1]
                self.assertEqual([with_file("a", **dac) != with_file("b", **dac) for dac in ({}, nos, own)], [True, False, False])

    def test_new_tags_leave_a_track_as_it_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            track = Path(tmp) / "song.flac"
            for length in ("0.01", "2"):
                tone = ["-f", "lavfi", "-i", f"anoisesrc=r=44100:a=0.1:d={length}:seed=1", "-ac", "2"]
                versions = []
                for more in ([], ["-metadata", "comment=" + "x" * 20000], ["-af", "volume=0.5"], ["-t", "0.005"]):
                    subprocess.run(["ffmpeg", "-v", "error", "-y", *tone, *more, track], check=True)
                    versions.append(settings.version_of(str(track)))
                self.assertEqual(versions[0], versions[1])
                self.assertEqual(len(set(versions)), 3)

    def test_preemphasis_follows_the_previous_track(self):
        off, on = resolve({}), resolve({"deemphasis": {"enabled": True, "mode": "minimum"}})
        for now, before, told in ((on, off, [False]), (off, on, [True]), (on, on, [])):
            with self.subTest(told=told), self.joins({}, {"/me": self.GOOD, "/a": {**self.GOOD, "preemph": True}}, fx=now, other=before) as (join, fx, plan, _box):
                self.assertEqual(["--deemph\x1fminimum" in line for line in gapless.converted_as(join("/a"), fx, plan, "flc", None)[1:]], told)

    def test_a_ticket_claimed_while_decoding_is_given_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            ticket = Path(tmp) / "join_x"
            ticket.with_suffix(".claimed").touch()
            join_ticket.give_back(str(ticket))
            self.assertEqual(list(Path(tmp).iterdir()), [ticket.with_suffix(".off")])

    def test_every_decoder_of_flac_reads_large_packets(self):
        with self.joins({}, {"/me": self.GOOD}) as (_, fx, plan, box):
            path = box / "high.flac"
            path.write_bytes(b"fLaC")
            for before in (fx, resolve({"deemphasis": {"enabled": True, "mode": "minimum"}})):
                for start in ("", "3"):
                    with self.subTest(start=start):
                        cmd = gapless._edge_cmd(before, plan, str(path), 384000, False, start, "")
                        self.assertEqual(cmd[3:6], ["-raw_packet_size", "65536", "-i"])


if __name__ == "__main__":
    unittest.main()
