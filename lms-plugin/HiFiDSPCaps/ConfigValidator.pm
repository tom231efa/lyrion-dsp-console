package Plugins::HiFiDSPCaps::ConfigValidator;

use strict;
use warnings;

use Exporter qw(import);
use JSON::PP ();

use Plugins::HiFiDSPCaps::DsdFormat qw(_isDstCompressedDff);
use Plugins::HiFiDSPCaps::FieldEffects qw(_isFieldEffect _validFieldParams _isNoopField _hasFieldConflict);
use Plugins::HiFiDSPCaps::StrictJson;

our @EXPORT = qw(
    _profilesPath _loadProfiles
    _validateBuiltinEffectParams _isNoopEffectForDsd _isPresetBitPerfectForDsd _desiredContainerForClient
);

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

my %VALID_UP_MODES = map { $_ => 1 } qw(pcm192 pcm384 pcm768 dsd256 dsd512);
my %VALID_WINDOWS  = map { $_ => 1 } qw(wta p20 q20 kaiser fluency apodizing gauss gauss150 gauss180 nos);
my $STYLE_FILE = qr/\Astyle:[a-z0-9][a-z0-9-]{0,31}\z/;  # as in hifi_pipeline/filter_styles.py; without its file the automatic filter plays
my %VALID_SHAPERS  = map { $_ => 1 } qw(auto ns192 ns768 tpdf none);
my %VALID_DSD_MODULATORS = map { $_ => 1 } qw(clans-7 clans-5);
my %VALID_VOICINGS = map { $_ => 1 } qw(
    wta-ref wta-hf wta-warm wta-warm-hf
    hugo2-hf hugo2-warm-hf wta-warm-iir hugo2-warm-iir
    lab-orange lab-red mojo1-classic
);
my %VALID_DSD_MODES = map { $_ => 1 } qw(dsd-30k dsd-50k);
my %VALID_CROSSFEED = map { $_ => 1 } qw(
    off low mid high
    meier-gentle meier meier-strong
    bs2b-default bs2b-cmoy bs2b-jmeier
    bs2b-default-flat bs2b-cmoy-flat bs2b-jmeier-flat
);
my %VALID_DEEMPH    = map { $_ => 1 } qw(auto_min auto_lin minimum linear);
my %VALID_PEQ_MODES = map { $_ => 1 } qw(linear minimum);
my %VALID_TURNTABLE_MODELS = map { $_ => 1 } qw(lp12_mc sl1200_mm garrard_spu emt_927);
my %VALID_SHELLAC_MODELS = map { $_ => 1 } qw(acoustic_1910 orthophonic_1926 radiogram_1938);
my %VALID_SHELLAC_NEEDLES = map { $_ => 1 } qw(soft medium loud);
my %VALID_BRIR_ROOMS       = map { $_ => 1 } qw(studio_nearfield reference_room jazz_salon concert_hall custom);
my %VALID_BRIR_HEADS       = map { $_ => 1 } qw(ku100 fabian);
my %VALID_LOUDNESS_MODES   = map { $_ => 1 } qw(off track album);
my %VALID_QUARTET_HF       = map { $_ => 1 } qw(off 18k 40k);
my %VALID_QUARTET_LF       = map { $_ => 1 } qw(off 15 10 3);

sub _isSafeBrirBasename {
    my ($s) = @_;
    return 0 if !defined($s) || ref($s) || $s eq '' || $s =~ m{[/\\]} || $s =~ /\.\./;
    return ($s =~ /\A[A-Za-z0-9][A-Za-z0-9._-]{0,123}\.[Ww][Aa][Vv]\z/) ? 1 : 0;
}

sub _validateBuiltinEffectParams {
    my ($k, $st) = @_;
    return 0 unless ref($st) eq 'HASH';
    return _validFieldParams($k, $st) if _isFieldEffect($k);
    if ($k eq 'wta_upsampler') {
        return 0 unless _hasOnlyKeys($st, qw(enabled mode taps window shaper beta dsd_modulator));
        my ($okm, $m) = _strictStr($st, 'mode', 'pcm192');
        my ($okt, $t) = _strictIntRange($st, 'taps', 4194304, 26368, 33554432);
        my ($okw, $w) = _strictStr($st, 'window', 'wta');
        my ($oks, $s) = _strictStr($st, 'shaper', 'auto');
        my ($okb, $b) = _strictNum($st, 'beta', 22.0);
        my ($okdm, $dm) = _strictStr($st, 'dsd_modulator', 'clans-7');
        return ($okm && $VALID_UP_MODES{$m} && $okt && $okw && ($VALID_WINDOWS{$w} || $w =~ $STYLE_FILE)
                && $oks && $VALID_SHAPERS{$s} && $okb && $b >= 0.0 && $b <= 40.0
                && $okdm && $VALID_DSD_MODULATORS{$dm}) ? 1 : 0;
    }
    if ($k eq 'dsd_plus') {
        return 0 unless _hasOnlyKeys($st, qw(enabled mode));
        my ($okm, $m) = _strictStr($st, 'mode', 'dsd-30k');
        return ($okm && $VALID_DSD_MODES{$m}) ? 1 : 0;
    }
    if ($k eq 'peq') {
        return 0 unless _hasOnlyKeys($st, qw(enabled mode));
        my ($okm, $m) = _strictStr($st, 'mode', 'linear');
        return ($okm && $VALID_PEQ_MODES{$m}) ? 1 : 0;
    }
    if ($k eq 'room_fir' || $k eq 'camilladsp' || $k eq 'sox_chain' || $k eq 'phase_invert' || $k eq 'declip_restore') {
        return _hasOnlyKeys($st, qw(enabled));
    }
    if ($k eq 'deemphasis') {
        return 0 unless _hasOnlyKeys($st, qw(enabled mode));
        my ($okm, $dm) = _strictStr($st, 'mode', 'auto_min');
        return ($okm && $VALID_DEEMPH{$dm}) ? 1 : 0;
    }
    if ($k eq 'chord_voicing') {
        return 0 unless _hasOnlyKeys($st, qw(enabled voicing));
        my ($okv, $v) = _strictStr($st, 'voicing', 'wta-warm-iir');
        return ($okv && $VALID_VOICINGS{$v}) ? 1 : 0;
    }
    if ($k eq 'crossfeed') {
        return 0 unless _hasOnlyKeys($st, qw(enabled level));
        my ($okl, $lv) = _strictStr($st, 'level', 'low');
        return ($okl && $VALID_CROSSFEED{$lv}) ? 1 : 0;
    }
    if ($k eq 'mojo2_uhd_dsp') {
        return 0 unless _hasOnlyKeys($st, qw(enabled g20 g125 g3k g20k fit));
        my ($okf, $fit) = _strictIntIn($st, 'fit', 2, [0, 1, 2]);
        return 0 unless $okf;
        for my $bk (qw(g20 g125 g3k g20k)) {
            my ($ok, $val) = _strictIntRange($st, $bk, 0, -9, 9);
            return 0 unless $ok;
        }
        return 1;
    }
    if ($k eq 'quartet_eq') {
        return 0 unless _hasOnlyKeys($st, qw(enabled gains strict hf lf));
        my ($okhf, $hf) = _strictStr($st, 'hf', 'off');
        my ($oklf, $lf) = _strictStr($st, 'lf', 'off');
        return 0 unless $okhf && $VALID_QUARTET_HF{$hf} && $oklf && $VALID_QUARTET_LF{$lf};
        if (exists $st->{strict}) {
            return 0 unless _isJsonBool($st->{strict});
        }
        if (exists $st->{gains}) {
            my $gs = $st->{gains};
            return 0 unless ref($gs) eq 'ARRAY' && scalar(@$gs) == 10;
            for my $g (@$gs) {
                return 0 unless _isJsonNumber($g);
                return 0 if $g < -18.0 || $g > 18.0;
            }
        }
        return 1;
    }
    if ($k eq 'linkwitz_transform') {
        return 0 unless _hasOnlyKeys($st, qw(enabled f0 q0 fp qp));
        my ($ok1, $f0) = _strictNum($st, 'f0', 80.0);
        my ($ok2, $q0) = _strictNum($st, 'q0', 0.707);
        my ($ok3, $fp) = _strictNum($st, 'fp', 40.0);
        my ($ok4, $qp) = _strictNum($st, 'qp', 0.707);
        return 0 unless $ok1 && $ok2 && $ok3 && $ok4;
        return 0 if $f0 < 10.0 || $f0 > 500.0 || $fp < 10.0 || $fp > 500.0;
        return 0 if $q0 < 0.2  || $q0 > 5.0   || $qp < 0.2  || $qp > 5.0;
        return 1;
    }
    if ($k eq 'analog_tape') {
        return 0 unless _hasOnlyKeys($st, qw(enabled drive sat width mix asym speed));
        my ($okd, $drv) = _strictNum($st, 'drive', 0.5);
        my ($oks, $sat) = _strictNum($st, 'sat', 0.8);
        my ($okw, $wid) = _strictNum($st, 'width', 0.17);
        my ($okm, $mix) = _strictNum($st, 'mix', 0.25);
        my ($oka, $asy) = _strictNum($st, 'asym', 0.03);
        my ($okp, $spd) = _strictIntIn($st, 'speed', 15, [0, 15, 30]);
        return 0 unless $okd && $oks && $okw && $okm && $oka && $okp;
        return 0 if $drv < 0.0 || $drv > 1.0 || $sat < 0.0 || $sat > 1.0;
        return 0 if $wid < 0.0 || $wid > 0.96 || $mix < 0.0 || $mix > 1.0 || $asy < -0.15 || $asy > 0.15;
        return 1;
    }
    if ($k eq 'rme_loudness') {
        return 0 unless _hasOnlyKeys($st, qw(enabled style source bass_db treble_db ref_db manual_vol_db));
        my ($oky, $style)  = _strictStr($st, 'style', 'rme');
        my ($oks, $src)    = _strictStr($st, 'source', 'auto');
        my ($okb, $bass)   = _strictNum($st, 'bass_db', 7.0);
        my ($okt, $treble) = _strictNum($st, 'treble_db', 7.0);
        my ($okr, $ref)    = _strictNum($st, 'ref_db', -30.0);
        my ($okm, $mvol)   = _strictNum($st, 'manual_vol_db', -25.0);
        return 0 unless $oky && $oks && $okb && $okt && $okr && $okm;
        return 0 unless $style eq 'rme' || $style eq 'iso226';
        return 0 unless $src eq 'auto' || $src eq 'manual';
        return 0 if $bass < 0.0 || $bass > 10.0 || $treble < 0.0 || $treble > 10.0;
        return 0 if $ref < -90.0 || $ref > -20.0 || $mvol < -120.0 || $mvol > 0.0;
        return 1;
    }
    if ($k eq 'tube_300b') {
        return 0 unless _hasOnlyKeys($st, qw(enabled drive mix));
        my ($okd, $drive) = _strictNum($st, 'drive', 0.35);
        my ($okm, $mix)   = _strictNum($st, 'mix', 0.50);
        return ($okd && $okm && $drive >= 0.0 && $drive <= 1.0 && $mix >= 0.0 && $mix <= 1.0) ? 1 : 0;
    }
    if ($k eq 'pass_h2') {
        return 0 unless _hasOnlyKeys($st, qw(enabled level_pct polarity));
        my ($okl, $lvl) = _strictNum($st, 'level_pct', 0.5);
        my ($okp, $pol) = _strictStr($st, 'polarity', 'neg');
        return ($okl && $okp && ($pol eq 'pos' || $pol eq 'neg') && $lvl >= 0.0 && $lvl <= 5.0) ? 1 : 0;
    }
    if ($k eq 'pultec_eqp1a') {
        return 0 unless _hasOnlyKeys($st, qw(enabled lf_freq lf_boost lf_atten hf_freq hf_boost hf_bw hf_atten_freq hf_atten));
        my ($oklf, $lff) = _strictIntIn($st, 'lf_freq', 60, [20, 30, 60, 100]);
        my ($okhf, $hff) = _strictIntIn($st, 'hf_freq', 10000, [3000, 4000, 5000, 8000, 10000, 12000, 16000]);
        my ($okaf, $haf) = _strictIntIn($st, 'hf_atten_freq', 10000, [5000, 10000, 20000]);
        my ($okbw, $bw)  = _strictNum($st, 'hf_bw', 5.0);
        return 0 unless $oklf && $okhf && $okaf && $okbw && $bw >= 0.0 && $bw <= 10.0;
        for my $pk (qw(lf_boost lf_atten hf_boost hf_atten)) {
            my ($ok, $v) = _strictNum($st, $pk, 0.0);
            return 0 if !$ok || $v < 0.0 || $v > 10.0;
        }
        return 1;
    }
    if ($k eq 'neve_1073') {
        return 0 unless _hasOnlyKeys($st, qw(enabled drive mix));
        my ($okd, $drive) = _strictNum($st, 'drive', 0.45);
        my ($okm, $mix)   = _strictNum($st, 'mix', 0.65);
        return ($okd && $okm && $drive >= 0.0 && $drive <= 1.0 && $mix >= 0.0 && $mix <= 1.0) ? 1 : 0;
    }
    if ($k eq 'otl_hd820') {
        return 0 unless _hasOnlyKeys($st, qw(enabled r_out load load_ohms peak_ohms peak_hz));
        my ($okl, $load) = _strictStr($st, 'load', 'hd820');
        return 0 unless $okl && $load =~ /\A(?:hd820|hd800s|hd650|hd600|hd660s|t1|dt880_250|dt990_250|dt990_600|adx5000|custom)\z/;
        for my $r (['r_out', 43.0, 0.0, 120.0], ['load_ohms', 300.0, 16.0, 1000.0], ['peak_ohms', 480.0, 16.0, 2000.0], ['peak_hz', 100.0, 20.0, 300.0]) {
            my ($ok, $v) = _strictNum($st, $r->[0], $r->[1]);
            return 0 unless $ok && $v >= $r->[2] && $v <= $r->[3];
        }
        return 1;
    }
    if ($k eq 'r2r_dac') {
        return 0 unless _hasOnlyKeys($st, qw(enabled model mode mix tolerance output_stage));
        my ($okm, $model) = _strictStr($st, 'model', 'tda1541a');
        my ($okd, $mode)  = _strictStr($st, 'mode', 'nos');
        return 0 unless $okm && $okd
            && $model =~ /\A(?:tda1541a|pcm63k|holo_may|msb_select)\z/
            && $mode  =~ /\A(?:nos|os)\z/;
        for my $key (qw(mix tolerance output_stage)) {
            my ($valid, $x) = _strictNum($st, $key, $key eq 'mix' ? 1.0 : 0.5);
            return 0 unless $valid && $x >= 0.0 && $x <= 1.0;
        }
        return 1;
    }
    if ($k eq 'turntable_vinyl') {
        return 0 unless _hasOnlyKeys($st, qw(enabled model mix groove crosstalk subsonic defects wow));
        my ($okm, $mdl) = _strictStr($st, 'model', 'lp12_mc');
        my ($okx, $mix) = _strictNum($st, 'mix', 0.70);
        my ($okg, $grv) = _strictNum($st, 'groove', 0.35);
        my ($okc, $ct)  = _strictNum($st, 'crosstalk', 0.75);
        my ($oks, $sub) = _strictIntIn($st, 'subsonic', 0, [0, 1]);
        my ($okd, $def) = _strictNum($st, 'defects', 0.0);
        my ($okw, $wow) = _strictNum($st, 'wow', 0.0);
        return ($okm && $VALID_TURNTABLE_MODELS{$mdl} && $okx && $okg && $okc && $oks && $okd && $okw
                && $mix >= 0.0 && $mix <= 1.0 && $grv >= 0.0 && $grv <= 1.0
                && $ct  >= 0.0 && $ct  <= 1.0 && $def >= 0.0 && $def <= 1.0
                && $wow >= 0.0 && $wow <= 1.0) ? 1 : 0;
    }
    if ($k eq 'shellac_78') {
        return 0 unless _hasOnlyKeys($st, qw(enabled model needle level_db noise crackle wow));
        my ($okm, $mdl) = _strictStr($st, 'model', 'orthophonic_1926');
        my ($okn, $ndl) = _strictStr($st, 'needle', 'medium');
        my ($okl, $lvl) = _strictNum($st, 'level_db', 0.0);
        return 0 unless $okm && $VALID_SHELLAC_MODELS{$mdl} && $okn && $VALID_SHELLAC_NEEDLES{$ndl};
        return 0 unless $okl && $lvl >= -6.0 && $lvl <= 6.0;
        for my $key (qw(noise crackle wow)) {
            my ($valid, $x) = _strictNum($st, $key, 1.0);
            return 0 unless $valid && $x >= 0.0 && $x <= 2.0;
        }
        return 1;
    }
    if ($k eq 'brir') {
        return 0 unless _hasOnlyKeys($st, qw(enabled room head wav_file mix ambience angle_deg));
        my ($okr, $room) = _strictStr($st, 'room', 'reference_room');
        my ($okh, $head) = _strictStr($st, 'head', 'ku100');
        my ($okw, $wav)  = _strictStr($st, 'wav_file', '');
        my ($okx, $mix)  = _strictNum($st, 'mix', 1.0);
        my ($oka, $amb)  = _strictNum($st, 'ambience', 1.0);
        my ($okg, $ang)  = _strictNum($st, 'angle_deg', 30.0);
        return 0 unless $okr && $VALID_BRIR_ROOMS{$room} && $okh && $VALID_BRIR_HEADS{$head} && $okw && $okx && $oka && $okg;
        return 0 if $wav ne '' && !_isSafeBrirBasename($wav);
        return 0 if $mix < 0.0 || $mix > 1.0 || $amb < 0.0 || $amb > 1.0 || $ang < 15.0 || $ang > 45.0;
        if (exists $st->{enabled}) {
            return 0 unless _isJsonBool($st->{enabled});
            return 0 if $st->{enabled} && $mix > 0.0 && $room eq 'custom' && $wav eq '';
        }
        return 1;
    }
    if ($k eq 'loudness_match') {
        return 0 unless _hasOnlyKeys($st, qw(enabled dsp_auto_gain track_mode target_lufs prevent_clipping));
        if (exists $st->{dsp_auto_gain}) {
            return 0 unless _isJsonBool($st->{dsp_auto_gain});
        }
        if (exists $st->{prevent_clipping}) {
            return 0 unless _isJsonBool($st->{prevent_clipping});
        }
        my ($okm, $tm) = _strictStr($st, 'track_mode', 'off');
        my ($oku, $u)  = _strictNum($st, 'target_lufs', -18.0);
        return ($okm && $VALID_LOUDNESS_MODES{$tm} && $oku && $u >= -23.0 && $u <= -14.0) ? 1 : 0;
    }
    # Custom/external effect not in the built-in catalog
    return 1;
}

sub _isNoopEffectForDsd {
    my ($k, $st, $pcm_sr) = @_;
    return 0 unless ref($st) eq 'HASH';
    # Validate known built-in parameter types/ranges/keys EVEN when enabled=false so malformed
    # disabled configs match dsp_panel.py & hifi-pipeline.py strict validation.
    return 0 unless _validateBuiltinEffectParams($k, $st);
    if (exists $st->{enabled}) {
        return 0 unless _isJsonBool($st->{enabled});
        return 1 unless $st->{enabled};
    } else {
        return 1;
    }

    return _isNoopField($k, $st) if _isFieldEffect($k);
    if ($k eq 'deemphasis') {
        my ($okm, $dm) = _strictStr($st, 'mode', 'auto_min');
        return ($okm && ($dm eq 'auto_min' || $dm eq 'auto_lin')) ? 1 : 0;
    }
    if ($k eq 'declip_restore') {
        # De-clipper never runs on DSD inputs; PCM routing checks it separately below
        return 1;
    }
    if ($k eq 'chord_voicing') {
        my ($okv, $v) = _strictStr($st, 'voicing', 'wta-warm-iir');
        return ($okv && $v eq 'wta-ref') ? 1 : 0;
    }
    if ($k eq 'crossfeed') {
        my ($okl, $lv) = _strictStr($st, 'level', 'low');
        return ($okl && $lv eq 'off') ? 1 : 0;
    }
    if ($k eq 'mojo2_uhd_dsp') {
        for my $bk (qw(g20 g125 g3k g20k)) {
            my ($ok, $val) = _strictIntRange($st, $bk, 0, -9, 9);
            return 0 if !$ok || $val != 0;
        }
        return 1;
    }
    if ($k eq 'quartet_eq') {
        my ($okhf, $hf) = _strictStr($st, 'hf', 'off');
        my ($oklf, $lf) = _strictStr($st, 'lf', 'off');
        return 0 unless $okhf && $oklf && $lf eq 'off';
        if ($hf ne 'off') {
            my $hf_on = !$pcm_sr || ($hf eq '40k' && $pcm_sr > 80000) || ($hf eq '18k' && $pcm_sr > 36000);
            return 0 if $hf_on;
        }
        return 1 unless exists $st->{gains};
        for my $g (@{ $st->{gains} }) {
            my $v = $g + 0.0;
            my $ax = abs($v) * 2; my $fl = int($ax); my $q = (($ax - $fl) >= 0.5 ? $fl + 1 : $fl) * 0.5;
            return 0 if abs($q) > 1e-9;
        }
        return 1;
    }
    if ($k eq 'linkwitz_transform') {
        my ($ok1, $f0) = _strictNum($st, 'f0', 80.0);
        my ($ok2, $q0) = _strictNum($st, 'q0', 0.707);
        my ($ok3, $fp) = _strictNum($st, 'fp', 40.0);
        my ($ok4, $qp) = _strictNum($st, 'qp', 0.707);
        return (abs($f0 - $fp) <= 1e-6 && abs($q0 - $qp) <= 1e-6) ? 1 : 0;
    }
    if ($k eq 'analog_tape') {
        my ($okm, $mix) = _strictNum($st, 'mix', 0.25);
        return ($okm && $mix <= 1e-9) ? 1 : 0;
    }
    if ($k eq 'rme_loudness') {
        my ($oky, $style)  = _strictStr($st, 'style', 'rme');
        my ($oks, $src)    = _strictStr($st, 'source', 'auto');
        my ($okb, $bass)   = _strictNum($st, 'bass_db', 7.0);
        my ($okt, $treble) = _strictNum($st, 'treble_db', 7.0);
        my ($okr, $ref)    = _strictNum($st, 'ref_db', -30.0);
        my ($okm, $mvol)   = _strictNum($st, 'manual_vol_db', -25.0);
        return 1 if $style eq 'rme' && $bass <= 1e-9 && $treble <= 1e-9;
        return 1 if $src eq 'manual' && $mvol >= $ref + 20.0 - 1e-9;
        return 0;
    }
    if ($k eq 'tube_300b') {
        my ($okm, $mix) = _strictNum($st, 'mix', 0.50);
        return ($okm && $mix <= 1e-9) ? 1 : 0;
    }
    if ($k eq 'pass_h2') {
        my ($okl, $lvl) = _strictNum($st, 'level_pct', 0.5);
        return ($okl && $lvl <= 1e-9) ? 1 : 0;
    }
    if ($k eq 'pultec_eqp1a') {
        for my $pk (qw(lf_boost lf_atten hf_boost hf_atten)) {
            my ($ok, $v) = _strictNum($st, $pk, 0.0);
            return 0 if !$ok || $v > 5e-6;
        }
        return 1;
    }
    if ($k eq 'neve_1073') {
        my ($okm, $mix) = _strictNum($st, 'mix', 0.65);
        return ($okm && $mix <= 1e-9) ? 1 : 0;
    }
    if ($k eq 'otl_hd820') {
        my ($okr, $ro) = _strictNum($st, 'r_out', 43.0);
        return ($okr && $ro <= 1e-9) ? 1 : 0;
    }
    if ($k eq 'r2r_dac') {
        my ($okx, $mix) = _strictNum($st, 'mix', 1.0);
        return ($okx && $mix == 0.0) ? 1 : 0;
    }
    if ($k eq 'turntable_vinyl') {
        my ($okx, $mix) = _strictNum($st, 'mix', 0.70);
        my ($okc, $ct)  = _strictNum($st, 'crosstalk', 0.75);
        my ($oks, $sub) = _strictIntIn($st, 'subsonic', 0, [0, 1]);
        my ($okd, $def) = _strictNum($st, 'defects', 0.0);
        my ($okw, $wow) = _strictNum($st, 'wow', 0.0);
        return ($okx && $okc && $oks && $okd && $okw
                && $mix <= 1e-9 && $ct <= 1e-9 && $sub == 0
                && $def <= 1e-9 && $wow <= 1e-9) ? 1 : 0;
    }
    if ($k eq 'brir') {
        my ($okx, $mix) = _strictNum($st, 'mix', 1.0);
        return ($okx && $mix == 0.0) ? 1 : 0;
    }
    if ($k eq 'loudness_match') {
        my $dsp_on = exists($st->{dsp_auto_gain}) ? ($st->{dsp_auto_gain} ? 1 : 0) : 1;
        my ($okm, $tm) = _strictStr($st, 'track_mode', 'off');
        return ($okm && !$dsp_on && $tm eq 'off') ? 1 : 0;
    }
    return 0;
}

sub _isPresetBitPerfectForDsd {
    my ($preset, $pcm_sr) = @_;
    return 0 unless ref($preset) eq 'HASH';
    my ($okh, $hr) = _strictNum($preset, 'headroom_db', 0.0);
    return 0 unless $okh && $hr >= -24.0 && $hr <= 0.0;
    my $hr_auto = 0;
    if (exists $preset->{headroom_auto}) {
        return 0 unless _isJsonBool($preset->{headroom_auto});
        $hr_auto = $preset->{headroom_auto} ? 1 : 0;
    }
    return 0 unless (abs($hr) <= 1e-6) || ($hr_auto && abs($hr + 4.5) <= 1e-9);
    return 1 unless exists $preset->{effects};
    my $fx = $preset->{effects};
    return 0 unless ref($fx) eq 'HASH';
    for my $k (keys %$fx) {
        next if _isNoopEffectForDsd($k, $fx->{$k}, $pcm_sr);
        return 0;
    }
    return 1;
}

my %CANONICAL_BUILTIN_ENGINES = (
    wta_upsampler => 'builtin_upsampler', chord_voicing => 'builtin_voicing',
    dsd_plus => 'builtin_dsd_plus', declip_restore => 'builtin_declip',
    tube_300b => 'builtin_tube_300b', pass_h2 => 'builtin_pass_h2',
    pultec_eqp1a => 'builtin_pultec', neve_1073 => 'builtin_neve_1073',
    otl_hd820 => 'builtin_otl_hd820', r2r_dac => 'builtin_r2r_dac',
    turntable_vinyl => 'builtin_turntable_vinyl', analog_tape => 'builtin_tape', shellac_78 => 'builtin_shellac_78',
    rme_loudness => 'builtin_rme_loudness', linkwitz_transform => 'builtin_linkwitz',
    quartet_eq => 'builtin_quartet_eq', mojo2_uhd_dsp => 'builtin_mojo2_eq',
    peq => 'builtin_peq', room_fir => 'builtin_fir', brir => 'builtin_brir',
    headphone_target => 'builtin_headphone_target', speaker_xtc => 'builtin_xtc',
    stereo_field => 'builtin_stereo_field', speaker_phase => 'builtin_speaker_phase',
    crossfeed => 'builtin_crossfeed', loudness_match => 'builtin_loudness_match',
    deemphasis => 'builtin_deemph', phase_invert => 'builtin_phase',
    sox_chain => 'sox',
);

my $CACHED_CATALOG_KEY    = '';
my @CACHED_CATALOG_POLICY = ();

# Called on every route evaluation: parse effects.json again only when the file changed.
sub _loadCatalogPolicy {
    my $pfile = _profilesPath();
    my $efile = $ENV{HIFI_EFFECTS_FILE};
    if (!defined $efile || $efile eq '') {
        ($efile = $pfile) =~ s{[^/\\]+$}{effects.json};
    }
    my @st  = defined($efile) ? stat($efile) : ();
    my $key = @st ? join(':', $efile, $st[1], $st[7], $st[9]) : '';
    return @CACHED_CATALOG_POLICY if $key ne '' && $key eq $CACHED_CATALOG_KEY;
    my @policy = _parseCatalogPolicy($efile);
    ($CACHED_CATALOG_KEY, @CACHED_CATALOG_POLICY) = ($key, @policy);
    return @policy;
}

sub _parseCatalogPolicy {
    my ($efile) = @_;
    my %ext_ids = (sox_chain => 1);
    my $has_builtin_alias = 0;
    if (defined $efile && -f $efile && open my $fh, '<:raw', $efile) {
        local $/;
        my $raw = <$fh>;
        close $fh;
        return (\%ext_ids, 1) if _jsonHasDuplicateKeys($raw, { id => 1, engine => 1 });
        my $dec = eval { JSON::PP->new->utf8(1)->decode($raw) };
        if (ref($dec) eq 'HASH' && ref($dec->{effects}) eq 'ARRAY') {
            my %seen_ids;
            for my $it (@{ $dec->{effects} }) {
                if (ref($it) ne 'HASH') {
                    $has_builtin_alias = 1;
                    next;
                }
                my ($ok_id, $id)   = _strictStr($it, 'id', '');
                my ($ok_eng, $eng) = _strictStr($it, 'engine', '');
                if (!$ok_id || !exists $it->{id} || $id eq '' || !$ok_eng || !exists $it->{engine} || $eng eq '' || $seen_ids{$id}++) {
                    $has_builtin_alias = 1;
                    next;
                }
                if (exists $CANONICAL_BUILTIN_ENGINES{$id}) {
                    $has_builtin_alias = 1 if $CANONICAL_BUILTIN_ENGINES{$id} ne $eng;
                } elsif ($eng =~ /\Abuiltin_/) {
                    $has_builtin_alias = 1;
                } elsif ($eng eq 'sox' || $eng eq 'cmd') {
                    $ext_ids{$id} = 1;
                } elsif ($eng ne 'camilladsp') { # which is no stage ahead of the engine
                    $has_builtin_alias = 1;
                }
            }
        } else {
            $has_builtin_alias = 1;
        }
    }
    return (\%ext_ids, $has_builtin_alias);
}

sub _hasRuntimeFatalConflict {
    my ($fx) = @_;
    return 0 unless ref($fx) eq 'HASH';
    my ($ext_ids, $has_builtin_alias) = _loadCatalogPolicy();
    return 1 if $has_builtin_alias;
    my $is_on = sub {
        my ($k) = @_;
        my $st = $fx->{$k};
        return (ref($st) eq 'HASH' && _isJsonBool($st->{enabled}) && $st->{enabled}) ? 1 : 0;
    };
    my $is_eff = sub {
        my ($k) = @_;
        return 0 unless $is_on->($k);
        return _isNoopEffectForDsd($k, $fx->{$k}) ? 0 : 1;
    };

    # Rule J: declip_restore + any external S32 pre-stage (sox / cmd)
    if ($is_on->('declip_restore')) {
        for my $eid (keys %$ext_ids) {
            return 1 if $is_on->($eid);
        }
    }

    # Rule H: r2r_dac effective conflicts
    if ($is_eff->('r2r_dac')) {
        return 1 if $is_eff->('turntable_vinyl') || $is_eff->('analog_tape') || $is_on->('shellac_78') || $is_eff->('chord_voicing');
        my ($ok_rm, $rmode) = _strictStr($fx->{r2r_dac}, 'mode', 'nos');
        $rmode = 'nos' unless $ok_rm;
        if ($rmode eq 'os' && $is_on->('wta_upsampler')) {
            my ($ok_w, $win) = _strictStr($fx->{wta_upsampler}, 'window', 'wta');
            return 1 if $ok_w && $win eq 'nos';
        }
        return 1 if $rmode eq 'nos' && $is_eff->('mojo2_uhd_dsp');
    }

    # Rule I: brir effective conflicts
    if ($is_eff->('brir')) {
        return 1 if $is_eff->('crossfeed') || $is_eff->('linkwitz_transform') || $is_on->('room_fir');
    }
    return 1 if _hasFieldConflict($is_on, $is_eff);

    return 0;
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
    if (_hasRuntimeFatalConflict($fx)) {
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
    if (!$up->{enabled}) {
        my $is_dsd_in = ($in_type && ($in_type eq 'dsf' || $in_type eq 'dff')) ? 1 : 0;
        my $sr = ($track && $track->can('samplerate')) ? int($track->samplerate() || 0) : 0;
        my $is_bp = _isPresetBitPerfectForDsd($preset, $is_dsd_in ? 0 : $sr);
        my $declip_on = (ref($fx->{declip_restore}) eq 'HASH' && _isJsonBool($fx->{declip_restore}{enabled}) && $fx->{declip_restore}{enabled}) ? 1 : 0;
        my $auto_deemph = 0;
        if (ref($fx->{deemphasis}) eq 'HASH' && _isJsonBool($fx->{deemphasis}{enabled}) && $fx->{deemphasis}{enabled}) {
            my ($okdm, $dm) = _strictStr($fx->{deemphasis}, 'mode', 'auto_min');
            $auto_deemph = 1 if $okdm && ($dm eq 'auto_min' || $dm eq 'auto_lin');
        }
        my $req_dsp = $is_bp ? ((!$is_dsd_in && ($declip_on || $auto_deemph)) ? 1 : 0) : 1;
        if ($is_dsd_in && $is_bp) {
            my $ch = ($track && $track->can('channels')) ? int($track->channels() || 2) : 2;
            my $rate_ok = (!$group_cap || !$sr || $sr <= $group_cap * 32);
            if ($ch <= 2 && $rate_ok && ($in_type ne 'dff' || !_isDstCompressedDff($track))) {
                return wantarray ? ($in_type, 1, $pid, 0) : $in_type;
            }
        }
        return wantarray ? ('flc', 0, $pid, $req_dsp) : 'flc';
    }
    return (wantarray ? ('flc', 0, $pid, 1) : 'flc') unless _validateBuiltinEffectParams('wta_upsampler', $up);
    my ($okm, $mode) = _strictStr($up, 'mode', 'pcm192');
    return (wantarray ? ('flc', 0, $pid, 1) : 'flc') unless $okm;
    my $out_c;
    if ($mode eq 'pcm768') {
        $out_c = 'wav';
    } elsif ($mode eq 'dsd256' || $mode eq 'dsd512') {
        my $sr = ($track && $track->can('samplerate')) ? int($track->samplerate() || 0) : 0;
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
