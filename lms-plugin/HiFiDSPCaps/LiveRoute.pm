package Plugins::HiFiDSPCaps::LiveRoute;

use strict;
use warnings;

use Digest::SHA qw(sha256_hex);
use Encode ();
use Exporter qw(import);
use Scalar::Util qw(blessed refaddr weaken);
use Time::HiRes ();
use Plugins::HiFiDSPCaps::GaplessJoin;

our @EXPORT = qw(
    _lrNewHex32
    _lrMonoMs
    _lrEpoch
    _lrRegisterRoute
    _lrOnTokenize
    _lrOnPlaylistEvent
    _lrClearClient
    _lrGetLiveRoute
    _lrPipelineFormat
    _lrPruneDisconnected
    _lrResetAll
);

my $EPOCH = '';
my $GENERATION = 0;
my $ROUTE_SEQ  = 0;
my %LIVE_ROUTE;       # lc(mac) => live_route hashref
my %CANDIDATES;       # refaddr($song) => { song => weakref, cid => mac, route => hashref }
my %ROUTE_INDEX;      # route_id => { cid => mac, client => weakref, song => weakref, song_addr => int, route => hashref, tokenized => 0|1, seq => int }

sub _lrNewHex32 {
    my $buf = '';
    if (open my $fh, '<:raw', '/dev/urandom') {
        my $n = read($fh, $buf, 16);
        close $fh;
        return unpack('H32', $buf) if defined($n) && $n == 16;
    }
    my $out = '';
    for (1 .. 8) {
        $out .= sprintf('%04x', int(rand(65536)));
    }
    return $out;
}

sub _lrEpoch {
    $EPOCH = substr(_lrNewHex32(), 0, 16) unless $EPOCH;
    return $EPOCH;
}

sub _lrMonoMs {
    my $t = eval {
        require Time::HiRes;
        Time::HiRes::clock_gettime(Time::HiRes::CLOCK_MONOTONIC());
    };
    $t = Time::HiRes::time() if $@ || !defined($t);
    return int($t * 1000);
}

sub _lrWallMs {
    return int(Time::HiRes::time() * 1000);
}

sub _sweepDeadCandidates {
    my %live_rids;
    for my $r (values %LIVE_ROUTE) {
        $live_rids{$r->{route_id}} = 1 if ref($r) eq 'HASH' && $r->{route_id};
    }
    for my $addr (keys %CANDIDATES) {
        my $c = $CANDIDATES{$addr};
        if (!$c || !defined($c->{song})) {
            my $rid = ($c && $c->{route}) ? ($c->{route}{route_id} || '') : '';
            delete $ROUTE_INDEX{$rid} if $rid && !$live_rids{$rid};
            delete $CANDIDATES{$addr};
        }
    }
    for my $rid (keys %ROUTE_INDEX) {
        next if $live_rids{$rid};
        my $e = $ROUTE_INDEX{$rid};
        if (!$e || ($e->{song_addr} && !defined($e->{song}))) {
            delete $ROUTE_INDEX{$rid};
        }
    }
}

sub _boundRouteIndex {
    my ($protect_rid) = @_;
    return unless scalar(keys %ROUTE_INDEX) > 256;

    my %keep;
    $keep{$protect_rid} = 1 if defined($protect_rid) && length($protect_rid);
    for my $r (values %LIVE_ROUTE) {
        $keep{$r->{route_id}} = 1 if ref($r) eq 'HASH' && $r->{route_id};
    }
    for my $c (values %CANDIDATES) {
        $keep{$c->{route}{route_id}} = 1 if $c && $c->{route} && $c->{route}{route_id};
    }

    my @untokenized = sort {
        ($ROUTE_INDEX{$a}{seq} || 0) <=> ($ROUTE_INDEX{$b}{seq} || 0)
    } grep { !$keep{$_} && !$ROUTE_INDEX{$_}{tokenized} } keys %ROUTE_INDEX;

    for my $rid (@untokenized) {
        last if scalar(keys %ROUTE_INDEX) <= 256;
        delete $ROUTE_INDEX{$rid};
    }
    return unless scalar(keys %ROUTE_INDEX) > 256;

    my @other = sort {
        ($ROUTE_INDEX{$a}{seq} || 0) <=> ($ROUTE_INDEX{$b}{seq} || 0)
    } grep { !$keep{$_} } keys %ROUTE_INDEX;

    for my $rid (@other) {
        last if scalar(keys %ROUTE_INDEX) <= 256;
        delete $ROUTE_INDEX{$rid};
    }
}

sub _routesEquivalent {
    my ($a, $b) = @_;
    return 0 unless ref($a) eq 'HASH' && ref($b) eq 'HASH';
    for my $k (qw(kind format in_type preset_id track_id track_url_sha)) {
        return 0 if ($a->{$k} // '') ne ($b->{$k} // '');
    }
    for my $k (qw(native_dsd is_dst samplerate channels)) {
        return 0 if int($a->{$k} || 0) != int($b->{$k} || 0);
    }
    return 1;
}

sub _trackIdentity {
    my ($track) = @_;
    return ('', '') unless $track && blessed($track);
    my $tid = '';
    if ($track->can('id')) {
        my $v = eval { $track->id() };
        $tid = defined($v) ? "$v" : '';
    }
    my $sha = '';
    if ($track->can('url')) {
        my $u = eval { $track->url() };
        if (defined($u) && length($u)) {
            my $bytes = Encode::is_utf8($u) ? eval { Encode::encode('UTF-8', "$u") } : "$u";
            $sha = eval { substr(sha256_hex(defined($bytes) ? $bytes : "$u"), 0, 16) } // '';
        }
    }
    return ($tid, $sha);
}

# A queue that is moved to another player goes on there with the song that the first one began, and with the next one if LMS has
# asked for it already. So does a group that its first player leaves. Returns whether the song is that of another player now.
sub _passOn {
    my ($c) = @_;
    my $ctrl = eval { $c->{song}->owner } or return 0;
    my $client = eval { $ctrl->master } or return 0;
    my $cid = lc($client->id);
    return 0 if $cid eq $c->{cid} || eval { $ctrl->isStopped };
    my $playing = _isCurrentlyPlayingSong($client, $c->{song});
    return 0 unless $playing || grep { refaddr($_) == refaddr($c->{song}) } @{ (eval { $ctrl->songqueue }) || [] };
    if (my $e = $ROUTE_INDEX{$c->{route}{route_id}}) {
        @$e{qw(cid client)} = ($cid, $client);
        weaken($e->{client});
    }
    $c->{cid} = $cid;
    $LIVE_ROUTE{$cid} = $c->{route} if $playing;
    _gjPassOn($c->{song}, $client);
    return 1;
}

sub _purgeClientCandidates {
    my ($cid) = @_;
    return unless defined($cid) && length($cid);
    for my $addr (keys %CANDIDATES) {
        my $c = $CANDIDATES{$addr};
        if (!$c || ($c->{cid} // '') eq $cid) {
            next if $c && _passOn($c);
            my $rid = ($c && $c->{route}) ? ($c->{route}{route_id} || '') : '';
            delete $ROUTE_INDEX{$rid} if $rid;
            delete $CANDIDATES{$addr};
        }
    }
    for my $rid (keys %ROUTE_INDEX) {
        my $e = $ROUTE_INDEX{$rid};
        if (!$e || ($e->{cid} // '') eq $cid) {
            delete $ROUTE_INDEX{$rid};
        }
    }
}

sub _isCurrentlyPlayingSong {
    my ($client, $song) = @_;
    return 0 unless $client && blessed($client) && $song && blessed($song);
    # Never promote candidate when controller cannot confirm active playingSong
    return 0 unless $client->can('controller');
    my $ctrl = eval { $client->controller() };
    return 0 unless $ctrl && blessed($ctrl) && $ctrl->can('playingSong');
    my $playing = eval { $ctrl->playingSong() };
    return 0 unless defined($playing) && blessed($playing);
    return (refaddr($playing) == refaddr($song)) ? 1 : 0;
}

sub _cloneTranscoderItem {
    my ($item, $new_cmd) = @_;
    my %copy = %$item;
    $copy{command} = $new_cmd if defined $new_cmd;
    # Isolate nested usedCapabilities arrayref so LMS tokenizer never mutates caller's object
    if (ref($item->{usedCapabilities}) eq 'ARRAY') {
        $copy{usedCapabilities} = [ @{ $item->{usedCapabilities} } ];
    }
    return \%copy;
}

sub _cloneInjectPipelineIds {
    my ($item, $route_id, $stream_id) = @_;
    return ($item, 0) unless ref($item) eq 'HASH' && defined($item->{command});
    my $cmd = $item->{command};
    return ($item, 0) if $cmd eq '-';
    # Strictly anchor [hifi-pipeline] as the first program token
    return ($item, 0) unless $cmd =~ /\A\s*\[hifi-pipeline\](?:\s|\z)/i;
    my $new_cmd = $cmd;
    $new_cmd =~ s/\s+--route-id\s+[0-9a-f]{32}//ig;
    $new_cmd =~ s/\s+--stream-id\s+[0-9a-f]{32}//ig;
    $new_cmd =~ s/\A(\s*\[hifi-pipeline\])/$1 --route-id $route_id --stream-id $stream_id/i;
    return (_cloneTranscoderItem($item, $new_cmd), 1);
}

my %NATIVE_KIND_MAP = (
    dsf => 'native_dsf',
    dff => 'native_dff',
    flc => 'native_flac',
    wav => 'native_wav',
    aif => 'native_aif',
    alc => 'native_alc',
    wvp => 'native_wvp',
);

sub _lrRegisterRoute {
    my ($song, $client, $item, $actual_fmt, $in_type, $track, $is_native_dsd, $is_dst, $pid) = @_;
    return ($item, 0) unless $client && $client->id;
    _sweepDeadCandidates();

    my $cid      = lc($client->id);
    my $route_id = _lrNewHex32();
    my $stream_id = _lrNewHex32();
    my ($new_item, $injected) = _cloneInjectPipelineIds($item, $route_id, $stream_id);

    my $cmd_str = (ref($new_item) eq 'HASH' && defined($new_item->{command})) ? $new_item->{command} : '';
    my $kind;
    if ($cmd_str eq '-') {
        my $it = defined($in_type) ? lc($in_type) : '';
        $kind = $NATIVE_KIND_MAP{$it} || 'native_other';
    } elsif ($injected) {
        $kind = 'hyper';
    } else {
        $kind = 'external';
    }

    my $ch_n  = int(($track && $track->can('channels'))   ? ($track->channels()   || 0) : 0);
    my $sr_n  = int(($track && $track->can('samplerate')) ? ($track->samplerate() || 0) : 0);
    my $dst_n = $is_dst        ? 1 : 0;
    my $nat_n = $is_native_dsd ? 1 : 0;
    my $fmt_s = defined($actual_fmt) ? "$actual_fmt" : '';
    my $in_s  = defined($in_type)    ? "$in_type"    : '';
    my $pid_s = defined($pid)        ? "$pid"        : '';
    my ($tid, $tsha) = _trackIdentity($track);
    my $song_addr = ($song && blessed($song)) ? refaddr($song) : 0;

    if ($kind ne 'hyper' && $song_addr) {
        if (my $prev = $CANDIDATES{$song_addr}) {
            if (($prev->{cid} // '') eq $cid && ref($prev->{route}) eq 'HASH') {
                my $cand_meta = {
                    kind          => $kind,
                    format        => $fmt_s,
                    in_type       => $in_s,
                    preset_id     => $pid_s,
                    track_id      => $tid,
                    track_url_sha => $tsha,
                    native_dsd    => $nat_n + 0,
                    is_dst        => $dst_n + 0,
                    samplerate    => $sr_n + 0,
                    channels      => $ch_n + 0,
                };
                if (_routesEquivalent($prev->{route}, $cand_meta)) {
                    my $cur_live = $LIVE_ROUTE{$cid};
                    my $cur_rid  = (ref($cur_live) eq 'HASH' && defined($cur_live->{route_id})) ? $cur_live->{route_id} : '';
                    my $prev_rid = defined($prev->{route}{route_id}) ? $prev->{route}{route_id} : '';
                    if (_isCurrentlyPlayingSong($client, $song) && $cur_rid ne $prev_rid) {
                        $LIVE_ROUTE{$cid} = $prev->{route};
                        return ($new_item, 1);
                    }
                    return ($new_item, 0);
                }
            }
        }
    }

    my $gen_n  = ($kind eq 'hyper') ? ($GENERATION + 0) : (++$GENERATION + 0);
    my $mono_n = _lrMonoMs() + 0;
    my $wall_n = _lrWallMs() + 0;

    my $route = {
        client        => $cid,  # whose name the files of the stream bear, whoever plays it later
        format        => $fmt_s,
        in_type       => $in_s,
        channels      => $ch_n + 0,
        samplerate    => $sr_n + 0,
        is_dst        => $dst_n + 0,
        native_dsd    => $nat_n + 0,
        preset_id     => $pid_s,
        epoch         => _lrEpoch(),
        generation    => $gen_n,
        route_id      => $route_id,
        stream_id     => $stream_id,
        kind          => $kind,
        track_id      => $tid,
        track_url_sha => $tsha,
        ts_mono_ms    => $mono_n,
        ts_wall_ms    => $wall_n,
    };

    $ROUTE_INDEX{$route_id} = {
        cid       => $cid,
        client    => $client,
        song      => $song,
        song_addr => $song_addr,
        route     => $route,
        tokenized => ($kind eq 'hyper' ? 0 : 1),
        seq       => ++$ROUTE_SEQ,
    };
    weaken($ROUTE_INDEX{$route_id}{client}) if $client && blessed($client);
    weaken($ROUTE_INDEX{$route_id}{song})   if $song   && blessed($song);

    if ($kind eq 'hyper') {
        _boundRouteIndex($route_id);
        return ($new_item, 0);
    }

    if ($song_addr) {
        # Revoke any superseded route_id for the same Song before installing the new one
        if (my $prev = $CANDIDATES{$song_addr}) {
            my $old_rid = ($prev->{route} && $prev->{route}{route_id}) ? $prev->{route}{route_id} : '';
            delete $ROUTE_INDEX{$old_rid} if $old_rid && $old_rid ne $route_id;
        }
        $CANDIDATES{$song_addr} = { song => $song, cid => $cid, route => $route };
        weaken($CANDIDATES{$song_addr}{song});
    }
    _boundRouteIndex($route_id);

    my $promoted = 0;
    if (_isCurrentlyPlayingSong($client, $song)) {
        $LIVE_ROUTE{$cid} = $route;
        $promoted = 1;
    }
    return ($new_item, $promoted);
}

sub _lrOnTokenize {
    my ($transcoder) = @_;
    return ($transcoder, 0) unless ref($transcoder) eq 'HASH' && defined($transcoder->{command});
    my $cmd = $transcoder->{command};
    return ($transcoder, 0) unless $cmd =~ /\A\s*\[hifi-pipeline\](?:\s|\z)/i;
    return ($transcoder, 0) unless $cmd =~ /--route-id\s+([0-9a-f]{32})/i;
    my $rid = lc($1);
    my $entry = $ROUTE_INDEX{$rid};
    return (_cloneTranscoderItem($transcoder, undef), 0) unless $entry && ref($entry->{route}) eq 'HASH';

    my $new_sid = _lrNewHex32();
    my $new_cmd = $cmd;
    if ($new_cmd =~ /--stream-id\s+[0-9a-f]{32}/i) {
        $new_cmd =~ s/--stream-id\s+[0-9a-f]{32}/--stream-id $new_sid/i;
    } else {
        $new_cmd =~ s/(--route-id\s+[0-9a-f]{32})/$1 --stream-id $new_sid/i;
    }

    $new_cmd =~ s/\s+--(?:prev-track|next-track|prev-stream|prev-gain|join-ticket|player-buffer)\s+\S+//g;
    $new_cmd =~ s/\s+--cue-seek\b//g;
    my $join = _gjOptions($entry->{client}, $entry->{song}, $transcoder->{start}, $new_sid);
    $new_cmd =~ s/(--stream-id\s+[0-9a-f]{32})/$1$join/i;

    my $copy = _cloneTranscoderItem($transcoder, $new_cmd);

    $GENERATION++;
    my $old_r = $entry->{route};
    my $updated = {
        %$old_r,
        generation => $GENERATION + 0,
        stream_id  => $new_sid,
        ts_mono_ms => _lrMonoMs() + 0,
        ts_wall_ms => _lrWallMs() + 0,
    };
    $entry->{route}     = $updated;
    $entry->{tokenized} = 1;

    my $cid = $entry->{cid};
    if ($entry->{song_addr} && defined $entry->{song}) {
        if (my $prev = $CANDIDATES{$entry->{song_addr}}) {
            my $old_rid = ($prev->{route} && $prev->{route}{route_id}) ? $prev->{route}{route_id} : '';
            delete $ROUTE_INDEX{$old_rid} if $old_rid && $old_rid ne $rid;
        }
        $CANDIDATES{$entry->{song_addr}} = { song => $entry->{song}, cid => $cid, route => $updated };
        weaken($CANDIDATES{$entry->{song_addr}}{song});
    }

    my $changed_live = 0;
    my $is_playing = ($entry->{client} && $entry->{song} && _isCurrentlyPlayingSong($entry->{client}, $entry->{song})) ? 1 : 0;
    my $cur_live   = defined($cid) ? $LIVE_ROUTE{$cid} : undef;
    my $same_live  = (ref($cur_live) eq 'HASH' && ($cur_live->{route_id} // '') eq $rid) ? 1 : 0;
    if (defined($cid) && ($is_playing || $same_live)) {
        $LIVE_ROUTE{$cid} = $updated;
        $changed_live = 1;
    }
    return ($copy, $changed_live);
}

sub _lrOnPlaylistEvent {
    my ($client, $is_stop) = @_;
    return 0 unless $client && blessed($client) && $client->can('id') && $client->id;
    _sweepDeadCandidates();
    my $cid = lc($client->id);
    if ($is_stop) {
        _purgeClientCandidates($cid);
        if (exists $LIVE_ROUTE{$cid}) {
            delete $LIVE_ROUTE{$cid};
            return 1;
        }
        return 0;
    }
    return 0 unless $client->can('controller');
    my $ctrl = eval { $client->controller() };
    return 0 unless $ctrl && blessed($ctrl) && $ctrl->can('playingSong');
    my $playing = eval { $ctrl->playingSong() };
    if (!defined($playing) || !blessed($playing)) {
        if (exists $LIVE_ROUTE{$cid}) {
            delete $LIVE_ROUTE{$cid};
            return 1;
        }
        return 0;
    }
    my $addr = refaddr($playing);
    my $cand = $CANDIDATES{$addr};
    if ($cand && ($cand->{cid} // '') eq $cid && ref($cand->{route}) eq 'HASH') {
        my $cur = $LIVE_ROUTE{$cid};
        if (!$cur || ($cur->{route_id} // '') ne ($cand->{route}{route_id} // '') || ($cur->{stream_id} // '') ne ($cand->{route}{stream_id} // '')) {
            $LIVE_ROUTE{$cid} = $cand->{route};
            return 1;
        }
        return 0;
    }
    # Unregistered new playingSong must invalidate stale live route instead of keeping old song
    if (exists $LIVE_ROUTE{$cid}) {
        delete $LIVE_ROUTE{$cid};
        return 1;
    }
    return 0;
}

sub _lrClearClient {
    my ($cid, $client, $song) = @_;
    return 0 unless defined($cid) && length($cid);
    $cid = lc($cid);
    if ($song && blessed($song)) {
        my $addr = refaddr($song);
        if (my $prev = delete $CANDIDATES{$addr}) {
            my $old_rid = ($prev->{route} && $prev->{route}{route_id}) ? $prev->{route}{route_id} : '';
            delete $ROUTE_INDEX{$old_rid} if $old_rid;
        }
        for my $rid (keys %ROUTE_INDEX) {
            my $e = $ROUTE_INDEX{$rid};
            if ($e && ($e->{song_addr} || 0) == $addr) {
                delete $ROUTE_INDEX{$rid};
            }
        }
        # Rejecting a prefetched song must NOT clear the currently playing song's live route
        if ($client && blessed($client) && !_isCurrentlyPlayingSong($client, $song)) {
            return 0;
        }
    } else {
        _purgeClientCandidates($cid);
    }
    if (exists $LIVE_ROUTE{$cid}) {
        delete $LIVE_ROUTE{$cid};
        return 1;
    }
    return 0;
}

sub _lrGetLiveRoute {
    my ($cid, $client) = @_;
    return undef unless defined($cid) && length($cid);
    my $song = eval { $client->controller->playingSong };
    my $c = $song && $CANDIDATES{refaddr($song)};
    _passOn($c) if $c && defined $c->{song};
    return $LIVE_ROUTE{lc($cid)};
}

# Container the pipeline writes for this song; '' when LMS streams it by other means.
sub _lrPipelineFormat {
    my ($song) = @_;
    my $c = ($song && blessed($song)) ? $CANDIDATES{refaddr($song)} : undef;
    my $route = (ref($c) eq 'HASH' && defined($c->{song})) ? $c->{route} : undef;
    return (ref($route) eq 'HASH' && $route->{kind} eq 'hyper') ? $route->{format} : '';
}

sub _lrPruneDisconnected {
    my ($active_href) = @_;
    my %dead;
    for my $old_id (keys %LIVE_ROUTE) {
        if (!$active_href->{$old_id}) {
            delete $LIVE_ROUTE{$old_id};
            $dead{$old_id} = 1;
        }
    }
    for my $c (values %CANDIDATES) {
        my $cid = ($c && defined($c->{cid})) ? $c->{cid} : '';
        $dead{$cid} = 1 if $cid ne '' && !$active_href->{$cid};
    }
    for my $e (values %ROUTE_INDEX) {
        my $cid = ($e && defined($e->{cid})) ? $e->{cid} : '';
        $dead{$cid} = 1 if $cid ne '' && !$active_href->{$cid};
    }
    for my $cid (keys %dead) {
        _purgeClientCandidates($cid);
    }
    _sweepDeadCandidates();
}

sub _lrResetAll {
    %LIVE_ROUTE  = ();
    %CANDIDATES  = ();
    %ROUTE_INDEX = ();
}

sub _lrStats {
    return {
        live        => scalar(keys %LIVE_ROUTE),
        candidates  => scalar(keys %CANDIDATES),
        route_index => scalar(keys %ROUTE_INDEX),
        generation  => $GENERATION + 0,
    };
}

1;
