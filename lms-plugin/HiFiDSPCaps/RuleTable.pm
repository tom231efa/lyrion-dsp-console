package Plugins::HiFiDSPCaps::RuleTable;

# The conversion rules of the plug-in. They stay out of the tables of LMS, which go on serving streams, downloads and
# the settings page as if the plug-in were not there, and are put before those of LMS only while LMS picks one for a file
# that a player plays.

use strict;
use warnings;
use Digest::SHA ();
use File::Basename qw(dirname);
use File::Spec;

my ($file, $inputs, $ours, $taken);
our $outside;    # the tables of LMS and its look at the settings, while ours are in front

# {kind => [[command, capabilities], ...]}. LMS names further rules of a kind with "-1", "-2" and so on.
sub _kinds {
    my ($commands, $caps) = @_;
    my %kinds;
    for my $name (keys %$commands) {
        my ($kind, $number) = $name =~ /\A(.+?)(?:-(\d+))?\z/s;
        $kinds{$kind}[$number // 0] = [$commands->{$name}, $caps->{$name}];
    }
    return \%kinds;
}

sub _name {
    my ($kind, $number) = @_;
    return $number ? "$kind-$number" : $kind;
}

# What LMS reads, in fresh tables.
sub _load {
    local %Slim::Player::TranscodingHelper::commandTable;
    local %Slim::Player::TranscodingHelper::capabilities;
    Slim::Player::TranscodingHelper::loadConversionTables();
    return ({%Slim::Player::TranscodingHelper::commandTable}, {%Slim::Player::TranscodingHelper::capabilities});
}

# The rules in our file alone.
sub _read {
    no warnings qw(redefine once);
    local *Slim::Utils::OSDetect::dirsFor = sub { return };
    local *Slim::Utils::PluginManager::dirsFor = sub { return dirname($file) };
    return _kinds(_load());
}

# The rules in the files that LMS reads before ours, and in ours if asked for. It lists the files in the opposite order.
sub _readUpTo {
    my ($own) = @_;
    my $at;
    no warnings 'redefine';
    local *Slim::Player::TranscodingHelper::catdir = sub {
        my $path = File::Spec->catdir(@_);
        my $here = $path eq File::Spec->canonpath($file);
        $at ||= $here;
        return ($here ? $own : $at) ? $path : '';
    };
    return (_load())[0];
}

# An installation in /opt has its rules in a file that LMS reads as well, once, when it starts. They leave its tables here,
# before any plug-in copies or sorts these. Another plug-in can have the same rules, so what counts is the names that LMS
# gave to ours.
sub takeOut {
    ($file) = @_;
    return if $taken++;
    my ($before, $with) = eval { (_readUpTo(0), _readUpTo(1)) } or return;
    my ($commands, $caps) = (\%Slim::Player::TranscodingHelper::commandTable, \%Slim::Player::TranscodingHelper::capabilities);
    my $all = _kinds($commands, $caps);
    my $own = _kinds({map { $_ => $with->{$_} } grep { !exists $before->{$_} } keys %$with}, {});
    for my $kind (keys %$own) {
        my $left = $all->{$kind} or next;
        delete @$_{map { _name($kind, $_) } 0 .. $#$left} for $commands, $caps;
        for my $i (reverse 0 .. $#{$own->{$kind}}) {
            my $rule = $own->{$kind}[$i] or next;
            splice @$left, $i, 1 if $left->[$i] && $left->[$i][0] eq $rule->[0];
        }
        for my $i (grep { $left->[$_] } 0 .. $#$left) {
            ($commands->{_name($kind, $i)}, $caps->{_name($kind, $i)}) = @{$left->[$i]};
        }
    }
    return;
}

# There are none before the panel ran for the first time.
sub haveOurs { return $ours && %$ours ? 1 : 0 }

# Runs the code with our rules before those of LMS.
sub withOurs {
    my $code = shift;
    local $outside = $outside || [\%Slim::Player::TranscodingHelper::commandTable, \%Slim::Player::TranscodingHelper::capabilities,
        \&Slim::Player::TranscodingHelper::enabledFormat];
    my $theirs = _kinds(@$outside[0, 1]);
    my (%commands, %caps, %theirName);
    for my $kind (keys %{{%$theirs, %$ours}}) {
        my $first = @{$ours->{$kind} || []};
        my @rules = (@{$ours->{$kind} || []}, @{$theirs->{$kind} || []});
        for my $i (grep { $rules[$_] } 0 .. $#rules) {
            my $name = _name($kind, $i);
            ($commands{$name}, $caps{$name}) = @{$rules[$i]};
            $theirName{$name} = _name($kind, $i - $first) if $i >= $first;
        }
    }
    local %Slim::Player::TranscodingHelper::commandTable = %commands;
    local %Slim::Player::TranscodingHelper::capabilities = %caps;
    # The settings of LMS switch off its rules by the names that they have there. They do not know ours.
    my $enabled = $outside->[2];
    no warnings 'redefine';
    local *Slim::Player::TranscodingHelper::enabledFormat = sub {
        my ($name) = @_;
        return exists $commands{$name} && !exists $theirName{$name} ? 1 : $enabled->($theirName{$name} // $name);
    };
    return $code->(@_);
}

# Runs the code with the tables of LMS alone, also if it is asked for something else while it looks at a file.
sub withoutOurs {
    my $code = shift;
    return $code->(@_) unless $outside;
    no warnings 'redefine';
    local *Slim::Player::TranscodingHelper::commandTable = $outside->[0];
    local *Slim::Player::TranscodingHelper::capabilities = $outside->[1];
    local *Slim::Player::TranscodingHelper::enabledFormat = $outside->[2];
    local $outside;
    return $code->(@_);
}

sub _digest {
    return unless -f $file;
    open my $fh, '<:raw', $file or return;
    return Digest::SHA->new(256)->addfile($fh)->hexdigest;
}

sub _reload {
    my ($expected) = @_;
    return unless $expected =~ /\A[0-9a-f]{64}\z/ && (_digest() // '') eq $expected;
    my $rules = _read();
    return unless (_digest() // '') eq $expected;
    # LMS can silently stop reading mid-file. Every output must cover all lossless inputs.
    my %pipeline = map { $_ => $rules->{$_}[0] } grep { $rules->{$_}[0][0] =~ /\A\[hifi-pipeline\](?:\s|\z)/ } keys %$rules;
    return unless %pipeline;
    my %outputs = map { ("$_-*-*", 1) } qw(wav flc pcm mp3);
    for (keys %pipeline) {
        $outputs{$1} = 1 if /\A\w+-(dsf-\*-[^-]+)\z/;
    }
    for my $in (keys %$inputs) {
        for my $out (keys %outputs) {
            my ($command, $caps) = @{$pipeline{"$in-$out"} || return};
            return unless $command =~ / --file \$FILE\$ \$START\$ \$END\$(?: |\z)/ && $caps->{F} && $caps->{T} && $caps->{U};
        }
    }
    # The panel puts these last to suppress the competing rules of LMS.
    return if grep { ($rules->{$_}[0][0] // '') ne '[disabled]' } qw(flc-aif-*-* flc-flc-transcode-* aif-aif-*-* alc-alc-*-*);
    $ours = $rules;
    return $expected;
}

sub _dispatch {
    my ($request) = @_;
    my $arg = $request->getParam('_action') // '';
    if ($arg eq 'probe') {
        $request->addResult('supported', $ours ? 1 : 0);
    } elsif ($ours) {
        my $digest = eval { _reload($arg) };
        $request->addResult('sha256', $digest // '');
    }
    $request->setStatusDone();
}

# LMS has read its rules by now.
sub init {
    ($file, $inputs) = @_;
    $ours = eval { _read() };
    Slim::Control::Request::addDispatch(['hifidsp', 'rules', '_action'], [0, 0, 0, \&_dispatch]);
}

sub shutdown {
    $ours = undef;
}

1;
