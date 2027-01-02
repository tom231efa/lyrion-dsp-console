package Plugins::HiFiDSPCaps::EffectRules;

# The rules of the effects, out of effect_rules.json, as scripts/hifi_pipeline/effect_rules.py and the page read them.
# tests/test_effect_rules.py compares the three.

use strict;
use warnings;

use Exporter qw(import);
use JSON::PP ();
use List::Util qw(max);

use Plugins::HiFiDSPCaps::StrictJson;

our @EXPORT = qw(_rules _readValues _readSettings _isOn _isIdle _hasRuntimeFatalConflict);

my $RULES;

# The file comes with the program and is read once. Without it every preset counts as one that cannot be played.
sub _rules {
    return $RULES ||= do {
        my $file = ($ENV{HIFI_DSP_SCRIPTS} || '/opt/hifi-dsp/scripts') . '/hifi_pipeline/effect_rules.json';
        my $r = eval {
            open(my $fh, '<:raw', $file) or die "$!\n";
            local $/;
            JSON::PP->new->utf8(1)->decode(<$fh>);
        };
        ref $r eq 'HASH' && $r->{effects} ? $r : { effects => {}, missing => "$file: " . ($@ || 'not what it should be') };
    };
}

# A condition such as "mix <= 1e-9 and mode = nos,os or box != none"; "and" binds closer. A list counts with its largest magnitude.
sub _holds {
    my ($sentence, $p) = @_;
    for my $part (split / or /, $sentence) {
        return 1 unless grep { !_test($p, split ' ') } split / and /, $part;
    }
    return 0;
}

sub _test {
    my ($p, $left, $op, $right, @more) = @_;
    my $v = $p->{$left};
    $v = max(map { abs } @$v) if ref $v;
    if ($op eq '=' || $op eq '!=') {
        my $is = grep { $_ eq $v || (/\A-?\d/ && $v =~ /\A-?[\d.]+(?:e[+-]?\d+)?\z/i && $_ == $v) } split /,/, $right;
        return $op eq '=' ? $is : !$is;
    }
    my $limit = exists $p->{$right} ? $p->{$right} : $right + 0;
    while (my ($sign, $term) = splice @more, 0, 2) { $limit += $sign eq '-' ? -$term : $term }
    return $op eq '<'  ? $v < $limit  : $op eq '>'  ? $v > $limit
         : $op eq '<=' ? $v <= $limit : $op eq '>=' ? $v >= $limit : abs($v - $limit) <= 1e-6;
}

sub _allowed {
    my ($d, $v) = @_;
    if (my $r = $d->{range}) {
        my @v = !$d->{count} ? $v : ref $v eq 'ARRAY' && @$v == $d->{count} ? @$v : undef;
        return !grep { !_isJsonNumber($_) || $_ < $r->[0] || $_ > $r->[1] } @v;
    }
    if (my $r = $d->{whole}) {
        return _isJsonInt($v) && $v >= $r->[0] && $v <= $r->[1];
    }
    return _isJsonBool($v) unless $d->{one_of} || $d->{or_name};
    return _isJsonInt($v) && grep { $_ == $v } @{ $d->{one_of} } if _isJsonInt($d->{default});
    return 0 unless _isJsonString($v);
    return 1 if grep { $_ eq $v } @{ $d->{one_of} || [] };
    return $d->{or_name} && $v =~ /\A(?:$RULES->{names}{ $d->{or_name} })\z/;
}

# These settings, with the usual value where there is none, or undef when one is not allowed.
sub _readValues {
    my ($settings, $st) = @_;
    my %p;
    for my $key (keys %$settings) {
        my $v = exists $st->{$key} ? $st->{$key} : $settings->{$key}{default};
        return undef unless _allowed($settings->{$key}, $v);
        $p{$key} = _isJsonBool($v) ? ($v ? 'true' : 'false') : $v;
    }
    return \%p;
}

# Every setting of an effect, likewise.
sub _readSettings {
    my ($fid, $st) = @_;
    return undef unless ref $st eq 'HASH' && (!exists $st->{enabled} || _isJsonBool($st->{enabled}));
    my $effect = _rules()->{effects}{$fid} or return {};    # one of the user's own
    my $settings = $effect->{settings};
    return undef if grep { $_ ne 'enabled' && !$settings->{$_} } keys %$st;
    my $p = _readValues($settings, $st) or return undef;
    for my $key (keys %$settings) {
        my ($only, $needed) = @{ $settings->{$key} }{qw(only needed)};
        return undef if $only && $only->{ $p->{$key} } && !_holds($only->{ $p->{$key} }, $p);
        return undef if $needed && $p->{$key} eq '' && $st->{enabled} && _holds($needed, $p);
    }
    return $p;
}

sub _isOn {
    my ($fx, $fid) = @_;
    my $st = $fx->{$fid};
    return ref $st eq 'HASH' && _isJsonBool($st->{enabled}) && $st->{enabled} ? 1 : 0;
}

# Whether an effect does nothing with these settings. $rate: that of a PCM track, undef for DSD, 0 where it does not matter.
sub _isIdle {
    my ($fid, $p, $rate) = @_;
    my $effect = _rules()->{effects}{$fid} or return 0;
    my $only = $effect->{pcm_only};
    return 1 if $only && !defined $rate && ($only eq 'always' || _holds($only, $p));
    for my $key ($rate ? grep { $effect->{settings}{$_}{above} } keys %$p : ()) {
        my $d = $effect->{settings}{$key};
        $p = { %$p, $key => $d->{default} } if $rate <= ($d->{above}{ $p->{$key} } // 0);
    }
    return $effect->{idle} && _holds($effect->{idle}, $p) ? 1 : 0;
}

# The combinations that the pipeline refuses to play. $stages: the programs ahead of the engine, which the catalogue names.
sub _hasRuntimeFatalConflict {
    my ($fx, $stages) = @_;
    return 1 if _rules()->{missing};
    my %groups = (%{ _rules()->{groups} }, stages => $stages);
    my %acts;
    my $acts = sub {
        my ($fid) = @_;
        return $acts{$fid} //= do {
            my $p = _isOn($fx, $fid) ? _readSettings($fid, $fx->{$fid}) : undef;
            _isOn($fx, $fid) && !($p && _isIdle($fid, $p, 0)) ? 1 : 0;
        };
    };
    for my $rule (@{ _rules()->{conflicts} }) {
        next if ($rule->{at} // '') eq 'save' || $rule->{without};
        my @used = map { my @f = grep { $acts->($_) } map { @{ $groups{$_} || [$_] } } @$_; @f ? \@f : () } @{ $rule->{sides} };
        next if @used < 2;
        return 1 unless $rule->{if};
        my %all;
        for my $fid (map { @$_ } @used) {
            my $p = _readSettings($fid, $fx->{$fid}) or return 1;    # the pipeline does not play these settings either
            $all{"$fid.$_"} = $p->{$_} for keys %$p;
        }
        return 1 if _holds($rule->{if}, \%all);
    }
    return 0;
}

1;
