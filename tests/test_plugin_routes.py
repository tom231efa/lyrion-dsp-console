"""LMS seek notifications, live routing and ticket lifecycle on local files."""

import json
from pathlib import Path
import tempfile
import unittest

from tests.test_effect_schema import run_perl
from tests.test_join_plan import PERL_JOINS, PERL_STARTS
from tests.test_rule_table import PERL_PLUGIN
from dsp_app import effective_rules


class PluginRoutesTest(unittest.TestCase):
    def test_failed_pipeline_prefetch_advances_from_the_failed_index(self):
        code = PERL_PLUGIN + r"""
            { package Song; sub index { $_[0]{index} } }
            { package Slim::Player::StreamingController;
              sub songqueue { $_[0]{q} }
              sub nextsong {
                  my ($c, $from) = @_;
                  return ($from // $c->{q}[0]->index) + 1;
              }
              sub playerStreamingFailed {
                  my ($c, $other) = @_;
                  # LMS 9.1.1 removes a failed prefetch before choosing its successor.
                  shift @{$c->{q}} if @{$c->{q}} > 1;
                  return ($other->nextsong(undef), $c->nextsong(8), $c->nextsong(undef), $c->nextsong(undef));
              }
            }
            local *Plugins::HiFiDSPCaps::Plugin::_lrPipelineFormat = sub { $_[0]{fmt} };
            my $c = bless {}, 'Slim::Player::StreamingController';
            my $other = bless {q => [bless({index => 4}, 'Song')]}, ref $c;
            my $orig = $c->can('playerStreamingFailed');
            $p->initPlugin;
            $p->initPlugin;
            my @out;
            for my $fmt ('wav', 'flc', 'dsf', '', undef) {
                $c->{q} = [bless({index => 2, fmt => $fmt // 'wav'}, 'Song')];
                push @{$c->{q}}, bless({index => 0}, 'Song') if defined $fmt;
                push @out, [$c->playerStreamingFailed($other), $c->nextsong(undef)];
            }
            $p->shutdownPlugin;
            die 'not restored' unless $c->can('playerStreamingFailed') == $orig;
            print encode_json(\@out);
        """
        self.assertEqual(run_perl("prefetch", code=code), [[5, 9, 3, 1, 1]] * 3 + [[5, 9, 1, 1, 1], [5, 9, 3, 3, 3]])

    def test_cue_seek_and_stop_are_attached_to_the_right_player(self):
        code = PERL_JOINS.replace('my %o =', r"""
            die "seek" if (($options =~ /--cue-seek/) ? 1 : 0) != ($start ? 1 : 0);
            _gjForgetClient(Fake->new(id => 'different'));
            die "other" unless -e "$ENV{HIFI_TELEMETRY_DIR}/join_$sid{$song}";
            _gjForgetClient($client);
            my %o =""")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cue.flac"
            path.touch()
            tracks = [{"tag": name, "path": str(path), "url": f"file:///cue#{i}-{i+20}", "content_type": "flc", "samplerate": 44100}
                      for i, name in ((0, "a"), (20, "b"))]
            _, left, *_ = run_perl("joins", {"tracks": tracks, "prefs": {}, "buffers": [],
                                            "steps": [["play", ["a", "b"], 0, 0], ["again", ["a", "b"], 0, 2]]},
                                   code, HIFI_TELEMETRY_DIR=tmp)
            self.assertEqual(left, 0)

    def test_the_pipeline_is_told_how_many_channels_a_group_takes(self):
        code = PERL_PLUGIN.replace("local *Plugins::HiFiDSPCaps::Plugin::_exportCaps = sub {};", "") + r"""
            { package Box; sub new { my $c = shift; bless {@_}, $c } sub id { $_[0]{id} } sub model { 'squeezelite' } sub maxSupportedSamplerate { 768000 }
              sub formats { @{$_[0]{formats}} } sub syncGroupActiveMembers { @{$_[0]{group} || []} } }
            my %box = map { $_->[0] => Box->new(id => $_->[0], formats => $_->[1]) }
                ['eight', ['flc', 'mch8', 'ogg']], ['six', ['mch=6', 'flc']], ['two', ['flc', 'pcm']], ['odd', ['mch', 'mch1', 'xmch8', undef]];
            $box{$_}{group} = [@box{qw(eight six)}] for qw(eight six);
            sub Slim::Player::Client::clients { map { $box{$_} } sort keys %box }
            local *Plugins::HiFiDSPCaps::Plugin::to_json = sub { JSON::PP->new->canonical->encode($_[0]) };
            local *Plugins::HiFiDSPCaps::Plugin::_resolvedCapsPath = sub { $ENV{CAPS} };
            local *Plugins::HiFiDSPCaps::Plugin::_extractClientVolume = sub { undef };
            local *Plugins::HiFiDSPCaps::Plugin::_writeClientVolumeIfChanged = sub {};
            Plugins::HiFiDSPCaps::Plugin::_exportCaps();
            $box{$_}{group} = [] for qw(eight six);
            $box{two}{formats} = ['flc', 'mch8'];
            open my $f, '<', $ENV{CAPS} or die $!;
            my $before = decode_json(join '', <$f>);
            Plugins::HiFiDSPCaps::Plugin::_exportCaps();
            open $f, '<', $ENV{CAPS} or die $!;
            print encode_json([$before, decode_json(join '', <$f>)]);
        """
        with tempfile.TemporaryDirectory() as tmp:
            grouped, alone = ({name: [cap["channels"], cap["group_channels"]] for name, cap in told.items()} for told in run_perl("caps", code=code, CAPS=str(Path(tmp) / "caps.json")))
        self.assertEqual(grouped, {"eight": [8, 6], "six": [6, 6], "two": [2, 2], "odd": [2, 2]})
        self.assertEqual(alone, {"eight": [8, 8], "six": [6, 6], "two": [8, 8], "odd": [2, 2]})

    def test_a_queue_that_is_moved_keeps_the_route_of_its_song(self):
        code = r"""
            use strict; use warnings; use JSON::PP; use Plugins::HiFiDSPCaps::LiveRoute;
            { package Fake; sub new { my $c = shift; bless {@_}, $c } sub id { $_[0]{id} } sub url { $_[0]{url} } sub channels { 2 } sub samplerate { 44100 }
              sub controller { $_[0]{controller} } sub owner { $_[0]{owner} } sub master { $_[0]{master} } sub playingSong { $_[0]{playing} } sub isStopped { !$_[0]{playing} } }
            my ($one, $two) = map { Fake->new(id => "02:00:00:00:00:0$_") } 1, 2;
            sub alone { $_[0]{controller} = Fake->new(master => $_[0]) }
            sub plays {
                my ($group) = @_;
                my $song = Fake->new(owner => $group);
                my ($item) = _lrRegisterRoute($song, $group->master, {command => '[hifi-pipeline] --out-fmt wav'}, 'wav', 'flc', Fake->new(id => 1, url => 'file:///a.flac'), 0, 0, 'p');
                _lrOnTokenize($item);
                $group->{playing} = $song;
                _lrOnPlaylistEvent($group->master, 0);
                return $song;
            }
            sub routes { map { my $r = _lrGetLiveRoute($_->id, $_); $r && substr($r->{client}, -1) . ($r->{stream_id} eq $_[0] ? '' : ' of another') } $one, $two }
            my @out;
            for my $how ('moved', 'left by its first player', 'stopped') {
                alone($_) for $one, $two;
                my $group = $one->{controller};
                my $song = plays($group);
                my $stream = _lrGetLiveRoute($one->id, $one)->{stream_id};
                $two->{controller} = $group;  # which changes nothing while the first one leads
                my @seen = [routes($stream)];
                if ($how eq 'moved') {  # the events of LMS 9.1 for "sync -"
                    $group->{master} = $two;
                    alone($one);
                    push @seen, _lrOnPlaylistEvent($one, 1);
                } elsif ($how eq 'stopped') {
                    $group->{playing} = undef;
                    push @seen, _lrOnPlaylistEvent($one, 1);
                } else {
                    $group->{master} = $two;  # without an event of the playlist
                }
                push @seen, [routes($stream)];
                $song = plays($group) if $how ne 'stopped';  # the next one is its own
                push @seen, [(routes($stream))[1]];
                $group->{playing} = undef;
                _lrOnPlaylistEvent($group->master, 1);
                push @out, [@seen, [(routes($stream))[1]], Plugins::HiFiDSPCaps::LiveRoute::_lrStats()->{candidates}];
                Plugins::HiFiDSPCaps::LiveRoute::_lrResetAll();
            }
            print encode_json(\@out);
        """
        moved, left, stopped = run_perl("routes", code=code)
        self.assertEqual(moved, [["1", None], 1, [None, "1"], ["2 of another"], [None], 0])
        self.assertEqual(left, [["1", None], ["1", "1"], ["2 of another"], [None], 0])
        self.assertEqual(stopped, [["1", None], 1, [None, None], [None], [None], 0])

    def test_a_queue_that_is_moved_takes_what_was_agreed_about_the_end_along(self):
        """The player that goes on with the song asks for the next one, which has to begin where that one was cut."""
        code = PERL_PLUGIN + PERL_JOINS.split("local $/;")[0].replace("use strict; use warnings;", "").replace("::preferences {", "::client {") + r"""
            use Plugins::HiFiDSPCaps::LiveRoute;
            $PREFS = {};
            my $dir = $ENV{HIFI_TELEMETRY_DIR};
            @LIST = map { Fake->new(id => $_, path => "$dir/$_", url => "file://$dir/$_", content_type => 'wav', samplerate => 48000, channels => 2) } 1 .. 3;
            sub converts {
                my ($group, $i) = @_;
                my $song = Fake->new(index => $i, owner => $group, currentTrack => $LIST[$i], duration => 60);
                unshift @{$group->{songqueue}}, $song;
                $group->{playingSong} ||= $song;
                my ($rule) = _lrRegisterRoute($song, $group->{master}, {command => '[hifi-pipeline]'}, 'flc', 'wav', $LIST[$i], 0, 0, 'p');
                return (_lrOnTokenize($rule))[0]{command};
            }
            my @out;
            for (0 .. 3) {
                my ($moved, $ahead) = ($_ % 2, $_ > 1);  # LMS may have asked for the next one before
                my $group = Fake->new(songqueue => []);
                my ($one, $two) = map { Group->new(id => "02:00:00:00:00:0$_", controller => $group) } 1, 2;
                $_->{master} = $one for $one, $two, $group;
                $_->{members} = [$one, $two] for $one, $two;
                my @done = map { converts($group, $_) =~ /--join-ticket (\S+)/; rename "$dir/join_$1", "$dir/join_$1.done" or die; "$dir/join_$1.done" } 0 .. $ahead;
                $_->{master} = $two for $two, $group;
                $two->{members} = [$two];
                $one->{controller} = Fake->new(isStopped => 1, master => $one);
                $group->{isStopped} = !$moved;
                Plugins::HiFiDSPCaps::Plugin::_onPlaylistEvent(Fake->new(client => $one, isCommand => 1));
                my $left = grep { -e } @done;  # of tracks whose end has gone out without its decay
                pop @{$group->{songqueue}} if $ahead;
                $group->{playingSong} = $group->{songqueue}[0];
                _lrOnPlaylistEvent($group->master, 0);
                my $route = _lrGetLiveRoute($group->master->id, $group->master);
                push @out, [$left, $route ? 1 : 0, converts($group, 1 + $ahead) =~ /--prev-track/ ? 1 : 0];
            }
            print encode_json(\@out);
        """
        with tempfile.TemporaryDirectory() as box:
            for name in "123":
                Path(box, name).touch()
            self.assertEqual(run_perl("moved", code=code, HIFI_TELEMETRY_DIR=box), [[0, 0, 0], [1, 1, 1], [0, 0, 0], [2, 1, 1]])

    def test_direct_seek_probe_never_publishes_a_playing_song(self):
        code = PERL_STARTS.split("my @out;")[0] + """
            sub Slim::Player::Song::canDoSeek { Plugins::HiFiDSPCaps::Plugin::_isReadOnlyRouteProbe([]) }
            print encode_json([Slim::Player::Song::canDoSeek(), Plugins::HiFiDSPCaps::Plugin::_isReadOnlyRouteProbe([])]);"""
        self.assertEqual(run_perl("probe", code=code), [1, 0])

    def test_custom_room_auto_target_depends_on_actual_room_use(self):
        def signature(target, **options):
            profile = {"effects": {"brir": {"enabled": True, "room": "custom", "wav_file": "me.wav"},
                                   "headphone_target": {"enabled": True, "target": target}}}
            return effective_rules.effective_dsp_signature({"default_preset": "p", "presets": {"p": profile}}, "", **options)
        self.assertNotEqual(signature("auto"), signature("diffuse"))
        for measured, name in ((False, "harman"), (True, "diffuse")):
            self.assertEqual(signature("auto", measured_room=measured), signature(name))

    def test_dff_header_is_not_repeated_and_a_replacement_is_rechecked(self):
        script = r"""
            use strict; use warnings; use JSON::PP;
            my $reads = 0;
            BEGIN { *CORE::GLOBAL::read = sub (*\$$;$) { ++$reads; CORE::read($_[0], ${$_[1]}, $_[2]) }; }
            use Plugins::HiFiDSPCaps::DsdFormat;
            { package Track; sub path { $_[0]{path} } }
            my $track = bless {path => $ENV{TEST_FILE}}, 'Track';
            sub put {
                my ($name) = @_;
                open my $f, '>', "$track->{path}.tmp" or die $!;
                print $f 'FRM8', pack('Q>', 32), 'DSD ', $name, pack('Q>', 16), 'x' x 16;
                close $f;
                rename "$track->{path}.tmp", $track->{path} or die $!;
            }
            put('DSD ');
            my $first = _isDstCompressedDff($track);
            my $n = $reads;
            my $again = _isDstCompressedDff($track);
            my $twice = $reads - $n;
            put('DST ');
            my $last = _isDstCompressedDff($track);
            print encode_json([$first, $again, $last, $n, $twice]);
        """
        with tempfile.TemporaryDirectory() as tmp:
            first, again, last, reads, twice = run_perl("dff", code=script, TEST_FILE=str(Path(tmp) / "music.dff"))
        self.assertEqual((first, again, last), (0, 0, 1))
        self.assertGreater(reads, 0)
        self.assertEqual(twice, 0)
