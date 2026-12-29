package Plugins::HiFiDSPCaps::StrictJson;

# Strict JSON reading shared by the plugin's validators: duplicate-key detection and typed field access.

use strict;
use warnings;

use B ();
use Encode ();
use Exporter qw(import);
use JSON::PP ();

our @EXPORT = qw(
    _jsonHasDuplicateKeys _isJsonNumber _isJsonInt _isJsonBool
    _strictNum _strictIntRange _strictIntIn _strictStr _hasOnlyKeys
);

my $WS = qr/[\x20\x09\x0A\x0D]*+/;
my $JSON_STR = JSON::PP->new->utf8(1)->allow_nonref(1);

# Read one JSON string at pos($$sr); returns its UTF-8 bytes, or undef when malformed.
sub _scanJsonString {
    my ($sr) = @_;
    return undef unless $$sr =~ /\G"((?:[^"\\\x00-\x1f]++|\\.)*+)"/gcs;
    my $body = $1;
    return $body if index($body, '\\') < 0;
    my $dec = eval { $JSON_STR->decode(qq("$body")) };
    return undef if $@ || !defined $dec;
    utf8::encode($dec);
    return $dec;
}

# Returns 1 when the value at pos($$sr) is malformed, too deep, or repeats an object key.
sub _scanJsonValue {
    my ($sr, $depth, $ctx, $catalog_str_keys) = @_;
    return 1 if $depth > 64;
    $$sr =~ /\G$WS/gc;
    if ($$sr =~ /\G\{$WS/gc) {
        return 0 if $$sr =~ /\G\}/gc;
        my %seen;
        while (1) {
            $$sr =~ /\G$WS/gc;
            my $k = _scanJsonString($sr);
            return 1 if !defined($k) || $seen{$k}++;
            return 1 unless $$sr =~ /\G$WS:$WS/gc;
            if ($catalog_str_keys && $ctx eq 'effect_item' && exists $catalog_str_keys->{$k}) {
                return 1 if substr($$sr, pos($$sr), 1) ne '"';
            }
            my $child_ctx = ($depth == 0 && $k eq 'effects') ? 'effects_arr' : '';
            return 1 if _scanJsonValue($sr, $depth + 1, $child_ctx, $catalog_str_keys);
            $$sr =~ /\G$WS/gc;
            return 0 if $$sr =~ /\G\}/gc;
            return 1 unless $$sr =~ /\G,/gc;
        }
    }
    if ($$sr =~ /\G\[$WS/gc) {
        return 0 if $$sr =~ /\G\]/gc;
        my $elem_ctx = ($ctx eq 'effects_arr') ? 'effect_item' : '';
        while (1) {
            return 1 if _scanJsonValue($sr, $depth + 1, $elem_ctx, $catalog_str_keys);
            $$sr =~ /\G$WS/gc;
            return 0 if $$sr =~ /\G\]/gc;
            return 1 unless $$sr =~ /\G,/gc;
        }
    }
    if (substr($$sr, pos($$sr) || 0, 1) eq '"') {
        return defined(_scanJsonString($sr)) ? 0 : 1;
    }
    return $$sr =~ /\G(?:true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)/gc ? 0 : 1;
}

# Single pass over the raw bytes. LMS runs in one process, so this must stay linear in file size:
# walking the decoded string with substr() took seconds on a 60 KB profiles.json.
sub _jsonHasDuplicateKeys {
    my ($raw_bytes, $catalog_str_keys) = @_;
    return 1 unless defined $raw_bytes;
    my $probe = $raw_bytes; # decode() with a CHECK flag may modify its argument
    return 1 unless defined eval { Encode::decode('UTF-8', $probe, Encode::FB_CROAK) };
    my $s = $raw_bytes;
    pos($s) = 0;
    return 1 if _scanJsonValue(\$s, 0, '', $catalog_str_keys);
    $s =~ /\G$WS/gc;
    return (pos($s) || 0) == length($s) ? 0 : 1;
}

sub _isJsonNumber {
    my ($v) = @_;
    return 0 if !defined($v) || ref($v);
    my $flags = B::svref_2object(\$v)->FLAGS;
    # Distinguish actual JSON numbers (SVf_IOK / SVf_NOK set without string-only SVf_POK)
    # from numeric strings such as "0" (which have SVf_POK only under JSON::XS & JSON::PP).
    return 0 if ($flags & B::SVf_POK()) && !($flags & (B::SVf_IOK() | B::SVf_NOK()));
    return 0 unless ($flags & (B::SVf_IOK() | B::SVf_NOK()));
    return 0 if $v != $v || abs($v) == 9**9**9;
    return 1;
}

sub _isJsonInt {
    my ($v) = @_;
    return 0 if !defined($v) || ref($v);
    my $flags = B::svref_2object(\$v)->FLAGS;
    # Reject strings (SVf_POK without SVf_IOK) and JSON floats such as 60.0 (SVf_NOK).
    return 0 if ($flags & B::SVf_POK()) && !($flags & B::SVf_IOK());
    return 0 if ($flags & B::SVf_NOK());
    return ($flags & B::SVf_IOK()) ? 1 : 0;
}

sub _isJsonBool {
    my ($v) = @_;
    return 0 unless defined $v;
    my $r = ref($v);
    # Accept ONLY blessed JSON decoder booleans (JSON::PP::Boolean, JSON::XS::Boolean,
    # Types::Serialiser::Boolean); NEVER bare numeric 0/1.
    return ($r && $r =~ /Boolean/i) ? 1 : 0;
}

sub _strictNum {
    my ($st, $key, $default) = @_;
    return (1, $default) unless exists $st->{$key};
    my $v = $st->{$key};
    return (0, 0) unless _isJsonNumber($v);
    return (1, $v + 0.0);
}

sub _strictIntRange {
    my ($st, $key, $default, $lo, $hi) = @_;
    return (1, $default) unless exists $st->{$key};
    my $v = $st->{$key};
    return (0, 0) unless _isJsonInt($v);
    my $iv = int($v);
    return (0, 0) if $iv < $lo || $iv > $hi;
    return (1, $iv);
}

sub _strictIntIn {
    my ($st, $key, $default, $allowed_ref) = @_;
    return (1, $default) unless exists $st->{$key};
    my $v = $st->{$key};
    return (0, 0) unless _isJsonInt($v);
    my $iv = int($v);
    return (0, 0) unless grep { $_ == $iv } @$allowed_ref;
    return (1, $iv);
}

sub _strictStr {
    my ($st, $key, $default) = @_;
    return (1, $default) unless exists $st->{$key};
    my $v = $st->{$key};
    return (0, '') if !defined($v) || ref($v);
    my $flags = B::svref_2object(\$v)->FLAGS;
    # Reject bare numbers masquerading as strings unless SVf_POK is set
    return (0, '') unless ($flags & B::SVf_POK());
    return (1, $v);
}

sub _hasOnlyKeys {
    my ($st, @allowed) = @_;
    my %ok = map { $_ => 1 } @allowed;
    for my $key (keys %$st) {
        return 0 unless $ok{$key};
    }
    return 1;
}

1;
