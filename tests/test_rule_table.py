"""Run the plugin's dispatch callback against a small, mutable LMS conversion table."""

from pathlib import Path
import shutil
import tempfile
import unittest

from tests.test_effect_schema import REPO, run_perl

PERL_PLUGIN = r"""
use strict; use warnings; use JSON::PP;
BEGIN {
    for (qw(Slim/Plugin/Base Slim/Control/Request Slim/Music/Info Slim/Player/CapabilitiesHelper Slim/Player/Client
            Slim/Player/Squeezebox Slim/Player/TranscodingHelper Slim/Utils/Log JSON/XS/VersionOneAndTwo Proc/Background
            Slim/Networking/SimpleAsyncHTTP Slim/Utils/Misc Slim/Utils/Network Slim/Utils/OSDetect Slim/Utils/PluginManager Slim/Utils/Prefs
            Slim/Utils/Strings Slim/Utils/Timers Slim/Web/HTTP Slim/Web/Pages)) { $INC{"$_.pm"} = __FILE__ }
    my %from = ('Slim::Utils::Log' => 'logger', 'Slim::Utils::Prefs' => 'preferences', 'Slim::Utils::Strings' => 'string');
    for my $module (keys %from) {
        no strict 'refs';
        *{"${module}::import"} = sub { *{caller() . "::$from{$module}"} = \&{"${module}::$from{$module}"} };
    }
}
our %PREFS;
sub Slim::Utils::Prefs::preferences { bless {}, 'Slim::Utils::Prefs' }
sub Slim::Utils::Prefs::get { $PREFS{$_[1]} }
sub Slim::Utils::Prefs::setChange {}
sub Slim::Utils::Prefs::dir { $PREFS{dir} }
sub Slim::Utils::Timers::killTimers {}
sub Slim::Utils::Strings::string { $_[0] }
sub Slim::Plugin::Base::initPlugin {}
sub Slim::Control::Request::subscribe {}
sub Slim::Control::Request::addDispatch {}
our (%OURS, %cmd, %cap);  # the rules in our file, and what LMS goes by at the time
*cmd = *Slim::Player::TranscodingHelper::commandTable; *cap = *Slim::Player::TranscodingHelper::capabilities;
sub Slim::Player::TranscodingHelper::loadConversionTables {
    %cmd = %OURS;
    %cap = map { $_ => {F => 'noArgs'} } keys %OURS;
}
sub Slim::Player::TranscodingHelper::enabledFormat { my $name = shift; !grep { $_ eq $name } @{$PREFS{disabledformats} || []} }
sub Slim::Control::Request::unsubscribe {}
sub Slim::Utils::Log::addLogCategory {}
use Plugins::HiFiDSPCaps::Plugin;
no warnings 'redefine';
local *Plugins::HiFiDSPCaps::Plugin::_exportCaps = sub {};
local *Plugins::HiFiDSPCaps::Plugin::_installLargeFileArtworkHook = sub {};
my $p = 'Plugins::HiFiDSPCaps::Plugin';
"""


class RuleTableTest(unittest.TestCase):
    def test_default_dsd_does_not_override_another_players_native_dsf(self):
        got = run_perl("native", code=PERL_PLUGIN + r"""
my $base = 'dsf-dsf-*-*';
%OURS = ($base => '[hifi-pipeline] --test');
$cmd{$base} = '-';
$cap{$base} = { I => 'noArgs' };
sub Slim::Player::Song::master { $_[0] }
sub Slim::Player::Song::currentTrack { $_[0] }
sub Slim::Player::Song::samplerate { 2822400 }
sub Slim::Player::CapabilitiesHelper::samplerateLimit { 0 }
sub Slim::Player::CapabilitiesHelper::supportedFormats { 'dsf' }
sub Slim::Player::TranscodingHelper::getConvertCommand2 {
    return { command => $cmd{$base}, stdin => $cap{$base}{I} ? 1 : 0, streamformat => 'dsf' };
}
local *Plugins::HiFiDSPCaps::Plugin::_loadProfiles = sub { {} };
local *Plugins::HiFiDSPCaps::Plugin::_effectiveGroupMaxRate = sub { 0 };
local *Plugins::HiFiDSPCaps::Plugin::_recordLiveRoute = sub { $_[2] };
my $song = bless {}, 'Slim::Player::Song';
my @out;
$p->initPlugin;
for ([1], [0], [1, $base]) {
    (my $native, @{$PREFS{disabledformats}}) = @$_;
    local *Plugins::HiFiDSPCaps::Plugin::_desiredContainerForClient = sub { ('dsf', $native, 'p', !$native) };
    my $t = Slim::Player::TranscodingHelper::getConvertCommand2($song, 'dsf', ['I', 'F'], [], []);
    push @out, [$t->{command}, $t->{stdin}];
}
print encode_json(\@out);
""")
        # Unless the settings of LMS switch off its own rule.
        self.assertEqual(got, [["-", 1], ["[hifi-pipeline] --test", 0], ["[hifi-pipeline] --test", 0]])

    def test_streams_and_bitrate_limits(self):
        """The pipeline takes files only, and only MP3 can keep to a limit."""
        got = run_perl("streams", code=PERL_PLUGIN + r"""
sub Slim::Player::Song::master { $_[0] }
sub Slim::Player::Song::currentTrack { $_[0] }
sub Slim::Player::Song::samplerate { 44100 }
sub Slim::Player::CapabilitiesHelper::samplerateLimit { 0 }
sub Slim::Player::CapabilitiesHelper::supportedFormats { qw(flc wav mp3) }
my ($limit, @asked) = 0;
sub Slim::Player::TranscodingHelper::_rateLimit { $limit }
sub Slim::Player::TranscodingHelper::getConvertCommand2 {
    my ($song, $type, $modes, $need, $want, $format) = @_;
    push @asked, $format;
    return { command => $cmd{x} ? "[hifi-pipeline] $format" : '-', streamformat => $format // 'flc' };
}
%OURS = (x => '[hifi-pipeline]');
local *Plugins::HiFiDSPCaps::Plugin::_loadProfiles = sub { {} };
local *Plugins::HiFiDSPCaps::Plugin::_effectiveGroupMaxRate = sub { 0 };
local *Plugins::HiFiDSPCaps::Plugin::_recordLiveRoute = sub { $_[2] };
local *Plugins::HiFiDSPCaps::Plugin::_desiredContainerForClient = sub { ('wav', 0, 'p', 1) };
my $song = bless {}, 'Slim::Player::Song';
$p->initPlugin;
my @out = map { $limit = $_->[1]; Slim::Player::TranscodingHelper::getConvertCommand2($song, 'flc', $_->[0], [], [])->{command} }
    [['I', 'F'], 0], [['I', 'R'], 0], [['I', 'F'], 128];
print encode_json([\@out, \@asked]);
""")
        self.assertEqual(got, [["[hifi-pipeline] wav", "-", "[hifi-pipeline] mp3"], ["wav", None, "mp3"]])

    def test_raw_samples_are_never_taken_for_more_channels_or_a_lower_rate(self):
        """LMS tells the player the rate and the channels of the file, and raw samples say nothing else."""
        got = run_perl("raw", code=PERL_PLUGIN + r"""
our ($channels, $cap);
sub Slim::Player::Song::master { $_[0] }
sub Slim::Player::Song::currentTrack { $_[0] }
sub Slim::Player::Song::samplerate { 96000 }
sub Slim::Player::Song::channels { $channels }
sub Slim::Player::CapabilitiesHelper::samplerateLimit { 0 }
sub Slim::Player::CapabilitiesHelper::supportedFormats { qw(pcm mp3) }
sub Slim::Player::TranscodingHelper::_rateLimit { 0 }
sub Slim::Player::TranscodingHelper::getConvertCommand2 {
    my $format = $_[5] // 'pcm';
    return { command => "[hifi-pipeline] $format", streamformat => $format };
}
%OURS = (x => '[hifi-pipeline]');
local *Plugins::HiFiDSPCaps::Plugin::_loadProfiles = sub { {} };
local *Plugins::HiFiDSPCaps::Plugin::_effectiveGroupMaxRate = sub { $cap };
local *Plugins::HiFiDSPCaps::Plugin::_recordLiveRoute = sub { $_[2] };
local *Plugins::HiFiDSPCaps::Plugin::_clearLiveRoute = sub {};
local *Plugins::HiFiDSPCaps::Plugin::_desiredContainerForClient = sub { ('wav', 0, 'p', 1) };
my $song = bless {}, 'Slim::Player::Song';
$p->initPlugin;
my @out = map { ($channels, $cap, my $format) = @$_; (Slim::Player::TranscodingHelper::getConvertCommand2($song, 'flc', ['I', 'F'], [], [], $format) || {})->{command} }
    [2, 0], [undef, 0], [6, 0], [2, 48000], [2, 0, 'pcm'], [6, 0, 'pcm'], [6, 0, 'mp3'];
print encode_json(\@out);
""")
        pcm, mp3 = "[hifi-pipeline] pcm", "[hifi-pipeline] mp3"
        self.assertEqual(got, [pcm, pcm, mp3, mp3, pcm, None, mp3])

    def test_lms_keeps_its_own_rules_for_what_is_not_ours(self):
        """LMS numbers rules of one kind as it reads them, and looks at no further one after a rule that is switched off."""
        got = run_perl("lms", code=PERL_PLUGIN + r"""
my %theirs = ('flc-flc-*-*' => 'other', 'flc-flc-*-*-2' => '-', 'alc-alc-*-*' => '-', 'aif-aif-*-*' => '[disabled]', 'mp3-mp3-*-*' => '-', 'x-y-*-*' => '[hifi-pipelines]');
%OURS = ('flc-flc-*-*' => '[hifi-pipeline] a', 'flc-flc-*-*-1' => '[hifi-pipeline] b', 'alc-alc-*-*' => '[disabled]', 'aif-aif-*-*' => '[disabled]', 'dsf-dsf-*-aa:bb:cc:dd:ee:12' => '[hifi-pipeline]');
$PREFS{disabledformats} = ['flc-flc-*-*', 'flc-flc-*-*-2'];
my (@seen, $during);
my $look = sub {
    push @seen, [map { my $of = $cap{$_}{of} // 'ours';
        "$_ $cmd{$_}" . ($of eq 'ours' ? '' : ' of LMS') . (Slim::Player::TranscodingHelper::enabledFormat($_) ? '' : ' off') } sort keys %cmd];
};
sub Slim::Player::TranscodingHelper::getConvertCommand2 {
    $look->();
    if (my $code = $during) { undef $during; $code->(); $look->() }
    return wantarray ? ({command => '-', profile => 'flc-flc-*-*', from => $_[2][0]}, 'why') : undef;
}
sub Slim::Player::TranscodingHelper::tokenizeConvertCommand2 { $look->(); return "$_[0]{from} as in " . ($cap{$_[0]{profile}}{of} // 'ours') }
sub Slim::Player::Song::master { $_[0]{player} } sub Slim::Player::Song::currentTrack { $_[0] }
my $orig = \&Slim::Player::TranscodingHelper::getConvertCommand2;
local *Plugins::HiFiDSPCaps::Plugin::_convertCommandForFile = sub { $orig->(@_) };
local *Plugins::HiFiDSPCaps::Plugin::_lrOnTokenize = sub { ({%{$_[0]}}, 0) };
$p->initPlugin;
%cmd = %theirs; %cap = map { $_ => {of => $theirs{$_}} } keys %theirs;
my $ask = sub { my ($song, @rest) = @_; Slim::Player::TranscodingHelper::getConvertCommand2(bless($song, 'Slim::Player::Song'), @rest, [], [], 'flc', 0) };
my $playing = {player => 'me'};
my @out;
my $run = sub { my $case = shift; @seen = (); my @said = $case->(); push @out, [\@said, [@seen]] };
my $both = sub { my ($choice, $error) = $ask->(@_); (Slim::Player::TranscodingHelper::tokenizeConvertCommand2($choice), $error) };
$run->(sub { $both->(@$_) }) for [$playing, 'flc', ['F', 'I']], [$playing, 'flc', ['I', 'R']], [{}, 'flc', ['F']], [$playing, 'mp3', ['F']];
$run->(sub { scalar $ask->($playing, 'flc', ['F']) });
$run->(sub { $during = sub { die "no route\n" }; my $done = eval { $ask->($playing, 'flc', ['F']); 1 }; $look->(); $done ? '' : $@ });
# Others may ask LMS something else while it looks at a file.
$run->(sub { my @said; $during = sub { push @said, $both->({}, 'flc', ['F']); push @said, $both->($playing, 'flc', ['F']) }; $ask->($playing, 'flc', ['F']); @said });
$run->(sub { my ($choice) = $ask->($playing, 'flc', ['F']); Plugins::HiFiDSPCaps::RuleTable::shutdown(); Slim::Player::TranscodingHelper::tokenizeConvertCommand2($choice) });
print encode_json(\@out);
""")
        lms = ["aif-aif-*-* [disabled] of LMS", "alc-alc-*-* - of LMS", "flc-flc-*-* other of LMS off", "flc-flc-*-*-2 - of LMS off", "mp3-mp3-*-* - of LMS",
               "x-y-*-* [hifi-pipelines] of LMS"]
        # Ours go first, and what comes after keeps its distance and whether it is switched off.
        both = ["aif-aif-*-* [disabled]", "aif-aif-*-*-1 [disabled] of LMS", "alc-alc-*-* [disabled]", "alc-alc-*-*-1 - of LMS",
                "dsf-dsf-*-aa:bb:cc:dd:ee:12 [hifi-pipeline]", "flc-flc-*-* [hifi-pipeline] a", "flc-flc-*-*-1 [hifi-pipeline] b",
                "flc-flc-*-*-2 other of LMS off", "flc-flc-*-*-4 - of LMS off", "mp3-mp3-*-* - of LMS", "x-y-*-* [hifi-pipelines] of LMS"]
        # LMS looks up what a command needs by the name of the rule. That of ours comes along, even if the rules changed since.
        filled = [*lms[:2], "flc-flc-*-* other off", *lms[3:]]
        for (said, seen), *want in zip(
            got,
            (["F as in ours", "why"], ["I as in other", "why"], ["F as in other", "why"], ["F as in other", "why"], [None], ["no route\n"],
             ["F as in other", "why", "F as in ours", "why"], ["F as in ours"]),
            ([both, filled], [lms, lms], [lms, lms], [lms, lms], [both], [both, lms], [both, lms, lms, both, None, both], [both, filled]),
        ):
            with self.subTest(want=want[0]):
                self.assertEqual(said, want[0])
                # Within an answer about a file, the command of another one is filled in among the rules of both.
                self.assertEqual([None if at is None else line for line, at in zip(seen, want[1])], want[1])

    def test_without_rules_of_ours_lms_plays_on_its_own(self):
        """The panel writes them when it runs for the first time."""
        got = run_perl("none", code=PERL_PLUGIN + r"""
my $rule = 'dsf-flc-*-02:00:00:00:00:01';
%cmd = ($rule => '[dsdplay] $URL$'); %cap = ($rule => {I => 'noArgs'});
sub Slim::Player::Song::master { bless {}, 'Player' } sub Slim::Player::Song::currentTrack { $_[0] }
sub Slim::Player::TranscodingHelper::getConvertCommand2 { return {command => $cmd{$rule}} }
local *Slim::Player::TranscodingHelper::loadConversionTables = sub { };
$p->initPlugin;
my $song = bless {}, 'Slim::Player::Song';
print encode_json([map { Slim::Player::TranscodingHelper::getConvertCommand2($song, 'dsf', $_, [], [])->{command} } ['I', 'F'], ['I', 'R']]);
""")
        self.assertEqual(got, ["[dsdplay] $URL$"] * 2)

    def test_only_an_installation_in_opt_takes_its_rules_out_of_lms(self):
        """Before any plug-in starts: others copy the tables of LMS, or put rules in another order."""
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "HiFiDSPCaps"
            shutil.copytree(REPO / "lms-plugin/HiFiDSPCaps", package)
            code = PERL_PLUGIN.replace("use Plugins::HiFiDSPCaps::Plugin;", "BEGIN { unshift @INC, $ENV{BOX} if $ENV{BOX}; require Plugins::HiFiDSPCaps::Plugin }") + r"""
my @asked; local *Plugins::HiFiDSPCaps::RuleTable::takeOut = sub { push @asked, @_ };
$p->preinitPlugin; print encode_json(\@asked);
"""
            self.assertEqual(run_perl("pre", code=code), ["/etc/squeezeboxserver/custom-convert.conf"])
            (package / "app").mkdir()
            (Path(tmp) / "inc").mkdir()
            (Path(tmp) / "inc/Plugins").symlink_to(tmp)
            self.assertEqual(run_perl("pre", code=code, BOX=f"{tmp}/inc"), [])

    def test_the_end_of_the_old_track_does_not_forget_the_new_one(self):
        got = run_perl("stop", code=PERL_PLUGIN + r"""
{ package Request; sub new { bless {}, $_[0] } sub client { bless {}, 'Player' } sub isCommand { 1 } }
{ package Player; sub controller { $_[0] } sub isStopped { $main::stopped } }
our $stopped; my @said;
local *Plugins::HiFiDSPCaps::Plugin::_gjForgetClient = sub { push @said, 'forgotten' };
local *Plugins::HiFiDSPCaps::Plugin::_lrOnPlaylistEvent = sub { push @said, $_[1]; 0 };
for (1, 0) { $stopped = $_; Plugins::HiFiDSPCaps::Plugin::_onPlaylistEvent(Request->new) }
print encode_json(\@said);
""")
        self.assertEqual(got, [1, "forgotten", 0])

    def test_rules_change_without_a_restart_and_partial_loads_are_refused(self):
        result = run_perl("rules", code=r"""
use strict;
use warnings;
use Digest::SHA qw(sha256_hex);
use File::Spec;
use File::Temp qw(tempdir);
use JSON::PP;
use Plugins::HiFiDSPCaps::DsdFormat;
use Plugins::HiFiDSPCaps::RuleTable;

my ($dispatch, $fail);
our (%cmd, %cap);
*cmd = *Slim::Player::TranscodingHelper::commandTable; *cap = *Slim::Player::TranscodingHelper::capabilities;
my $json = JSON::PP->new->canonical;
my ($etc, $other) = map { tempdir(CLEANUP => 1) } 1, 2;
my $file = "$etc/custom-convert.conf";

sub Slim::Control::Request::addDispatch { $dispatch = $_[1][3] }
sub getParam { return $_[0]{arg} }
sub addResult { $_[0]{$_[1]} = $_[2] }
sub setStatusDone { $_[0]{done} = 1 }
sub rpc {
    my $r = bless {arg => shift};
    $dispatch->($r);
    die "no response" unless $r->{done};
    return $r;
}
# [kind of rule, command] in the order of the file. Returns the digest of the file.
sub rules {
    my ($to, @rules) = @_;
    my $text = join '', map { join(' ', split /-/, $_->[0]) . "\n\t$_->[1]\n" } @rules;
    open my $out, '>', $to or die $!;
    print $out $text;
    close $out or die $!;
    return sha256_hex($text);
}
# As LMS does it: the last file first, and a number for each further rule of a kind.
sub Slim::Utils::OSDetect::dirsFor { return $etc }
sub Slim::Utils::PluginManager::dirsFor { return $other }
sub Slim::Player::TranscodingHelper::enabledFormat { 1 }
sub Slim::Player::TranscodingHelper::catdir { return File::Spec->catdir(@_) }
sub Slim::Player::TranscodingHelper::loadConversionTables {
    die "loaded on top of old rules" if %cmd || %cap;
    my @files = map { my $dir = $_; map { Slim::Player::TranscodingHelper::catdir($dir, $_) } 'convert.conf', 'custom-convert.conf', 'slimserver-convert.conf' } Slim::Utils::OSDetect::dirsFor('convert');
    push @files, map { Slim::Player::TranscodingHelper::catdir($_, 'custom-convert.conf') } Slim::Utils::PluginManager->dirsFor('convert');
    for my $name (reverse @files) {
        -r $name && open my $in, '<', $name or next;
        while (my $line = <$in>) {
            my $kind = join '-', split ' ', $line; my $n = grep { /\A\Q$kind\E(?:-\d+)?\z/ } keys %cmd;
            $kind .= "-$n" if $n;
            ($cmd{$kind}) = <$in> =~ /\A\s*(.*?)\s*\z/;
            $cap{$kind} = {of => $cmd{$kind}, F => 'noArgs', T => 'START=--start=%s', U => 'END=--end=%u', E => {NOSTART => 'I'}};
        }
    }
    die "failed after reading" if $fail;
}
# What a file that is played is chosen from.
sub during { Plugins::HiFiDSPCaps::RuleTable::withOurs(sub { return $json->encode([\%cmd, \%cap]) }) }

my $native = 'dsf-dsf-*-*';
my $hifi = '[hifi-pipeline] --file $FILE$ $START$ $END$';
my @pcm = ((map { my $in = $_; map { ["$in-$_-*-*", $hifi] } qw(wav flc pcm mp3) } qw(flc dsf)),
    map { [$_, '[disabled]'] } qw(flc-aif-*-* flc-flc-transcode-* aif-aif-*-* alc-alc-*-*));
# Another plug-in and LMS have rules of the same kinds, some of them the same as ours.
rules("$other/custom-convert.conf", ['flc-wav-*-*', 'other'], ['flc-aif-*-*', '[disabled]'], ['flc-aif-*-*', 'theirs'], ['alc-alc-*-*', '[disabled]']);
rules("$etc/convert.conf", ['flc-wav-*-*', '-'], ['flc-wav-*-*', 'last'], [$native, '-'], ['flc-aif-*-*', 'aiff'], ['aif-aif-*-*', '[disabled]']);
Slim::Player::TranscodingHelper::loadConversionTables();
delete $cmd{'flc-wav-*-*-1'}; delete $cap{'flc-wav-*-*-1'};
$cmd{mine} = 'x'; $cap{mine} = {of => 'x'};
my $lms = $json->encode([\%cmd, \%cap]);
%cmd = %cap = ();
# In /opt, LMS has read our rules as well, after those of the other plug-in and before its own.
my $first = rules($file, @pcm, [$native, $hifi], ['old-x-*-*', 'obsolete']);
Slim::Player::TranscodingHelper::loadConversionTables();
delete $cmd{'flc-wav-*-*-2'}; delete $cap{'flc-wav-*-*-2'};
$cmd{mine} = 'x'; $cap{mine} = {of => 'x'};
for (1, 2) {    # the second time, they are gone already
    Plugins::HiFiDSPCaps::RuleTable::takeOut($file);
    Plugins::HiFiDSPCaps::RuleTable::init($file, {flc => 1, dsf => 1});
    die "unsupported" unless rpc("probe")->{supported};
    die "left in LMS: " . $json->encode([\%cmd, \%cap]) . " and not $lms" unless $lms eq $json->encode([\%cmd, \%cap]);
}
Plugins::HiFiDSPCaps::RuleTable::withOurs(sub {
    die "not ours first" unless $cmd{'flc-wav-*-*'} eq $hifi && $cmd{'flc-wav-*-*-1'} eq 'other' && $cmd{'flc-wav-*-*-3'} eq 'last' && $cmd{'old-x-*-*'};
    die "not in order" unless join(' ', map { $cmd{"flc-aif-*-*$_"} } '', '-1', '-2', '-3') eq '[disabled] [disabled] theirs aiff';
});
my $dsd = rules($file, @pcm, ['flc-dsf-*-*', $hifi], [$native, $hifi], [$native, 'second']);
die "reload" unless rpc($dsd)->{sha256} eq $dsd;
$cmd{dynamic} = 'added later'; $cap{dynamic} = {of => 'added later'};
Plugins::HiFiDSPCaps::RuleTable::withOurs(sub {
    die "obsolete" if exists $cmd{'old-x-*-*'} || exists $cap{'old-x-*-*'};
    die "lost additions" unless $cmd{mine} && $cmd{dynamic};
    die "bad duplicate" unless $cmd{$native} eq $hifi && $cmd{"$native-1"} eq 'second' && $cmd{"$native-2"} eq '-';
});
delete $cmd{dynamic}; delete $cap{dynamic};
my $before = during();
sub reject {
    die "accepted invalid load" if rpc(shift)->{sha256};
    die "changed our rules" unless $before eq during();
    die "changed those of LMS" unless $lms eq $json->encode([\%cmd, \%cap]);
}
reject($first);
$fail = 1;
reject($dsd);
$fail = 0;
for my $bad (['dsf-mp3-*-*', '-'], ['alc-alc-*-*', '-'], ['flc-wav-*-*', '[hifi-pipeline] --file']) {
    reject(rules($file, map { $_->[0] eq $bad->[0] ? $bad : $_ } @pcm));
}
reject(rules($file, @pcm, ['flc-dsf-*-00:01:02:03:04:05', $hifi]));
reject(rules($file, @pcm[0 .. 5]));
reject(rules($file, [$native, '-']));
unlink $file or die $!;
reject($dsd);
my $good = rules($file, @pcm);
die "retry" unless rpc($good)->{sha256} eq $good;
Plugins::HiFiDSPCaps::RuleTable::withOurs(sub {
    die "stale duplicate" unless $cmd{$native} eq '-' && !exists $cmd{"$native-1"} && !exists $cap{"$native-1"};
});
Plugins::HiFiDSPCaps::RuleTable::shutdown();
die "still active" if rpc("probe")->{supported} || rpc($good)->{sha256} || Plugins::HiFiDSPCaps::RuleTable::haveOurs();
print encode_json(["ok"]);
""")
        self.assertEqual(result, ["ok"])
