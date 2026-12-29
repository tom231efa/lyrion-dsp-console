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
