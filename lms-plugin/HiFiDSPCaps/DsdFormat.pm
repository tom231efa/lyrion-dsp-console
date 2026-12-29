package Plugins::HiFiDSPCaps::DsdFormat;

use strict;
use warnings;

use Exporter qw(import);
use Time::HiRes ();

our @EXPORT = qw(
    _extractLargeFileCoverRef
    _clearCompetingDsdplayRules
    _volumeCurveForModel
    _extractClientVolume
    _writeClientVolumeIfChanged
    _isDstCompressedDff
);

# Extract embedded cover art bytes via 64-bit Perl seek when an audio file is >= 2 GiB
# (working around Image::Scale's signed 32-bit file-offset overflow on 11.2 MHz DSD256 .dsf).
sub _extractLargeFileCoverRef {
    my ($file) = @_;
    return undef unless defined $file && !ref($file) && $file !~ /\.(?:jpe?g|gif|png)$/i;
    return undef unless -f $file && ((-s $file) || 0) >= 2147483647;
    eval { require Slim::Utils::GDResizer; };
    return undef if $@;
    my ($off, $len, $origref) = eval { Slim::Utils::GDResizer::_read_tag($file) };
    return $origref if !$@ && $origref && ref($origref) eq 'SCALAR';
    return undef if $@ || !defined($off) || $off < 2147483647 || !defined($len) || $len <= 0 || $len > 33554432;
    if (open my $fh, '<', $file) {
        binmode $fh;
        if (seek($fh, $off, 0)) {
            my $buf = '';
            my $n = read($fh, $buf, $len);
            close $fh;
            return \$buf if defined($n) && $n == $len;
        } else {
            close $fh;
        }
    }
    return undef;
}

sub _clearCompetingDsdplayRules {
    no warnings 'once';
    my $ct = \%Slim::Player::TranscodingHelper::commandTable;
    my $cp = \%Slim::Player::TranscodingHelper::capabilities;
    return unless ref($ct) eq 'HASH';
    for my $k (keys %$ct) {
        next unless $k =~ /^(?:dsf|dff)-flc-\*-[0-9a-f:]+$/i;
        my $cmd = $ct->{$k};
        if (defined $cmd && $cmd =~ /\[dsdplay\]/) {
            delete $ct->{$k};
            delete $cp->{$k} if ref($cp) eq 'HASH';
        }
    }
}

sub _volumeCurveForModel {
    my ($model) = @_;
    my $m = lc($model || '');
    return 'squeezebox2'
        if $m =~ /^(?:slimp3|squeezebox|squeezebox2|boom|receiver|softsqueeze|squeezeslave|transporter)$/;
    return 'squeezeplay';
}

sub _extractClientVolume {
    my ($client) = @_;
    my $vol = 100;
    if ($client && $client->can('volume')) {
        my $v = $client->volume();
        if (defined $v && $v =~ /^-?\d+(?:\.\d+)?$/) {
            # LMS stores muted volume as negative (-vol); keep magnitude so unmute causes zero bass surge
            my $av = abs($v);
            $vol = int($av + 0.5);
            $vol = 0   if $vol < 0;
            $vol = 100 if $vol > 100;
        }
    }
    return $vol;
}

sub _writeClientVolumeIfChanged {
    my ($dir, $cid, $vol, $curve) = @_;
    return unless defined $dir && -d $dir && defined $cid && length($cid);

    (my $cid_dash = lc($cid)) =~ tr/.:/-/;
    $cid_dash =~ s/[^a-z0-9_-]//g;
    return unless length($cid_dash);

    my $vpath = "$dir/vol_$cid_dash.txt";
    my $payload = "$vol $curve\n";
    # L5: Skip redundant writes ONLY when on-disk content already matches $payload (auto-heals external edits!)
    if (-f $vpath && open my $rfh, '<', $vpath) {
        my $cur = '';
        read($rfh, $cur, 64);
        close($rfh);
        return if $cur eq $payload;
    }

    my $tmp = "$vpath.tmp.$$";
    if (open my $fh, '>', $tmp) {
        my $ok = (print $fh $payload) && close($fh);
        if ($ok) {
            chmod 0644, $tmp;
            unlink $tmp unless rename($tmp, $vpath);
        } else {
            unlink $tmp;
        }
    }
}

# LMS asks repeatedly about the same track while choosing a route and checking seek support.
my ($dff_key, $dff_dst);

sub _isDstCompressedDff {
    my ($track) = @_;
    # Conservative fallback: return 1 (transcode via FLAC/FFmpeg) whenever a DFF cannot be
    # positively verified as uncompressed DSD with no DST audio or unknown/bad CMPR.
    return 1 unless $track && $track->can('path');
    my $path = eval { $track->path() };
    return 1 unless defined $path;
    my @st = Time::HiRes::stat($path);
    return 1 unless @st && -f _ && $st[7] >= 16;
    my $key = join(':', $path, @st[0, 1, 7], map { sprintf('%.9f', $_) } @st[9, 10]);
    return $dff_dst if defined($dff_key) && $key eq $dff_key;
    my $file_size = $st[7];

    open my $fh, '<', $path or return 1;
    binmode $fh;
    my $hdr = '';
    if (read($fh, $hdr, 16) != 16 || substr($hdr, 0, 4) ne 'FRM8' || substr($hdr, 12, 4) ne 'DSD ') {
        close $fh;
        return 1;
    }
    my $frm8_size = unpack('Q>', substr($hdr, 4, 8));
    if ($frm8_size < 4 || $frm8_size > $file_size - 12) {
        close $fh;
        return 1;
    }
    my $end_pos = 12 + $frm8_size;

    my $pos = 16;
    my $chunks = 0;
    my $saw_dst_audio = 0;
    my $saw_dsd_audio = 0;
    my $cmpr_bad = 0;
    my $truncated = 0;

    while ($pos + 12 <= $end_pos && $chunks < 4096) {
        seek($fh, $pos, 0) or do { $truncated = 1; last; };
        my $ch = '';
        if (read($fh, $ch, 12) != 12) {
            $truncated = 1;
            last;
        }
        my ($cid, $csz) = unpack('a4Q>', $ch);
        $chunks++;
        my $data_start = $pos + 12;
        if ($csz > $end_pos - $data_start) {
            $truncated = 1;
            last;
        }
        my $cend = $data_start + $csz;
        my $pad  = $csz & 1;
        if ($cend + $pad > $end_pos) {
            $truncated = 1;
            last;
        }

        if ($cid eq 'DST ') {
            $saw_dst_audio = 1;
            last;
        } elsif ($cid eq 'DSD ') {
            if ($csz > 0) {
                $saw_dsd_audio = 1;
            } else {
                $truncated = 1;
            }
        } elsif ($cid eq 'PROP' && $csz >= 4) {
            my $ptype = '';
            if (read($fh, $ptype, 4) == 4 && $ptype eq 'SND ') {
                my $spos = $data_start + 4;
                my $subs = 0;
                while ($spos + 12 <= $cend && $subs < 4096) {
                    seek($fh, $spos, 0) or do { $truncated = 1; last; };
                    my $sh = '';
                    if (read($fh, $sh, 12) != 12) {
                        $truncated = 1;
                        last;
                    }
                    my ($sid, $ssz) = unpack('a4Q>', $sh);
                    $subs++;
                    my $sdata = $spos + 12;
                    if ($ssz > $cend - $sdata) {
                        $truncated = 1;
                        last;
                    }
                    my $send = $sdata + $ssz;
                    my $spad = $ssz & 1;
                    if ($send + $spad > $cend) {
                        $truncated = 1;
                        last;
                    }
                    if ($sid eq 'CMPR') {
                        if ($ssz < 4) {
                            $cmpr_bad = 1;
                        } else {
                            my $cmpr = '';
                            if (read($fh, $cmpr, 4) != 4 || $cmpr ne 'DSD ') {
                                $cmpr_bad = 1;
                            }
                        }
                    }
                    $spos = $send + $spad;
                }
                $truncated = 1 if $spos != $cend;
            }
        }
        $pos = $cend + $pad;
    }
    $truncated = 1 if !$saw_dst_audio && $pos != $end_pos;
    close $fh;
    return 1 if $truncated || $cmpr_bad || !($saw_dst_audio || $saw_dsd_audio);
    ($dff_key, $dff_dst) = ($key, $saw_dst_audio);
    return $dff_dst;
}

1;
