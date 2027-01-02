package Plugins::HiFiDSPCaps::GaplessJoin;

# Tells the pipeline which tracks come right before and after the one it is about to convert, so that tracks played one
# after the other have neither a hole nor a tick between them.
#
# A track that runs into the next one leaves its room decay to that one. The queue can still change while it plays, so
# each such conversion gets a ticket, a file named after its stream id: taken away here when something else is to follow,
# claimed by the pipeline when the end of the track is reached (scripts/hifi_pipeline/join_ticket.py).

use strict;
use warnings;

use Exporter qw(import);
use File::Basename qw(dirname);
use MIME::Base64 ();
use Scalar::Util qw(blessed refaddr weaken);

our @EXPORT = qw(_gjOptions _gjQueueChanged _gjLateStart _gjForgetClient _gjPassOn);

# refaddr($song) => { song => weak reference, next => url of the announced track, gain, start => seconds it was played from,
#                     sid, ticket => path, given => weak reference to the song that got its end }
my %RUNS_ON;

sub _get {
    my ($obj, $field) = @_;
    my $v = eval { $obj->$field() };
    return defined($v) ? "$v" : '';
}

sub _ticketDir {
    return $ENV{HIFI_TELEMETRY_DIR} || dirname($ENV{HIFI_PLAYER_CAPS} || '/mnt/hifi-dsp/player_caps.json');
}

sub _forget {
    my ($addr) = @_;
    my $run = delete $RUNS_ON{$addr} or return;
    unlink map { "$run->{ticket}$_" } '', '.off', '.claimed', '.done';
}

# A stopped queue cannot hand anything on. Disconnecting a slave must leave the master's ticket alone.
sub _gjForgetClient {
    my ($client) = @_;
    my $id = lc _get($client, 'id');
    return unless length $id;
    for my $addr (keys %RUNS_ON) {
        _forget($addr) if $RUNS_ON{$addr}{client} eq $id;
    }
}

# Another player goes on with this song, and so with what was agreed about its end.
sub _gjPassOn {
    my ($song, $client) = @_;
    my $run = $RUNS_ON{ refaddr($song) } or return;
    $run->{client} = lc _get($client, 'id');
}

# <base64url of the path>[:<start>-[<end>]]: the times are for a track of a CUE sheet, or for one played from $from seconds
# on. LMS expands brackets and dollar signs inside commands.
sub _token {
    my ($track, $from) = @_;
    my $url = _get($track, 'url');
    return '' unless $url =~ m{\A(file|tmp)://[^#]+(?:#(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?))?\z}i;
    my ($scheme, $start, $end) = (lc($1), $2, $3);
    my $path = $scheme eq 'file'
        ? eval { $track->path() }
        : eval { Slim::Player::Protocols::Volatile->pathFromFileURL($url) };
    return '' unless defined($path) && !ref($path) && $path =~ m{\A/};
    utf8::encode($path) if utf8::is_utf8($path);
    return '' unless -f $path;
    my $token = MIME::Base64::encode_base64($path, '');
    $token =~ tr{+/=}{-_}d;
    return $token unless $from || defined($end);
    return "$token:" . (($start || 0) + ($from || 0)) . '-' . ($end // '');
}

# LMS works out replay gain and transitions for the song it is about to stream; here it is asked in advance.
sub _asIfStreaming {
    my ($index, $code) = @_;
    no warnings qw(redefine once);
    local *Slim::Player::Source::streamingSongIndex = sub { $index };
    return $code->();
}

# The player applies the gain to whole streams, so tracks with different gains cannot share a decay.
sub _replayGain {
    my ($client, $index, $track) = @_;
    my $song = Plugins::HiFiDSPCaps::GaplessJoin::Upcoming->new($track);
    return sprintf('%.2f', _asIfStreaming($index, sub { Slim::Player::ReplayGain->fetchGainMode($client->master(), $song) }) || 0);
}

# A crossfade plays the start of the track at $index early, and with it the end of the one before.
sub _fadesInto {
    my ($client, $index) = @_;
    my $master = $client->master();
    my $prefs = Slim::Utils::Prefs::preferences('server')->client($master);
    return 0 unless $prefs->get('transitionType');
    return 1 unless $prefs->get('transitionSmart');
    return _asIfStreaming($index, sub {
        my $album = grep { Slim::Player::ReplayGain->trackAlbumMatch($master, $_) } -1, 1;
        return $album ? 0 : 1;
    });
}

# Same format and rate: then the pipeline also converts the second track, to the same output. $gain is what $song is
# played with.
sub _runsInto {
    my ($client, $song, $second, $gain) = @_;
    my $first = $song->currentTrack();
    for my $field (qw(content_type samplerate)) {
        my $v = _get($first, $field);
        return 0 unless length($v) && $v eq _get($second, $field);
    }
    my $index = $song->index() + 1;
    return (!_fadesInto($client, $index) && _replayGain($client, $index, $second) eq $gain) ? 1 : 0;
}

sub _nextTrack {
    my ($client, $song) = @_;
    my $index = $song->index();
    return undef unless defined($index) && !$song->isPlaylist();
    return undef if (Slim::Player::Playlist::repeat($client) || 0) == 1;
    return undef if $index + 1 >= Slim::Player::Playlist::count($client);
    my $track = Slim::Player::Playlist::track($client, $index + 1);
    return blessed($track) ? $track : undef;
}

# The song still in the player's queue behind this one. A skip or a stop empties that queue first, so a song found here
# is one that plays into the new song.
sub _runningInto {
    my ($client, $song) = @_;
    my $queue = $client->controller()->songqueue();
    return undef unless ref($queue) eq 'ARRAY' && @$queue == 2 && refaddr($queue->[0]) == refaddr($song);
    return $queue->[1];
}

# When the song that already got the end of $run is taken out just as it begins to sound, LMS still takes the one before
# for the playing one. That end has been heard then, and must not come again with $song. It begins 20 ms early.
sub _alreadyHeard {
    my ($client, $run, $song) = @_;
    return 0 unless exists($run->{given}) && !(defined($run->{given}) && refaddr($run->{given}) == refaddr($song));
    my ($elapsed, $duration) = map { my $what = $_; eval { $client->controller()->$what() } || 0 } qw(playingSongElapsed playingSongDuration);
    return ($duration > 0 && $elapsed >= $duration - 0.03) ? 1 : 0;
}

# After a seek to the last moments, or a very short track, the player may run dry until the next song is ready. A track
# that leaves its end to that song would then break off in the middle of a sound, so it plays all of it itself. However
# much is left of the song before, LMS holds two songs at most and asks for the next one when this one sounds.
sub _runsDry {
    my ($song, $start) = @_;
    my $duration = eval { $song->duration() } || 0;
    return ($duration > 0 && $duration - ($start || 0) < 1.5 - 1e-9) ? 1 : 0;
}

# How many bytes of decoded audio the player holds, of several in sync the one that holds least; 0 if it has not told yet.
# It asks for the next song when the last one is all in there, so that is the time until the next one has to be ready.
sub _playerBuffer {
    my ($client) = @_;
    my @status = grep { $_ } map { $Slim::Networking::Slimproto::status{$_} } $client->syncGroupActiveMembers();
    my ($least) = sort { $a <=> $b } grep { $_ } map { $_->{output_buffer_size} } @status;
    return $least || 0;
}

# Options for the conversion $sid of $song beginning at $start seconds.
sub _gjOptions {
    my ($client, $song, $start, $sid) = @_;
    return '' unless $client && blessed($client) && $song && blessed($song) && $sid =~ /\A[0-9a-f]{32}\z/;
    for my $addr (keys %RUNS_ON) {
        _forget($addr) unless defined $RUNS_ON{$addr}{song};
    }
    _forget(refaddr($song));

    my $options = '';
    eval {
        my ($track, $index) = ($song->currentTrack(), $song->index());
        # LMS supplies the seek offset within the track here, but passes an absolute file position to the decoder.
        $options .= " --cue-seek" if ($start || 0) > 0 && _get($track, 'url') =~ /#\d+(?:\.\d+)?-\d+(?:\.\d+)?\z/;
        my $gain = _replayGain($client, $index, $track);
        my $before = $start ? undef : _runningInto($client, $song);
        my $run = $before ? $RUNS_ON{ refaddr($before) } : undef;
        # If this track was only put here after the end of the one before had gone out, the player may give it another
        # gain, or fade it in over that end, which then needs no decay.
        if ($run && -e "$run->{ticket}.done" && !_alreadyHeard($client, $run, $song) && !_fadesInto($client, $index)
            && length(my $token = _token($before->currentTrack(), $run->{start}))) {
            weaken($run->{given} = $song);
            $options .= " --prev-track $token --prev-stream $run->{sid}";
            $options .= sprintf(' --prev-gain %.2f', $run->{gain} - $gain) if $run->{gain} ne $gain;
        }
        my $next = _runsDry($song, $start) ? undef : _nextTrack($client, $song);
        if ($next && length(_token($track)) && _runsInto($client, $song, $next, $gain) && length(my $token = _token($next))) {
            my $ticket = _ticketDir() . "/join_$sid";
            if (open(my $fh, '>', $ticket)) {
                close($fh);
                $options .= " --next-track $token --join-ticket $sid --player-buffer " . _playerBuffer($client);
                my $new = $RUNS_ON{ refaddr($song) } =
                    { song => $song, client => lc(_get($client, 'id')), next => _get($next, 'url'), gain => $gain,
                      start => $start, sid => $sid, ticket => $ticket };
                weaken($new->{song});
            }
        }
        1;
    } or return '';
    return $options;
}

# The queue, the repeat mode or the way of playing it has changed: does the announced track still follow the one being sent to the player?
sub _gjQueueChanged {
    my ($client) = @_;
    eval {
        my $queue = $client->controller()->songqueue();
        my $song = ref($queue) eq 'ARRAY' ? $queue->[0] : undef;
        my $run = $song ? $RUNS_ON{ refaddr($song) } : undef;
        if ($run) {
            my $next = _nextTrack($client, $song);
            my $still = $next && _get($next, 'url') eq $run->{next} && _runsInto($client, $song, $next, $run->{gain});
            my ($on, $off) = ($run->{ticket}, "$run->{ticket}.off");
            # Whichever comes first counts: this, or the pipeline claiming the ticket.
            $still ? (-e $off && rename($off, $on)) : (-e $on && rename($on, $off));
        }
        1;
    };
    return;
}

# Players in sync are started together, and each reports it. When the next song is in the queue by then, LMS takes that
# for its start, although it is not even being sent yet, and forgets the song that has just begun; nobody would play its
# end. LMS itself ignores such reports, but only while there is a single song in the queue.
sub _gjLateStart {
    my ($controller) = @_;
    return eval {
        my $queue = $controller->songqueue();
        scalar($controller->activePlayers()) > 1 && ref($queue) eq 'ARRAY' && @$queue == 2
            && $queue->[0]->status() == Slim::Player::Song::STATUS_READY()
            && $queue->[1]->status() == Slim::Player::Song::STATUS_PLAYING();
    } ? 1 : 0;
}

# What LMS needs to know of a song that has not begun yet.
package Plugins::HiFiDSPCaps::GaplessJoin::Upcoming;

sub new { my ($class, $track) = @_; return bless { track => $track }, $class }
sub currentTrack { return $_[0]{track} }
sub currentTrackHandler { return Slim::Player::ProtocolHandlers->handlerForURL($_[0]{track}->url()) }

1;
