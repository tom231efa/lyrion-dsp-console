package Plugins::HiFiDSPCaps::Plugin;

use strict;
use warnings;

use base qw(Slim::Plugin::Base);

use File::Basename qw(dirname);
use File::Spec;
use JSON::XS::VersionOneAndTwo;
use Scalar::Util qw(blessed);
use Slim::Control::Request;
use Slim::Music::Info;
use Slim::Player::CapabilitiesHelper;
use Slim::Player::Client;
use Slim::Player::Squeezebox;
use Slim::Player::TranscodingHelper;
use Slim::Utils::Log;
use Slim::Utils::Prefs;
use Slim::Utils::Strings;

BEGIN {
    my $dir = dirname(File::Spec->rel2abs(__FILE__));
    for my $mod (qw(StrictJson EffectRules DsdFormat ConfigValidator GaplessJoin LiveRoute RuleTable Host Panel Material)) {
        my $inc_key = "Plugins/HiFiDSPCaps/$mod.pm";
        if (!$INC{$inc_key}) {
            my $sibling = File::Spec->catfile($dir, "$mod.pm");
            if (-f $sibling) {
                require $sibling;
                $INC{$inc_key} = $sibling;
            } else {
                require $inc_key;
            }
        }
        "Plugins::HiFiDSPCaps::$mod"->import();
    }
}

my $CAPS_FILE = '/mnt/hifi-dsp/player_caps.json';
my $DIR = dirname(File::Spec->rel2abs(__FILE__));
my $watching_prefs = 0;
my $ORIG_GET_CONVERT;
my $ORIG_TOKENIZE_CONVERT;
my $ORIG_PCM_SAMPLE_SIZES;
my $undoTrackStarted;
my $undoStreamingFailed;
my $ORIG_IMAGERESIZER_RESIZE;
my $ORIG_GDRESIZER_RESIZE;

my %LOSSLESS_IN = map { $_ => 1 } qw(flc wav aif alc alcx wvp dsf dff);
my %LEGACY_MODEL_MAX = (
    slimp3       => 48000,
    squeezebox   => 48000,
    squeezebox2  => 48000,
    boom         => 48000,
    receiver     => 48000,
    softsqueeze  => 48000,
    squeezeslave => 48000,
    fab4         => 96000,
    baby         => 96000,
    transporter  => 96000,
);

my $log = Slim::Utils::Log->addLogCategory({
    category     => 'plugin.hifidspcaps',
    defaultLevel => 'WARN',
    description  => 'PLUGIN_HIFIDSPCAPS',
});

sub _hookController {
    my ($slot, $callback) = @_;
    my $prior = *{$slot}{CODE} or return;
    my $enabled = 1;
    my $hook = sub { return $enabled ? $callback->($prior, @_) : $prior->(@_) };
    no warnings 'redefine';
    *{$slot} = $hook;
    return sub {
        # A later plugin may still call this generation, even after it restores its predecessor.
        $enabled = 0;
        *{$slot} = $prior if *{$slot}{CODE} == $hook;
    };
}

sub _onStreamingFailed {
    my $prior = shift;
    my ($controller) = @_;
    my $queue = $controller->songqueue();
    return $prior->(@_) unless @$queue == 2 && _lrPipelineFormat($queue->[0]);

    # LMS drops the failed prefetch before nextsong looks up the index. Starting from the
    # playing track retries the same broken file until LMS gives up with an empty buffer.
    my $index = $queue->[0]->index();
    my $next = \&Slim::Player::StreamingController::nextsong;
    no warnings 'redefine';
    local *Slim::Player::StreamingController::nextsong = sub {
        return $next->(@_) unless @_ == 2 && $_[0] == $controller && !defined($_[1]) && defined($index);
        my $from = $index;
        undef $index;
        return $next->($controller, $from);
    };
    return $prior->(@_);
}

# LMS does this for all plug-ins before it starts the first.
sub preinitPlugin {
    Plugins::HiFiDSPCaps::RuleTable::takeOut(hostRulesFile()) unless -d File::Spec->catdir($DIR, 'app');
}

sub initPlugin {
    my $class = shift;
    $class->SUPER::initPlugin(@_);
    my $web = main->can('WEBUI') && main->WEBUI;
    my $usable = hostInit($DIR);
    if ($web) {
        require Plugins::HiFiDSPCaps::Settings;
        Plugins::HiFiDSPCaps::Settings->new;
    }
    if (!$usable) {
        # Music then plays as it would without the plug-in.
        $log->error(Slim::Utils::Strings::string(hostProblem()));
        return;
    }
    my $why = _rules()->{missing};
    $log->error("No preset can be played without the rules of the effects. $why") if $why;
    hostWriteState();
    Slim::Utils::Prefs::preferences('server')->setChange(sub { hostWriteState() }, qw(language httpport mediadirs ignoreInAudioScan authorize username password))
        unless $watching_prefs++;
    if ($web) {
        panelStart();
        Slim::Web::Pages->addPageLinks('plugins', { PLUGIN_HIFIDSPCAPS => panelUrl() });
        Slim::Web::Pages->addPageLinks('icons', { PLUGIN_HIFIDSPCAPS => 'plugins/HiFiDSPCaps/html/images/icon_svg.png' });
    }
    Plugins::HiFiDSPCaps::RuleTable::init(hostRulesFile(), \%LOSSLESS_IN);

    # Distinct named callbacks so LMS Request::subscribe (%listeners keyed by coderef)
    # never overwrites client, sync, power, or mixer volume listeners.
    Slim::Control::Request::subscribe(\&_onClientEvent, [['client'], ['new', 'reconnect', 'disconnect', 'forget']]);
    Slim::Control::Request::subscribe(\&_onSyncEvent,   [['sync']]);
    Slim::Control::Request::subscribe(\&_onPowerEvent,  [['power']]);
    Slim::Control::Request::subscribe(\&_onMixerEvent,  [['mixer'], ['volume', 'muting']]);
    Slim::Control::Request::subscribe(\&_onPlaylistEvent, [['playlist'], ['newsong', 'stop', 'pause', 'jump']]);
    Slim::Control::Request::subscribe(\&_onQueueEvent, [['playlist', 'prefset']]);
    Slim::Control::Request::subscribe(\&hostLibraryScanned, [['rescan'], ['done']]);

    if (!$ORIG_GET_CONVERT && defined(&Slim::Player::TranscodingHelper::getConvertCommand2)) {
        $ORIG_GET_CONVERT = \&Slim::Player::TranscodingHelper::getConvertCommand2;
        no warnings 'redefine';
        *Slim::Player::TranscodingHelper::getConvertCommand2 = \&_wrappedGetConvertCommand2;
    }

    if (!$ORIG_TOKENIZE_CONVERT && defined(&Slim::Player::TranscodingHelper::tokenizeConvertCommand2)) {
        $ORIG_TOKENIZE_CONVERT = \&Slim::Player::TranscodingHelper::tokenizeConvertCommand2;
        no warnings 'redefine';
        *Slim::Player::TranscodingHelper::tokenizeConvertCommand2 = \&_wrappedTokenizeConvertCommand2;
    }

    if (!$ORIG_PCM_SAMPLE_SIZES && defined(&Slim::Player::Squeezebox::pcm_sample_sizes)) {
        $ORIG_PCM_SAMPLE_SIZES = \&Slim::Player::Squeezebox::pcm_sample_sizes;
        no warnings 'redefine';
        *Slim::Player::Squeezebox::pcm_sample_sizes = \&_wrappedPcmSampleSizes;
    }

    $undoTrackStarted ||= _hookController(\*Slim::Player::StreamingController::playerTrackStarted, sub {
        my $prior = shift;
        return if _gjLateStart($_[0]);
        return $prior->(@_);
    });
    $undoStreamingFailed ||= _hookController(\*Slim::Player::StreamingController::playerStreamingFailed, \&_onStreamingFailed);

    _installLargeFileArtworkHook();
    _exportCaps();
}

sub postinitPlugin {
    my $class = shift;
    return if hostProblem();
    Plugins::HiFiDSPCaps::Material::register(panelUrl());
    return;
}

sub shutdownPlugin {
    panelStop();
    return if hostProblem();
    Plugins::HiFiDSPCaps::RuleTable::shutdown();
    Slim::Control::Request::unsubscribe(\&_onClientEvent);
    Slim::Control::Request::unsubscribe(\&_onSyncEvent);
    Slim::Control::Request::unsubscribe(\&_onPowerEvent);
    Slim::Control::Request::unsubscribe(\&_onMixerEvent);
    Slim::Control::Request::unsubscribe(\&_onPlaylistEvent);
    Slim::Control::Request::unsubscribe(\&_onQueueEvent);
    Slim::Control::Request::unsubscribe(\&hostLibraryScanned);

    if ($ORIG_GET_CONVERT) {
        no warnings 'redefine';
        *Slim::Player::TranscodingHelper::getConvertCommand2 = $ORIG_GET_CONVERT;
        $ORIG_GET_CONVERT = undef;
    }

    if ($ORIG_TOKENIZE_CONVERT) {
        no warnings 'redefine';
        *Slim::Player::TranscodingHelper::tokenizeConvertCommand2 = $ORIG_TOKENIZE_CONVERT;
        $ORIG_TOKENIZE_CONVERT = undef;
    }

    if ($ORIG_PCM_SAMPLE_SIZES) {
        no warnings 'redefine';
        *Slim::Player::Squeezebox::pcm_sample_sizes = $ORIG_PCM_SAMPLE_SIZES;
        $ORIG_PCM_SAMPLE_SIZES = undef;
    }

    if ($undoTrackStarted) {
        $undoTrackStarted->();
        $undoTrackStarted = undef;
    }
    if ($undoStreamingFailed) {
        $undoStreamingFailed->();
        $undoStreamingFailed = undef;
    }

    if ($ORIG_IMAGERESIZER_RESIZE) {
        no warnings 'redefine';
        *Slim::Utils::ImageResizer::resize = $ORIG_IMAGERESIZER_RESIZE;
        $ORIG_IMAGERESIZER_RESIZE = undef;
    }

    if ($ORIG_GDRESIZER_RESIZE) {
        no warnings 'redefine';
        *Slim::Utils::GDResizer::resize = $ORIG_GDRESIZER_RESIZE;
        $ORIG_GDRESIZER_RESIZE = undef;
    }

    _lrResetAll();
    _exportCaps();
}

sub _installLargeFileArtworkHook {
    if (!$ORIG_IMAGERESIZER_RESIZE) {
        eval { require Slim::Utils::ImageResizer; };
        if (!$@ && (my $orig = Slim::Utils::ImageResizer->can('resize'))) {
            $ORIG_IMAGERESIZER_RESIZE = $orig;
            no warnings 'redefine';
            *Slim::Utils::ImageResizer::resize = sub {
                my ($class, $file, @rest) = @_;
                if (my $ref = _extractLargeFileCoverRef($file)) {
                    $file = $ref;
                }
                return $ORIG_IMAGERESIZER_RESIZE->($class, $file, @rest);
            };
        }
    }
    if (!$ORIG_GDRESIZER_RESIZE) {
        eval { require Slim::Utils::GDResizer; };
        if (!$@ && (my $orig = Slim::Utils::GDResizer->can('resize'))) {
            $ORIG_GDRESIZER_RESIZE = $orig;
            no warnings 'redefine';
            *Slim::Utils::GDResizer::resize = sub {
                my ($class, %args) = @_;
                if (!defined($args{original}) && (my $ref = _extractLargeFileCoverRef($args{file}))) {
                    $args{original} = $ref;
                    delete $args{file};
                }
                return $ORIG_GDRESIZER_RESIZE->($class, %args);
            };
        }
    }
}

sub _onClientEvent {
    my ($request) = @_;
    if ($request && blessed($request) && $request->can('isCommand') && $request->can('client')) {
        if ($request->isCommand([['client'], ['disconnect']]) || $request->isCommand([['client'], ['forget']])) {
            my $c = eval { $request->client() };
            if ($c && $c->can('id') && $c->id) {
                _lrClearClient($c->id);
                _gjForgetClient($c);
            }
        }
    }
    _exportCaps();
}
sub _onSyncEvent   { _exportCaps(); }
sub _onPowerEvent  { _exportCaps(); }
sub _onMixerEvent  { _exportCaps(); }
sub _onPlaylistEvent {
    my ($request) = @_;
    return unless $request && blessed($request) && $request->can('client');
    my $c = eval { $request->client() };
    return unless $c;
    my $is_stop = ($request->can('isCommand') && $request->isCommand([['playlist'], ['stop']])) ? 1 : 0;
    # LMS reports the end of the old track after it has opened the one that was chosen instead.
    $is_stop = 0 if $is_stop && !eval { $c->controller->isStopped };
    my $changed = _lrOnPlaylistEvent($c, $is_stop);    # what another player goes on with is its own from here on
    _gjForgetClient($c) if $is_stop;
    _exportCaps() if $changed;
}

sub _onQueueEvent {
    my ($request) = @_;
    my $pref = $request->isCommand([['prefset']]) ? $request->getParam('_prefname') // '' : undef;
    return if defined($pref) && $pref !~ /\A(?:replayGainMode|transitionType|transitionSmart|repeat)\z/;
    my $client = eval { $request->client() };
    _gjQueueChanged($client) if $client;
}

sub _wrappedTokenizeConvertCommand2 {
    my ($transcoder, @rest) = @_;
    return $ORIG_TOKENIZE_CONVERT->(@_) unless $ORIG_TOKENIZE_CONVERT;
    my ($new_tc, $changed_live) = _lrOnTokenize($transcoder);
    _exportCaps() if $changed_live;
    # LMS looks up by the name of the rule how to say where to start and the like. The name may stand for another one by now.
    my $caps = ref $transcoder eq 'HASH' ? $transcoder->{hifiRule} : undef;
    return Plugins::HiFiDSPCaps::RuleTable::withoutOurs($ORIG_TOKENIZE_CONVERT, $new_tc, @rest) unless $caps;
    local $Slim::Player::TranscodingHelper::capabilities{$transcoder->{profile}} = $caps;
    return $ORIG_TOKENIZE_CONVERT->($new_tc, @rest);
}

# LMS announces the sample size and channel count of the source file, but the pipeline's WAV is always 24-bit stereo.
# Squeezelite sizes its stream buffer in whole frames of what was announced; when that is not a multiple of the real
# 6 bytes it can drop the last buffer of a track. '2' means 3 bytes a sample, '5' means 6 for an odd channel count.
sub _wrappedPcmSampleSizes {
    my ($client, $track) = @_;
    my $song = eval { $client->controller()->streamingSong() };
    if (_lrPipelineFormat($song) eq 'wav') {
        my $channels = eval { $track->channels() } || 2;
        return $channels % 2 ? '5' : '2';
    }
    return $ORIG_PCM_SAMPLE_SIZES->(@_);
}

sub _resolvedCapsPath {
    my $raw = $ENV{HIFI_PLAYER_CAPS} || $CAPS_FILE;
    return File::Spec->rel2abs($raw);
}

sub _recordLiveRoute {
    my ($song, $client, $item, $actual_fmt, $in_type, $track, $is_native_dsd, $is_dst, $pid) = @_;
    my ($new_item, $promoted) = _lrRegisterRoute(
        $song, $client, $item, $actual_fmt, $in_type, $track, $is_native_dsd, $is_dst, $pid
    );
    _exportCaps() if $promoted;
    return $new_item;
}

sub _clearLiveRoute {
    my ($client, $song) = @_;
    return unless $client && $client->id;
    if (_lrClearClient($client->id, $client, $song)) {
        _exportCaps();
    }
}

sub _effectiveGroupMaxRate {
    my ($client, $data) = @_;
    my $min_rate = 0;
    my $dev_rates = (ref($data) eq 'HASH' && ref($data->{device_max_rates}) eq 'HASH')
        ? $data->{device_max_rates} : {};
    my %dev_lc;
    for my $k (keys %$dev_rates) {
        my $nk = lc($k);
        $nk =~ s/^\s+|\s+$//g;
        my $rv = $dev_rates->{$k};
        next unless defined($rv) && !ref($rv) && $rv =~ /^\d+$/ && $rv > 0;
        my $iv = int($rv);
        $dev_lc{$nk} = $iv if !exists($dev_lc{$nk}) || $iv < $dev_lc{$nk};
    }

    my @members = $client->syncGroupActiveMembers();
    @members = ($client) unless @members;

    for my $m (@members) {
        next unless $m;
        my @caps;
        my $hw = int($m->maxSupportedSamplerate() || 0);
        push @caps, $hw if $hw > 0;
        my $mdl = lc($m->model() || '');
        push @caps, $LEGACY_MODEL_MAX{$mdl} if $LEGACY_MODEL_MAX{$mdl};
        my $mid = lc($m->id() // '');
        $mid =~ s/^\s+|\s+$//g;
        if ($mid ne '' && exists $dev_lc{$mid}) {
            push @caps, $dev_lc{$mid};
        }
        for my $r (@caps) {
            $min_rate = $r if !$min_rate || $r < $min_rate;
        }
    }
    return $min_rate;
}

sub _isReadOnlyRouteProbe {
    my ($need) = @_;
    if (ref($need) eq 'ARRAY' && grep { defined($_) && $_ eq 'T' } @$need) {
        return 1;
    }
    for my $lvl (1 .. 24) {
        my @c = caller($lvl);
        last unless @c;
        return 1 if defined($c[3]) && $c[3] =~ /\ASlim::Player::(?:Song::canSeek|(?:\w+::)+canDoSeek)\z/;
    }
    return 0;
}

sub _wrappedGetConvertCommand2 {
    my ($song, $type, $modes) = @_;
    # Only lossless files that a player plays go through the pipeline. LMS plays radio and streaming services itself, and
    # converts the files that others fetch from it.
    my $file = blessed($song) && $song->isa('Slim::Player::Song') && $song->master() && (ref $modes ne 'ARRAY' || grep { $_ eq 'F' } @$modes);
    my $track = $file ? $song->currentTrack() : undef;
    $type ||= Slim::Music::Info::contentType($track) if $track;
    return Plugins::HiFiDSPCaps::RuleTable::withoutOurs($ORIG_GET_CONVERT, @_)
        unless $file && $type && $LOSSLESS_IN{$type} && Plugins::HiFiDSPCaps::RuleTable::haveOurs();

    my $list = wantarray;
    my @got = Plugins::HiFiDSPCaps::RuleTable::withOurs(sub {
        my @found = $list ? _convertCommandForFile(@_) : scalar _convertCommandForFile(@_);
        $found[0]{hifiRule} = $Slim::Player::TranscodingHelper::capabilities{$found[0]{profile} // ''} if ref $found[0] eq 'HASH';
        return @found;
    }, @_);
    return $list ? @got : $got[0];
}

sub _convertCommandForFile {
    my ($songOrTrack, $type, $streamModes, $need, $want, $formatOverride, $rateOverride) = @_;
    my $track  = $songOrTrack->currentTrack();
    my $client = $songOrTrack->master();
    my $in_type = $type || Slim::Music::Info::contentType($track);

    my $is_probe = _isReadOnlyRouteProbe($need);
    _clearCompetingDsdplayRules() if $in_type eq 'dsf' || $in_type eq 'dff';
    my $data = _loadProfiles();
    my $hw_sr_limit = int(Slim::Player::CapabilitiesHelper::samplerateLimit($songOrTrack) || 0);
    my $group_cap   = _effectiveGroupMaxRate($client, $data);

    my $eff_sr_limit = $hw_sr_limit;
    if ($group_cap > 0 && (!$eff_sr_limit || $group_cap < $eff_sr_limit)) {
        $eff_sr_limit = $group_cap;
    }

    my $needs_d = $hw_sr_limit > 0 ? 1 : 0;
    if (!$needs_d && ref($need) eq 'ARRAY') {
        $needs_d = (grep { $_ eq 'D' } @$need) ? 1 : 0;
    }
    if (!$needs_d && $track) {
        my $srate = int($track->samplerate() || 0);
        if ($srate > 0 && $eff_sr_limit > 0 && $srate > $eff_sr_limit) {
            $needs_d = 1;
        }
    }

    # Raw samples say nothing about themselves, and LMS tells the player the rate and the channels of the file.
    my $never_raw = $needs_d || (($track && $track->can('channels') && $track->channels()) || 2) > 2;

    my $eff_need = $need;
    if ($needs_d) {
        my @n = ref($need) eq 'ARRAY' ? @$need : ();
        push @n, 'D' unless grep { $_ eq 'D' } @n;
        $eff_need = \@n;
    }

    my ($desired, $desired_native, $pid, $requires_dsp) = _desiredContainerForClient($client, $in_type, $track, $eff_sr_limit);
    $requires_dsp = 0 unless defined $requires_dsp;
    my $is_dst = ($in_type eq 'dff') ? (_isDstCompressedDff($track) ? 1 : 0) : 0;

    my $has_dsp_table = 0;
    {
        my $ct = \%Slim::Player::TranscodingHelper::commandTable;
        if (ref($ct) eq 'HASH') {
            for my $cv (values %$ct) {
                if (defined $cv && $cv =~ /hifi-pipeline/i) {
                    $has_dsp_table = 1;
                    last;
                }
            }
        }
    }

    # Unified route validator applied across explicit override, candidates, AND final fallback:
    # prevents LMS's native '-' passthrough (or non-DSP built-in decoder when DSP is active)
    # from bypassing active DSP or sync-group sample-rate limits.
    my $route_rejected = sub {
        my ($item, $cand_fmt) = @_;
        return 1 unless defined $item;
        return 0 unless ref($item) eq 'HASH';
        my $fmt = $item->{streamformat} || $cand_fmt || '';
        return 1 if $never_raw && $fmt eq 'pcm';
        my $has_cmd = defined($item->{command});
        my $cmd = $has_cmd ? $item->{command} : '';
        if ($has_cmd && $cmd eq '-') {
            if ($in_type eq 'dsf' || $in_type eq 'dff') {
                return 1 unless ($desired_native && $fmt eq $in_type);
            } elsif ($needs_d || $requires_dsp) {
                return 1;
            }
        }
        if ($has_cmd && $has_dsp_table && $requires_dsp && $cmd !~ /\A\s*\[hifi-pipeline\](?:\s|\z)/i) {
            return 1;
        }
        if (($fmt eq 'dsf' || $fmt eq 'dff') && !$desired_native && defined($desired) && $desired ne $fmt) {
            return 1;
        }
        return 0;
    };

    # With a DSD default, LMS numbers the built-in DSF passthrough after our wildcard.
    my $base = 'dsf-dsf-*-*';
    my $ct = \%Slim::Player::TranscodingHelper::commandTable;
    my $cp = \%Slim::Player::TranscodingHelper::capabilities;
    my $native = $desired_native && $in_type eq 'dsf' && ($ct->{$base} // '') =~ /^\[hifi-pipeline\]/
        ? (grep { /^\Q$base\E-\d+$/ && $ct->{$_} eq '-' && Slim::Player::TranscodingHelper::enabledFormat($_) } keys %$ct)[0] : undef;
    local $ct->{$base} = $ct->{$native} if $native;
    local $cp->{$base} = $cp->{$native} if $native;

    # Honor explicit $formatOverride while strictly enforcing downsampling & DSP route checks.
    if ($formatOverride) {
        if ($never_raw && $formatOverride eq 'pcm') {
            _clearLiveRoute($client, $songOrTrack) unless $is_probe;
            return wantarray ? (undef, $needs_d ? 'UNSUPPORTED_SAMPLE_RATE' : 'UNSUPPORTED_FORMAT') : undef;
        }
        my @res = $ORIG_GET_CONVERT->(
            $songOrTrack, $type, $streamModes, $eff_need, $want, $formatOverride, $rateOverride
        );
        if (defined $res[0] && !$route_rejected->($res[0], $formatOverride)) {
            if ($needs_d && ref($res[0]) eq 'HASH' && $eff_sr_limit > 0) {
                $res[0] = { %{ $res[0] }, samplerateLimit => $eff_sr_limit };
            }
            my $actual_fmt = (ref($res[0]) eq 'HASH' && $res[0]->{streamformat}) ? $res[0]->{streamformat} : $formatOverride;
            my $nat = ($desired_native && $actual_fmt eq $in_type) ? 1 : 0;
            $res[0] = _recordLiveRoute($songOrTrack, $client, $res[0], $actual_fmt, $in_type, $track, $nat, $is_dst, $pid) unless $is_probe;
            return wantarray ? @res : $res[0];
        }
        _clearLiveRoute($client, $songOrTrack) unless $is_probe;
        my $err = $res[1] || ($needs_d ? 'UNSUPPORTED_SAMPLE_RATE' : 'UNSUPPORTED_FORMAT');
        return wantarray ? (undef, $err) : undef;
    }

    if ($desired) {
        my @supported = Slim::Player::CapabilitiesHelper::supportedFormats($client);
        my %sup = map { $_ => 1 } @supported;

        # Choose exact preset container if supported by the player/sync-group.
        my @candidates = ($desired, 'flc', 'wav', ($never_raw ? () : ('pcm')), 'mp3');
        # "Bitrate limiting" of the player: only MP3 can keep to it.
        unshift @candidates, 'mp3' if eval { Slim::Player::TranscodingHelper::_rateLimit($client, $in_type, 0) };
        my %seen;
        for my $cand (@candidates) {
            next if $seen{$cand}++;
            next if $never_raw && $cand eq 'pcm';
            next unless $sup{$cand};
            my @res = $ORIG_GET_CONVERT->(
                $songOrTrack, $type, $streamModes, $eff_need, $want, $cand, $rateOverride
            );
            if (defined $res[0] && !$route_rejected->($res[0], $cand)) {
                if ($needs_d && ref($res[0]) eq 'HASH' && $eff_sr_limit > 0) {
                    $res[0] = { %{ $res[0] }, samplerateLimit => $eff_sr_limit };
                }
                my $actual_fmt = (ref($res[0]) eq 'HASH' && $res[0]->{streamformat}) ? $res[0]->{streamformat} : $cand;
                my $nat = ($desired_native && $actual_fmt eq $in_type) ? 1 : 0;
                $res[0] = _recordLiveRoute($songOrTrack, $client, $res[0], $actual_fmt, $in_type, $track, $nat, $is_dst, $pid) unless $is_probe;
                return wantarray ? @res : $res[0];
            }
        }
    }

    # Fallback with $eff_need and route_rejected strictly enforced: NEVER fall back to
    # native '-' or non-DSP command when DSP/rate-cap is required.
    my @fb = $ORIG_GET_CONVERT->(
        $songOrTrack, $type, $streamModes, $eff_need, $want, $formatOverride, $rateOverride
    );
    if (!defined($fb[0]) || $route_rejected->($fb[0], '')) {
        _clearLiveRoute($client, $songOrTrack) unless $is_probe;
        my $err = $fb[1] || ($needs_d ? 'UNSUPPORTED_SAMPLE_RATE' : 'UNSUPPORTED_FORMAT');
        return wantarray ? (undef, $err) : undef;
    }
    if ($needs_d && ref($fb[0]) eq 'HASH' && $eff_sr_limit > 0) {
        $fb[0] = { %{ $fb[0] }, samplerateLimit => $eff_sr_limit };
    }
    my $actual_fmt = (ref($fb[0]) eq 'HASH' && $fb[0]->{streamformat}) ? $fb[0]->{streamformat} : '';
    my $nat = ($desired_native && $actual_fmt eq $in_type) ? 1 : 0;
    $fb[0] = _recordLiveRoute($songOrTrack, $client, $fb[0], $actual_fmt, $in_type, $track, $nat, $is_dst, $pid) unless $is_probe;
    return wantarray ? @fb : $fb[0];
}

sub _exportCaps {
    my %out;
    my %active_ids;
    my $caps_path = _resolvedCapsPath();
    my $dir = dirname($caps_path);

    for my $client (Slim::Player::Client::clients()) {
        next unless $client && $client->id;
        my $id = lc($client->id);
        $active_ids{$id} = 1;
        my $own_rate = int($client->maxSupportedSamplerate() || 48000);
        my $group_rate = 0;
        my @members;

        for my $member ($client->syncGroupActiveMembers()) {
            next unless $member;
            my $mr = int($member->maxSupportedSamplerate() || 48000);
            if ($mr > 0 && (!$group_rate || $mr < $group_rate)) {
                $group_rate = $mr;
            }
            push @members, lc($member->id) if $member->id;
        }
        $group_rate ||= $own_rate;
        @members = ($id) unless @members;

        my @fmts = $client->formats();
        # Single snapshot per client feeds both vol_*.txt (written only on change) and player_caps.json
        my $vol = _extractClientVolume($client);
        my $curve = _volumeCurveForModel($client->model());
        _writeClientVolumeIfChanged($dir, $id, $vol, $curve);
        my $lr = _lrGetLiveRoute($id, $client);
        $out{$id} = {
            max_rate       => $own_rate,
            group_max_rate => $group_rate,
            channels       => _playerChannels($client),
            group_channels => _groupChannels($client),
            model          => ($client->model() || ''),
            formats        => \@fmts,
            sync_members   => \@members,
            volume         => $vol,
            volume_curve   => $curve,
            (defined($lr) ? (live_route => $lr) : ()),
        };
    }

    # Prune cached live_route entries for disconnected clients so reconnects never replay stale routes
    _lrPruneDisconnected(\%active_ids);

    return unless -d $dir;

    my $tmp = "$caps_path.tmp.$$";
    my $json = eval { to_json(\%out) };
    if ($@ || !defined $json) {
        $log->warn("Failed to encode player_caps.json: $@");
        return;
    }

    if (open my $fh, '>', $tmp) {
        my $ok = (print $fh $json, "\n") && close($fh);
        if ($ok) {
            chmod 0644, $tmp;
            if (!rename($tmp, $caps_path)) {
                unlink $tmp;
                $log->warn("Failed to replace $caps_path: $!");
            }
        } else {
            unlink $tmp;
            $log->warn("Failed to flush $tmp: $!");
        }
    } else {
        $log->warn("Failed to write $tmp: $!");
    }
}

1;
