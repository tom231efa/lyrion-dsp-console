package Plugins::HiFiDSPCaps::ConfigValidator;

use strict;
use warnings;

use Exporter qw(import);
use JSON::PP ();
use List::Util qw(max min);

use Plugins::HiFiDSPCaps::DsdFormat qw(_isDstCompressedDff);
use Plugins::HiFiDSPCaps::EffectRules;
use Plugins::HiFiDSPCaps::StrictJson;

our @EXPORT = qw(_loadProfiles _desiredContainerForClient _playerChannels _groupChannels);

my $CACHED_PROFILES_KEY  = '';
my $CACHED_PROFILES_DATA = undef;

sub _profilesPath {
    return $ENV{HIFI_PROFILES_FILE} || '/opt/hifi-dsp/configs/profiles.json';
}

sub _loadProfiles {
    my $path = _profilesPath();
    return undef unless -r $path;
    my @st = stat($path);
    my $key = join(':', ($st[1] || 0), ($st[7] || 0), ($st[9] || 0));
    if (defined $CACHED_PROFILES_DATA && $key eq $CACHED_PROFILES_KEY) {
        return $CACHED_PROFILES_DATA;
    }
    if (open my $fh, '<', $path) {
        binmode $fh;
        local $/;
        my $raw = <$fh>;
        close $fh;
        # Reject duplicate JSON keys before decoding
        return undef if _jsonHasDuplicateKeys($raw);
        # Decode UTF-8 profiles.json bytes with JSON::PP->utf8(1) (exact libc strtod matching
        # Python/JS/C++ IEEE-754, and proper Unicode character decoding for UTF-8 whitespace/names).
        my $data = eval { JSON::PP->new->utf8(1)->decode($raw) };
        if (!$@ && ref($data) eq 'HASH') {
            $CACHED_PROFILES_KEY  = $key;
            $CACHED_PROFILES_DATA = $data;
            return $data;
        }
    }
    return undef;
}

# Whether a track sounds the same without the pipeline. $rate: that of a PCM track, 0 when it is not known, undef for DSD.
# $unset: the effects that the catalogue gives no file, arguments or command.
sub _isUntouched {
    my ($preset, $fx, $rate, $unset) = @_;
    my $level = _readValues(_rules()->{preset}, $preset) or return 0;
    my $db = $level->{headroom_db};
    return 0 unless abs($db) <= 1e-6 || ($level->{headroom_auto} eq 'true' && abs($db + 4.5) <= 1e-9);
    for my $fid (keys %$fx) {
        my $p = _readSettings($fid, $fx->{$fid}) or return 0;
        return 0 if _isOn($fx, $fid) && !$unset->{$fid} && !_isIdle($fid, $p, $rate);
    }
    return 1;
}

my $CATALOG_KEY = '';
my $CATALOG;

# Called on every route evaluation: parse effects.json again only when the file changed.
sub _loadCatalog {
    my $efile = $ENV{HIFI_EFFECTS_FILE};
    if (!defined $efile || $efile eq '') {
        ($efile = _profilesPath()) =~ s{[^/\\]+$}{effects.json};
    }
    my @st  = stat($efile);
    my $key = @st ? join(':', $efile, $st[1], $st[7], $st[9]) : '';
    return $CATALOG if $key ne '' && $key eq $CATALOG_KEY;
    $CATALOG = _parseCatalog($efile);
    $CATALOG_KEY = $key;
    return $CATALOG;
}

# The engines that run something the catalogue names, and where it does.
my %NAMED = (builtin_peq => 'file', builtin_fir => 'wav', camilladsp => 'config_yml', sox => 'args', cmd => 'command');

# engines: of every effect by its id; unset: those that would run something, but it is not named; broken: the pipeline refuses
# the file. What is not in the file is as the pipeline has it, without a room correction and arguments for SoX.
sub _parseCatalog {
    my ($efile) = @_;
    my $effects = _rules()->{effects};
    my %engines = map { $_ => $effects->{$_}{engine} } keys %$effects;
    my %unset = (room_fir => 1, sox_chain => 1);
    my $known = { engines => \%engines, unset => \%unset };
    return $known unless -f $efile && open my $fh, '<:raw', $efile;
    my $raw = do { local $/; <$fh> };
    close $fh;
    my $broken = { %$known, broken => 1 };
    return $broken if _jsonHasDuplicateKeys($raw, { id => 1, engine => 1 });
    my $dec = eval { JSON::PP->new->utf8(1)->decode($raw) };
    return $broken unless ref($dec) eq 'HASH' && ref($dec->{effects}) eq 'ARRAY';
    my %seen;
    for my $it (@{ $dec->{effects} }) {
        return $broken unless ref($it) eq 'HASH';
        my ($id, $eng) = @{$it}{qw(id engine)};
        return $broken if !_isJsonString($id) || $id eq '' || $seen{$id}++ || !_isJsonString($eng);
        return $broken if $effects->{$id} ? $engines{$id} ne $eng : $eng !~ /\A(?:sox|cmd|camilladsp)\z/;
        $engines{$id} = $eng;
        my $key = $NAMED{$eng} or next;
        my $named = ref($it->{config}) eq 'HASH' ? $it->{config}{$key} : undef;
        $unset{$id} = ref($named) eq 'ARRAY' ? !@$named : !defined($named) || $named !~ /\S/;
    }
    return $known;
}

# How many channels a player takes. One that takes more than two says so with a word like "mch8" among its formats.
sub _playerChannels {
    my ($client) = @_;
    my ($most) = map { defined && /\Amch=?(\d{1,2})\z/i ? $1 : () } $client->formats();
    return max(2, $most // 2) + 0;
}

sub _groupChannels {
    my ($client) = @_;
    return min(map { _playerChannels($_) } $client, grep { $_ } $client->syncGroupActiveMembers());
}

# Whether all channels of a track go out, which only FLAC carries: the same answer as channels_out() of discrete.py gives.
# $rate: as for _isUntouched; $ch: of the track.
sub _keepsChannels {
    my ($client, $preset, $fx, $rate, $catalog, $ch) = @_;
    return 0 if $ch <= 2 || $ch > (defined $rate ? 8 : 6) || _groupChannels($client) < 6;
    my $own = _readValues(_rules()->{preset}, $preset) or return 0;
    return 0 if $own->{channels} eq 'stereo';
    for my $fid (grep { _isOn($fx, $_) && !$catalog->{unset}{$_} } keys %$fx) {
        my $for_two = (_rules()->{effects}{$fid} || {})->{stereo} || $catalog->{engines}{$fid} =~ /\A(?:sox|cmd|camilladsp)\z/;
        my $p = $for_two ? _readSettings($fid, $fx->{$fid}) : undef;
        return 0 if $for_two && !($p && _isIdle($fid, $p, $rate));
    }
    return 1;
}

sub _desiredContainerForClient {
    my ($client, $in_type, $track, $group_cap) = @_;
    my $data = _loadProfiles();
    return (wantarray ? (undef, 0, '') : undef) unless ref($data) eq 'HASH';
    my $presets = $data->{presets};
    return (wantarray ? (undef, 0, '') : undef) unless ref($presets) eq 'HASH';

    my $cid = lc($client->id // '');
    $cid =~ s/^\s+|\s+$//g;
    my $bindings = $data->{device_bindings} || {};
    my $pid;
    if ($cid ne '' && ref($bindings) eq 'HASH') {
        my %matched_pids;
        for my $mac (keys %$bindings) {
            my $norm = lc($mac);
            $norm =~ s/^\s+|\s+$//g;
            my $target = $bindings->{$mac};
            if ($norm eq $cid && defined($target) && !ref($target) && exists $presets->{$target}) {
                $matched_pids{$target} = 1;
            }
        }
        my @uniq = keys %matched_pids;
        # Deterministically refuse conflicting duplicate bindings for the same MAC (never hash-order dependent)
        if (scalar(@uniq) > 1) {
            return wantarray ? ('flc', 0, '') : 'flc';
        }
        $pid = $uniq[0] if scalar(@uniq) == 1;
    }
    $pid //= $data->{default_preset};
    return (wantarray ? (undef, 0, '') : undef) unless defined $pid && ref($presets->{$pid}) eq 'HASH';

    my $preset = $presets->{$pid};
    if (exists $preset->{effects} && ref($preset->{effects}) ne 'HASH') {
        return wantarray ? ('flc', 0, $pid) : 'flc';
    }
    my $fx = $preset->{effects} || {};
    my $catalog = _loadCatalog();
    my $engines = $catalog->{engines};
    my @stages = grep { $engines->{$_} =~ /\A(?:sox|cmd)\z/ } keys %$engines;    # programs ahead of the engine
    if ($catalog->{broken} || _hasRuntimeFatalConflict($fx, \@stages) || grep { !$engines->{$_} && _isOn($fx, $_) } keys %$fx) {
        return wantarray ? ('flc', 0, $pid, 1) : 'flc';
    }
    my $up = {};
    if (exists $fx->{wta_upsampler}) {
        return (wantarray ? ('flc', 0, $pid) : 'flc') unless ref($fx->{wta_upsampler}) eq 'HASH';
        $up = $fx->{wta_upsampler};
        if (exists $up->{enabled}) {
            return (wantarray ? ('flc', 0, $pid) : 'flc') unless _isJsonBool($up->{enabled});
        }
    }
    my $is_dsd_in = ($in_type && ($in_type eq 'dsf' || $in_type eq 'dff')) ? 1 : 0;
    my $sr = ($track && $track->can('samplerate')) ? int($track->samplerate() || 0) : 0;
    my $ch = ($track && $track->can('channels')) ? int($track->channels() || 2) : 2;
    if (!$up->{enabled}) {
        # More than two channels have at least to be put in their places.
        my $untouched = $ch <= 2 && _isUntouched($preset, $fx, $is_dsd_in ? undef : $sr, $catalog->{unset});
        if ($is_dsd_in && $untouched) {
            my $rate_ok = (!$group_cap || !$sr || $sr <= $group_cap * 32);
            if ($rate_ok && ($in_type ne 'dff' || !_isDstCompressedDff($track))) {
                return wantarray ? ($in_type, 1, $pid, 0) : $in_type;
            }
        }
        return wantarray ? ('flc', 0, $pid, $untouched ? 0 : 1) : 'flc';
    }
    my $p = _readSettings('wta_upsampler', $up) or return wantarray ? ('flc', 0, $pid, 1) : 'flc';
    my $mode = $p->{mode};
    my $out_c;
    if (_keepsChannels($client, $preset, $fx, $is_dsd_in ? undef : $sr, $catalog, $ch)) {
        $out_c = 'flc';
    } elsif ($mode eq 'pcm768') {
        $out_c = 'wav';
    } elsif ($mode eq 'dsd256' || $mode eq 'dsd512') {
        my $is_48k = ($sr > 0) ? (($sr >= 2000000) ? (($sr % 48000) == 0) : ($sr != 11025 && $sr != 22050 && ($sr % 44100) != 0)) : 1;
        my $req_dsd_rate = ($mode eq 'dsd512') ? ($is_48k ? 24576000 : 22579200) : ($is_48k ? 12288000 : 11289600);
        my $dsd_cap_ok = (!$group_cap || $req_dsd_rate <= $group_cap * 32);
        $out_c = $dsd_cap_ok ? 'dsf' : 'flc';
    } else {
        $out_c = 'flc';
    }
    return wantarray ? ($out_c, 0, $pid, 1) : $out_c;
}

1;
