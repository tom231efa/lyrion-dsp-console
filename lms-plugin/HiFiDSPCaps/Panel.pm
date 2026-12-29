package Plugins::HiFiDSPCaps::Panel;

# Runs the control panel of the published package and passes the browser's requests on to it. The panel listens on this
# machine only; everybody reaches it through the address and the sign-in of LMS.

use strict;
use warnings;
use Encode ();
use Exporter qw(import);
use File::Spec::Functions qw(catfile);
use JSON::PP ();
use Proc::Background;
use Slim::Networking::SimpleAsyncHTTP;
use Slim::Utils::Log;
use Slim::Utils::Network;
use Slim::Utils::OSDetect;
use Slim::Utils::Prefs;
use Slim::Utils::Strings qw(string);
use Slim::Utils::Timers;
use Slim::Web::HTTP;
use Slim::Web::Pages;

use Plugins::HiFiDSPCaps::Host;

our @EXPORT = qw(panelStart panelStop panelUrl panelRunning);

use constant CHECK_SEC => 10;
use constant REQUEST_SEC => 200;    # the import of a room is tried at ten sample rates, 15 seconds each at most
my $PREFIX = 'plugins/HiFiDSPCaps/panel';
my @PASSED_ON = qw(Accept Content-Type Origin Referer Sec-Fetch-Site X-Forwarded-Proto X-Filename X-Angle-Deg);
my @PASSED_BACK = qw(Cache-Control Content-Type ETag Last-Modified);

my ($process, $panel, @starts);

sub panelUrl { return hostBundled() ? "/$PREFIX/" : '/dsp/' }

sub panelRunning { return $process && $process->alive ? 1 : 0 }

sub panelStart {
    return unless hostBundled() && !hostProblem();
    Slim::Web::Pages->addRawFunction(qr{^/$PREFIX(?:/|$)}, \&_handle);
    _launch();
    Slim::Utils::Timers::setTimer(__PACKAGE__, time() + CHECK_SEC, \&_check);
    return;
}

sub panelStop {
    Slim::Utils::Timers::killTimers(__PACKAGE__, \&_check);
    $process->die if panelRunning();
    $process = undef;
    return;
}

sub _launch {
    my $app = hostApp();
    $panel = undef;
    unlink catfile(hostRun(), 'panel.json');
    my $file = catfile(Slim::Utils::OSDetect::dirsFor('log'), 'hifi-dsp-panel.log');
    # The shell only redirects: older versions of this module cannot, and LMS has closed its own output. With -p it stays
    # the user that LMS has changed to.
    $process = Proc::Background->new({ die_upon_destroy => 1 }, '/bin/sh', '-pc', 'exec "$@" >"$0" 2>&1 </dev/null', $file,
        catfile($app, 'python', 'bin', 'python3'), '-I', catfile($app, 'web', 'dsp_panel.py'));
    push @starts, time();
    logger('plugin.hifidspcaps')->error("The control panel did not start; see $file") unless panelRunning();
    return;
}

sub _check {
    if (!panelRunning()) {
        # It may fail for good, for example without memory. Then it is tried again every ten minutes only.
        @starts = grep { $_ > time() - 600 } @starts;
        if (@starts < 5) {
            logger('plugin.hifidspcaps')->warn('The control panel has ended and is started again');
            _launch();
        }
    }
    Slim::Utils::Timers::setTimer(__PACKAGE__, time() + CHECK_SEC, \&_check);
    return;
}

# Where the panel listens, and the key that it asks for.
sub _panel {
    return $panel if $panel;
    open my $fh, '<', catfile(hostRun(), 'panel.json') or return;
    my $doc = eval { JSON::PP->new->utf8->decode(do { local $/; <$fh> }) };
    close $fh;
    return unless ref $doc eq 'HASH' && $process && ($doc->{pid} // 0) == $process->pid;
    return $panel = $doc;
}

sub _starting {
    my ($client, $response) = @_;
    $response->header('Retry-After' => 2);
    return _reply($client, $response, 503, 'text/plain; charset=utf-8', Encode::encode_utf8(string('PLUGIN_HIFIDSPCAPS_STARTING')));
}

sub _reply {
    my ($client, $response, $code, $type, $body, $length) = @_;
    return unless $client->connected;
    $response->code($code);
    $response->content_type($type) if $type;
    $response->content_length($length // length $body);
    Slim::Web::HTTP::addHTTPResponse($client, $response, \$body);
    return;
}

# LMS keeps its settings from visitors outside the local network unless there is a password. It does not ask that here.
sub _outsider {
    my ($client) = @_;
    my $prefs = preferences('server');
    return if !$prefs->get('protectSettings') || $prefs->get('authorize');
    my $from = $Slim::Web::HTTP::peeraddr{$client};
    return !Slim::Utils::Network::ip_is_host($from)
        && (Slim::Utils::Network::ip_is_gateway($from) || Slim::Utils::Network::ip_on_different_network($from));
}

sub _handle {
    my ($client, $response) = @_;
    my $request = $response->request;
    my $uri = $request->uri;
    my ($path) = $uri->path =~ m{^/\Q$PREFIX\E(.*)}s;
    if (_outsider($client) && $path ne '/api/live') {
        return _reply($client, $response, 403, 'text/plain; charset=utf-8', Encode::encode_utf8(string('PLUGIN_HIFIDSPCAPS_OUTSIDE')));
    }
    if ($path eq '') {
        $response->header(Location => 'panel/' . (defined $uri->query ? '?' . $uri->query : ''));
        return _reply($client, $response, 302, undef, '');
    }
    my $to = panelRunning() && _panel();
    if (!$to) {
        $response->header(Refresh => 2) if $request->method eq 'GET' && $path eq '/';
        return _starting($client, $response);
    }

    my $done = sub {
        my ($http) = @_;
        $response->header($_ => $http->headers->header($_)) for grep { defined $http->headers->header($_) } @PASSED_BACK;
        # LMS drops the text of an answer that reports an error, so the panel sends its status beside it.
        return _reply($client, $response, $http->headers->header('X-Panel-Status') || 200, undef, $http->content,
            $request->method eq 'HEAD' ? $http->headers->content_length : undef);
    };
    my $failed = sub {
        $panel = undef;
        return _starting($client, $response);
    };
    # LMS gives a browser 75 seconds, which is not enough for an import. It sets the time anew with the answer.
    Slim::Utils::Timers::killTimers($client, \&Slim::Web::HTTP::closeHTTPSocket);
    my @headers = map { defined $request->header($_) ? ($_ => scalar $request->header($_)) : () } @PASSED_ON;
    push @headers, 'X-Panel-Host' => scalar($request->header('Host')) // '', 'X-Panel-Key' => $to->{key};
    my $http = Slim::Networking::SimpleAsyncHTTP->new($done, $failed, { timeout => REQUEST_SEC, maxRedirect => 0 });
    my $url = "http://127.0.0.1:$to->{port}$path" . (defined $uri->query ? '?' . $uri->query : '');
    my $method = $request->method;
    if ($method eq 'POST') { $http->post($url, @headers, $request->content) }
    elsif ($method eq 'HEAD') { $http->head($url, @headers) }
    else { $http->get($url, @headers) }
    return;
}

1;
