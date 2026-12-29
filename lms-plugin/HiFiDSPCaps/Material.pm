package Plugins::HiFiDSPCaps::Material;

# What the Material skin shows of this plug-in: the DSP button of the toolbar, the menu entry, and two album shelves.

use strict;
use warnings;
use Encode ();
use Slim::Utils::PluginManager;

my $SKIN = 'Plugins::MaterialSkin::Plugin';
# The skin takes the name of an action from the page's language, or else from "title".
my $ZH = "DSP \x{63A7}\x{5236}\x{53F0}";

sub register {
    my ($panel) = @_;
    return unless Slim::Utils::PluginManager->isEnabled($SKIN);
    # Each of these came with a later version of the skin than the one before.
    if ($SKIN->can('registerHomeExtra')) {
        $SKIN->registerHomeExtra('hifi_dsd', {
            title   => 'PLUGIN_HIFIDSPCAPS_DSD_HOME',
            icon    => 'album',
            handler => sub { _homeExtraAlbums('dsd', @_); },
        });
        $SKIN->registerHomeExtra('hifi_hires', {
            title   => 'PLUGIN_HIFIDSPCAPS_HIRES_HOME',
            icon    => 'high_quality',
            handler => sub { _homeExtraAlbums('hires', @_); },
        });
    }
    if (my $add = $SKIN->can('registerCustomAction')) {
        $add->('system', {
            title         => 'DSP Console',
            'title-zh-CN' => $ZH,
            icon          => 'tune',
            iframe        => "$panel?embed=1&mac=\$ID",
            toolbar       => { title => "DSP Console \x{00B7} \$NAME", 'title-zh-CN' => "$ZH \x{00B7} \$NAME" },
        });
    }
    if (my $add = $SKIN->can('registerPluginJS')) {
        # Browsers keep a script for a week, unless its address changes.
        my $version = (Slim::Utils::PluginManager->dataForPlugin('Plugins::HiFiDSPCaps::Plugin') || {})->{version} // '';
        $add->("plugins/HiFiDSPCaps/html/dsp-button.js?panel=$panel&v=$version");
    }
    return;
}

sub _homeExtraAlbums {
    my ($kind, $client, $cb, $args) = @_;
    my $qty = ($args && $args->{quantity} && $args->{quantity} > 0) ? int($args->{quantity}) : 20;
    my $found = 0;
    my @items;
    eval {
        require Slim::Schema;
        my $dbh = Slim::Schema->dbh;
        my $sql = ($kind eq 'dsd')
            ? q{
                SELECT a.id, a.title, a.artwork, COALESCE(c.name, ''), MAX(t.samplerate)
                FROM albums a
                JOIN tracks t ON t.album = a.id
                LEFT JOIN contributors c ON a.contributor = c.id
                WHERE t.content_type IN ('dsf', 'dff')
                GROUP BY a.id
                ORDER BY MAX(t.samplerate) DESC, a.id DESC
                LIMIT ?
            }
            : q{
                SELECT a.id, a.title, a.artwork, COALESCE(c.name, ''), MAX(t.samplerate), MAX(t.samplesize)
                FROM albums a
                JOIN tracks t ON t.album = a.id
                LEFT JOIN contributors c ON a.contributor = c.id
                WHERE t.content_type NOT IN ('dsf', 'dff')
                  AND (t.samplerate >= 88200 OR t.samplesize >= 24)
                GROUP BY a.id
                ORDER BY MAX(t.samplerate) DESC, a.id DESC
                LIMIT ?
            };
        my $sth = $dbh->prepare($sql);
        $sth->execute($qty + 1);    # the skin offers "More" when it hears of more than it asked for
        while (my @r = $sth->fetchrow_array) {
            next if ++$found > $qty;
            my ($aid, $title, $artwork, $artist, $sr, $bits) = @r;
            next unless defined $aid && defined $title;
            $title  = Encode::decode('utf8', $title)  if !Encode::is_utf8($title);
            $artist = Encode::decode('utf8', $artist) if defined $artist && !Encode::is_utf8($artist);
            my $badge = '';
            if ($kind eq 'dsd') {
                if (($sr || 0) >= 22579200) { $badge = 'DSD512'; }
                elsif (($sr || 0) >= 11289600) { $badge = 'DSD256'; }
                elsif (($sr || 0) >= 5644800) { $badge = 'DSD128'; }
                else { $badge = 'DSD64'; }
            } else {
                my $khz = ($sr || 0) >= 1000 ? sprintf('%.1f kHz', $sr / 1000.0) : '';
                $khz =~ s/\.0 kHz/ kHz/;
                $badge = ($bits && $khz) ? "${bits}bit / ${khz}" : ($khz || 'Hi-Res');
            }
            my $sub = ($artist && length($artist)) ? "$artist \x{00B7} $badge" : $badge;
            my $icon = ($artwork && length($artwork)) ? "music/$artwork/cover" : 'html/images/albums.png';
            push @items, {
                text => "$title\n$sub",
                icon => $icon,
                type => 'playlist',
                actions => {
                    go   => { cmd => ['browselibrary', 'items'], params => { mode => 'tracks', album_id => $aid, menu => 1 } },
                    play => { cmd => ['playlistcontrol'], params => { cmd => 'load', album_id => $aid } },
                    add  => { cmd => ['playlistcontrol'], params => { cmd => 'add',  album_id => $aid } },
                },
            };
        }
    };
    $cb->({
        count     => $found,
        item_loop => \@items,
    });
}

1;
