package Plugins::HiFiDSPCaps::Host;

# Where the programs and files of this installation are. The published package brings its programs along in app/ and
# keeps its files in the folders of LMS. Without app/, the programs and files are those of an
# installation in /opt, which is meant for development.

use strict;
use warnings;
use Exporter qw(import);
use Fcntl qw(:mode);
use File::Basename qw(dirname);
use File::Path qw(make_path);
use File::Spec::Functions qw(catdir catfile);
use JSON::PP ();
use POSIX qw(ceil);
use Slim::Utils::Log;
use Slim::Utils::Misc;
use Slim::Utils::Prefs;

our @EXPORT = qw(hostInit hostBundled hostProblem hostApp hostData hostCache hostRun hostRulesFile hostWriteState hostLibraryScanned);

my $json = JSON::PP->new->canonical->utf8;
my ($app, $run, $data, $cache, @problem);
my $scanned;    # when LMS last finished a scan of its library

our ($MEMORY, $PROC) = ('/dev/shm', '/proc');
# What the programs of the package need of a processor (x86-64-v3), by the names in /proc/cpuinfo.
my @NEEDED = qw(avx avx2 bmi1 bmi2 f16c fma abm movbe);
# How many times faster than playback the default preset has to run. The most demanding preset takes twice as long.
my $NEEDED_SPEED = 3;
my @SPEED_TEST = (qw(--benchmark --in-rate 44100 --ratio 16 --taps 16777216 --window wta --shaper auto --beta 22.0),
    qw(--headroom -4.5 --out-bits 24 --cache-dir));

sub hostBundled   { return defined $app }
sub hostProblem   { return wantarray ? @problem : $problem[0] } # name of the text, then what to fill in
sub hostApp       { return $app }
sub hostData      { return $data }
sub hostCache     { return $cache }
sub hostRun       { return $run }
sub hostRulesFile { return $app ? catfile($data, 'configs', 'custom-convert.conf') : '/etc/squeezeboxserver/custom-convert.conf' }

sub _lines {
    my ($file) = @_;
    open my $fh, '<', $file or return;
    return <$fh>;
}

# The processor time that the control groups leave of so many cores: that of this process, and each above it, can have a limit.
sub _time {
    my ($time) = @_;
    my (%mount, %files);
    @files{'', 'cpu'} = (['cpu.max'], ['cpu.cfs_quota_us', 'cpu.cfs_period_us']);    # version 2, and the older one
    for (_lines("$PROC/self/mountinfo")) {
        my ($part, $at, $type, $options) = /^\d+ \d+ \S+ (\S+) (\S+) .* - (cgroup2?) \S+ (\S+)/ or next;
        $mount{$type eq 'cgroup' ? 'cpu' : ''} //= [$part, $at] if $type eq 'cgroup2' || $options =~ /(?:^|,)cpu(?:,|$)/;
    }
    for (_lines("$PROC/self/cgroup")) {
        my ($kinds, $path) = m{^\d+:([^:]*):(/.*)} or next;
        my $kind = $kinds =~ /(?:^|,)cpu(?:,|$)/ ? 'cpu' : $kinds eq '' ? '' : next;
        my ($part, $at) = @{$mount{$kind} || next};
        $path =~ s{^\Q$part\E(?=/|$)}{} if $part ne '/';    # a container may see its own part only
        my @folders = grep { length } split m{/}, $path;
        next if grep { $_ eq '..' } @folders;
        for my $depth (0 .. @folders) {
            my $dir = join '/', $at, @folders[0 .. $depth - 1];
            my ($quota, $period) = join('', map { _lines("$dir/$_") } @{$files{$kind}}) =~ /^(\d+)\s+(\d+)/ or next;
            $time = $quota / $period if $quota && $period && $quota / $period < $time;
        }
    }
    return $time;
}

# The abilities of the processor, its name, how many of its cores LMS may use, and the processor time that it gets of them:
# a container often gets a part only.
sub _cpu {
    my (%flags, %cores, %allowed, $name);
    for (_lines("$PROC/self/status")) {
        next unless /^Cpus_allowed_list:\s*(\S+)/;
        for my $part (split /,/, $1) {
            my ($from, $to) = split /-/, $part;
            $allowed{$_} = 1 for $from .. ($to // $from);
        }
    }
    my ($cpu, $package) = (0, 0);
    my @cpuinfo = _lines("$PROC/cpuinfo");
    # An LXC container shows its own cores only, counted from 0, beside a list with the numbers of the host.
    my %shown = map { /^processor\s*:\s*(\d+)/ ? ($1 => 1) : () } @cpuinfo;
    %allowed = () if grep { !$shown{$_} } keys %allowed;
    for (@cpuinfo) {
        if (/^processor\s*:\s*(\d+)/)       { $cpu = $1 }
        elsif (/^flags\s*:\s*(.*)/)          { %flags = map { $_ => 1 } split ' ', $1 unless %flags }
        elsif (/^model name\s*:\s*(.*)/)   { $name //= $1 }
        elsif (/^physical id\s*:\s*(\d+)/)  { $package = $1 }
        elsif (/^core id\s*:\s*(\d+)/)      { $cores{"$package:$1"} = 1 if !%allowed || $allowed{$cpu} }
    }
    my $count = keys(%cores) || keys(%allowed) || keys(%shown) || 1;
    my $time = _time($count);
    return (\%flags, $name // '', ceil($time), sprintf('%.3f', $time));
}

# Whether the default preset runs fast enough here. Takes a second or two when the engine or the processor is new; a
# good result is kept, a bad one is measured again at the next start, as the machine may only have been busy.
sub _fastEnough {
    my ($engine, @of) = @_;
    my $file = catfile($cache, 'speed.json');
    my $of = join '|', (stat $engine)[7, 9], @of;
    my $known = eval { $json->decode(join '', _lines($file)) };
    return 1 if ref $known eq 'HASH' && ($known->{of} // '') eq $of;

    my $test = join ' ', map { quotemeta } $engine, @SPEED_TEST, $cache;
    my $speed = 0;
    for (1, 2) {
        my $said = `if command -v timeout >/dev/null; then timeout 15 $test; else $test; fi 2>/dev/null` // '';
        my ($now) = $said =~ /"steady_realtime_factor":\s*([\d.]+)/ or last;
        $speed = $now if $now > $speed;
        last if $speed >= $NEEDED_SPEED;
    }
    if ($speed < $NEEDED_SPEED) {
        @problem = ('PLUGIN_HIFIDSPCAPS_TOO_SLOW', $NEEDED_SPEED, $speed < 1 ? '< 1' : sprintf('%.1f', $speed));
        return 0;
    }
    if (open my $fh, '>', $file) {
        print {$fh} $json->encode({ of => $of, speed => $speed });
        close $fh;
    }
    return 1;
}

sub _ownFolder {
    my ($dir) = @_;
    make_path($dir, { mode => 0755, error => \my $err });
    return -d $dir && -w $dir;
}

# State that changes while music plays stays in memory, so that it does not keep a disk awake. The folder is shared by
# all users of the machine: a name that somebody else already took is not used.
sub _runFolder {
    if (-d $MEMORY && -w _) {
        my $dir = "$MEMORY/hifi-dsp-$<";
        mkdir $dir, 0700;
        my @st = lstat $dir;
        return $dir if @st && S_ISDIR($st[2]) && $st[4] == $< && !($st[2] & 022);
    }
    my $dir = catdir($cache, 'run');
    return _ownFolder($dir) && chmod(0700, $dir) ? $dir : undef;
}

sub hostInit {
    my ($plugin_dir) = @_;
    ($app, $run, $data, $cache, @problem) = (undef, '/mnt/hifi-dsp', '/opt/hifi-dsp', '/var/cache/hyper-sinc');
    $run = $ENV{HIFI_TELEMETRY_DIR} || dirname($ENV{HIFI_PLAYER_CAPS}) if $ENV{HIFI_TELEMETRY_DIR} || $ENV{HIFI_PLAYER_CAPS};
    my $own = catdir($plugin_dir, 'app');
    return 1 unless -d $own;

    $app = $own;
    my ($flags, $cpu, $cores, $time) = _cpu();
    if ($^O ne 'linux' || grep { !$flags->{$_} } @NEEDED) {
        @problem = ('PLUGIN_HIFIDSPCAPS_NEEDS_X86');
        return 0;
    }
    $cache = catdir(preferences('server')->get('cachedir') || Slim::Utils::Prefs::dir(), 'hifi-dsp');
    $data = catdir(Slim::Utils::Prefs::dir(), 'hifi-dsp');
    $run = _ownFolder($cache) && _runFolder();
    if (!$run || grep { !_ownFolder(catdir($data, $_)) } qw(configs filters)) {
        @problem = ('PLUGIN_HIFIDSPCAPS_NO_FOLDER');
        return 0;
    }
    my $bin = catdir($app, 'bin');
    my $flac = Slim::Utils::Misc::findbin('flac') || '';
    if (system(quotemeta(catfile($bin, 'hyper-sinc')) . ' --help >/dev/null 2>&1') != 0) {
        @problem = ('PLUGIN_HIFIDSPCAPS_CANNOT_RUN');
        return 0;
    }

    # Everything that LMS starts inherits these: the pipeline of each track and the panel.
    my %env = (
        HIFI_DSP_APP     => $app,
        HIFI_DSP_BIN     => $bin,
        HIFI_DSP_LIB     => catdir($app, 'lib'),
        HIFI_DSP_SCRIPTS => catdir($app, 'scripts'),
        HIFI_DSP_DATA    => $data,
        HIFI_DSP_CACHE   => $cache,
        HIFI_DSP_RUN     => $run,
        HIFI_DSP_RULES   => hostRulesFile(),
        HIFI_DSP_SOX     => catfile($bin, 'sox-dsd'),
        HIFI_DSP_PATH    => join(':', $bin, map { dirname($_) } grep { length } $flac),
        HIFI_PROFILES_FILE => catfile($data, 'configs', 'profiles.json'),
        HIFI_PLAYER_CAPS => catfile($run, 'player_caps.json'),
        OMP_WAIT_POLICY  => 'PASSIVE',
        OMP_NUM_THREADS  => $cores > 12 ? 12 : $cores,
    );
    for my $name (keys %env) {
        $ENV{$name} = $env{$name} if $name =~ /^HIFI_/ || !defined $ENV{$name};
    }
    # Not bound to cores: several programs work on a track at the same time, and each of them would take the same first cores.
    delete @ENV{grep { /^(?:OMP_PROC_BIND|OMP_PLACES|GOMP_CPU_AFFINITY)/ } keys %ENV};    # OMP_PROC_BIND_ALL as well
    return _fastEnough(catfile($bin, 'hyper-sinc'), $cpu, $time, $ENV{OMP_NUM_THREADS});
}

# The panel does not ask LMS for these: it could not do so while LMS starts, or without the password.
sub hostWriteState {
    return unless defined $run && -d $run;
    my $prefs = preferences('server');
    my ($dirs, $not) = map { ref $_ eq 'ARRAY' ? $_ : [] } $prefs->get('mediadirs'), $prefs->get('ignoreInAudioScan');
    my %ignored = map { $_ => 1 } grep { defined } @$not;
    my %state = (
        language   => $prefs->get('language') || 'EN',
        http_port  => int($prefs->get('httpport') || 9000),
        $main::httpaddr ? (http_addr => $main::httpaddr) : (),
        music_dirs => [grep { defined && m{^/} && !$ignored{$_} } @$dirs],
        defined $scanned ? (library_scanned => $scanned) : (),
        $prefs->get('authorize') ? (username => $prefs->get('username') // '', password => $prefs->get('password') // '') : (),
    );
    my $file = catfile($run, 'server.json');
    my $tmp = "$file.tmp.$$";
    unlink $tmp;
    my $old = umask 0077;
    my $ok = sysopen(my $fh, $tmp, Fcntl::O_WRONLY() | Fcntl::O_CREAT() | Fcntl::O_EXCL());
    umask $old;
    $ok &&= print {$fh} $json->encode(\%state);
    $ok = close($fh) && $ok if $fh;
    return if $ok && rename $tmp, $file;
    logger('plugin.hifidspcaps')->warn("Cannot write $file: $!");
    unlink $tmp;
    return;
}

# The panel then measures the new music.
sub hostLibraryScanned {
    $scanned = time;
    return hostWriteState();
}

1;
