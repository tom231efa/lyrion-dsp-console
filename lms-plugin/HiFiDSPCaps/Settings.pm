package Plugins::HiFiDSPCaps::Settings;

# The page behind "Settings" in the list of plug-ins: whether everything runs, the way to the console, and the folders.

use strict;
use warnings;

use base qw(Slim::Web::Settings);

use Plugins::HiFiDSPCaps::Host;
use Plugins::HiFiDSPCaps::Panel;
use Slim::Utils::Strings;

sub name { return Slim::Web::HTTP::CSRF->protectName('PLUGIN_HIFIDSPCAPS') }

sub page { return Slim::Web::HTTP::CSRF->protectURI('plugins/HiFiDSPCaps/settings/basic.html') }

sub handler {
    my ($class, $client, $params) = @_;
    my @state = hostProblem() ? hostProblem() : hostBundled() && !panelRunning() ? 'PLUGIN_HIFIDSPCAPS_STOPPED' : 'PLUGIN_HIFIDSPCAPS_READY';
    $params->{engineState} = Slim::Utils::Strings::string(@state);
    $params->{console} = panelUrl() unless hostProblem();
    $params->{folders} = [hostProblem() ? () : (hostData(), hostCache())];
    return $class->SUPER::handler($client, $params);
}

1;
