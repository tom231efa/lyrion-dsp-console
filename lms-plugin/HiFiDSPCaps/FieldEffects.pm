package Plugins::HiFiDSPCaps::FieldEffects;

# Sound-field effects: parameter schema, no-op rules and conflicts. The table mirrors
# scripts/hifi_pipeline/field_effects.py; tests/test_effect_schema.py compares the two.

use strict;
use warnings;

use Exporter qw(import);

use Plugins::HiFiDSPCaps::StrictJson;

our @EXPORT_OK = qw(_isFieldEffect _validFieldParams _isNoopField _hasFieldConflict %FIELD_SCHEMA);

# key => [type, default, low, high] for numbers, [type, default, choices...] for 'int' and 'str'
our %FIELD_SCHEMA = (
    speaker_xtc => {
        mode     => ['str', 'regularized', qw(regularized race)],
        span_deg => ['num', 30.0, 10.0, 70.0],
        strength => ['num', 0.6, 0.0, 1.0],
    },
    stereo_field => {
        width_db => ['num', 4.0, 0.0, 8.0],
        centre   => ['num', 0.0, 0.0, 1.0],
    },
    speaker_phase => {
        xo1_hz    => ['num', 2500.0, 40.0, 12000.0],
        xo1_order => ['int', 4, 0, 2, 4, 8],
        xo2_hz    => ['num', 300.0, 40.0, 12000.0],
        xo2_order => ['int', 0, 0, 2, 4, 8],
        box       => ['str', 'none', qw(none sealed vented)],
        box_hz    => ['num', 45.0, 20.0, 200.0],
        box_q     => ['num', 0.707, 0.3, 2.0],
    },
    headphone_target => {
        model    => ['str', 'hd820', qw(hd820 hd800s ie900)],
        target   => ['str', 'auto', qw(auto harman diffuse chamber)],
        strength => ['num', 1.0, 0.0, 1.0],
        bass_db  => ['num', 0.0, 0.0, 6.0],
    },
);

sub _isFieldEffect {
    my ($k) = @_;
    return exists $FIELD_SCHEMA{$k} ? 1 : 0;
}

# All parameters with defaults filled in, or undef when one is malformed.
sub _readFieldParams {
    my ($k, $st) = @_;
    my $schema = $FIELD_SCHEMA{$k};
    return undef unless _hasOnlyKeys($st, 'enabled', keys %$schema);
    my %p;
    for my $key (keys %$schema) {
        my ($type, $default, @allowed) = @{ $schema->{$key} };
        my ($ok, $v);
        if ($type eq 'num') {
            ($ok, $v) = _strictNum($st, $key, $default);
            $ok = 0 if $ok && ($v < $allowed[0] || $v > $allowed[1]);
        } elsif ($type eq 'int') {
            ($ok, $v) = _strictIntIn($st, $key, $default, \@allowed);
        } else {
            ($ok, $v) = _strictStr($st, $key, $default);
            $ok = 0 if $ok && !grep { $_ eq $v } @allowed;
        }
        return undef unless $ok;
        $p{$key} = $v;
    }
    return undef if ($p{target} // '') eq 'chamber' && $p{model} ne 'hd820';
    return \%p;
}

sub _validFieldParams {
    my ($k, $st) = @_;
    return defined(_readFieldParams($k, $st)) ? 1 : 0;
}

# For an enabled effect: 1 when its valid parameters do nothing.
sub _isNoopField {
    my ($k, $st) = @_;
    my $p = _readFieldParams($k, $st) or return 0;
    return $p->{strength} <= 0 ? 1 : 0 if $k eq 'speaker_xtc';
    return ($p->{width_db} <= 0 && $p->{centre} <= 0) ? 1 : 0 if $k eq 'stereo_field';
    return ($p->{xo1_order} == 0 && $p->{xo2_order} == 0 && $p->{box} eq 'none') ? 1 : 0 if $k eq 'speaker_phase';
    return ($p->{strength} <= 0 && $p->{bass_db} <= 0) ? 1 : 0;
}

# The combinations hifi-pipeline refuses to run. $is_on / $is_eff report "enabled" and "enabled and not a no-op".
sub _hasFieldConflict {
    my ($is_on, $is_eff) = @_;
    my $xtc     = $is_eff->('speaker_xtc');
    my $stereo  = $is_eff->('stereo_field');
    my $speaker = $xtc || $stereo || $is_eff->('speaker_phase');
    my $target  = $is_eff->('headphone_target');
    return 1 if $xtc && $stereo;
    return 1 if $speaker && ($target || $is_eff->('brir') || $is_eff->('crossfeed') || $is_eff->('otl_hd820'));
    return $target && ($is_on->('room_fir') || $is_eff->('linkwitz_transform')) ? 1 : 0;
}

1;
