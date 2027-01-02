#!/usr/bin/env python3
"""The plug-in as a package of its own: its folders and programs, its rules, and the panel behind the address of LMS.

    python3 -m unittest tests.test_plugin_package
"""

import asyncio
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from xml.etree import ElementTree
import zipfile

from tests.test_effect_schema import REPO, run_perl
from tests.test_rule_table import PERL_PLUGIN
from hifi_pipeline import filter_styles, modulators

try:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from dsp_app import api, constants, lufs_api, lufs_schedule, managed
except ImportError:
    managed = None

HOST = PERL_PLUGIN + r"""
use Plugins::HiFiDSPCaps::Host;
my $in = decode_json(do { local $/; <STDIN> });
%PREFS = %{$in->{prefs}};
$main::httpaddr = delete $PREFS{addr};
($Plugins::HiFiDSPCaps::Host::MEMORY, $Plugins::HiFiDSPCaps::Host::PROC) = map { "$in->{box}/$_" } qw(memory proc);
{ no warnings 'once'; *Slim::Utils::Misc::findbin = sub { $in->{found}{$_[0]} }; }
%ENV = (%ENV, %{$in->{env}});
my $ok = hostInit($in->{plugin});
hostWriteState() if $ok;
print encode_json({ok => $ok, problem => scalar(hostProblem()), say => [hostProblem()], run => hostRun(), rules => hostRulesFile(), env => {map { $_ => $ENV{$_} } grep { /^(?:HIFI|G?OMP)_/ } keys %ENV}});
"""
FLAGS = "avx avx2 bmi1 bmi2 f16c fma abm movbe sse4_2".split()


class PackageTest(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)
        self.plugin = self.box / "it's a $folder"
        (self.plugin / "app/bin").mkdir(parents=True)
        (self.box / "memory").mkdir()
        self.engine(self.runs_at(20.5))

    def engine(self, does):
        program = self.plugin / "app/bin/hyper-sinc"
        program.write_text(f"#!/bin/sh\n{does}\n")
        program.chmod(0o755)

    def runs_at(self, speed):
        return f"""case "$1" in --benchmark) echo . >>'{self.box}/measured'; echo '  "steady_realtime_factor": {speed},';; esac"""

    def measured(self):
        """How often the speed was measured since the last call."""
        file = self.box / "measured"
        count = len(file.read_text().split()) if file.exists() else 0
        file.unlink(missing_ok=True)
        return count

    def host(self, flags=FLAGS, cores=6, allowed="0-1023", quota="max 100000", model="Zen 2", group="0::/", mounts=(("/", "cgroup", "cgroup2 cgroup rw"),), env=None, **prefs):
        (self.box / "proc/self").mkdir(parents=True, exist_ok=True)
        (self.box / "proc/cpuinfo").write_text("".join(  # two threads a core, as Linux lists them: first one of each core
            f"processor\t: {cpu}\nmodel name\t: {model}\nphysical id\t: 0\ncore id\t\t: {cpu % cores}\nflags\t\t: {' '.join(flags)}\n\n" for cpu in range(2 * cores)))
        (self.box / "proc/self/status").write_text(f"Name:\tperl\nCpus_allowed:\tff\nCpus_allowed_list:\t{allowed}\n")
        (self.box / "proc/self/cgroup").write_text(f"3:cpuset:/other\n{group}\n")
        (self.box / "proc/self/mountinfo").write_text("20 1 8:1 / / rw - ext4 /dev/sda1 rw\n" + "".join(
            f"33 20 0:28 {shown} {self.box}/{folder} rw,relatime shared:8 - {kind}\n" for shown, folder, kind in mounts))
        (self.box / "cgroup").mkdir(exist_ok=True)
        (self.box / "cgroup/cpu.max").write_text(quota + "\n")
        given = {"plugin": str(self.plugin), "box": str(self.box), "env": env or {},
                 "found": {"flac": "/lms/Bin/flac"},
                 "prefs": {"dir": str(self.box / "prefs"), "cachedir": str(self.box / "cache"), "language": "EN", "httpport": 9001, **prefs}}
        return run_perl("host", given, HOST)

    def test_everything_stays_in_the_folders_of_lms(self):
        got = self.host(cores=16)
        self.assertEqual([got["ok"], got["problem"]], [1, None])
        env, run = got["env"], self.box / f"memory/hifi-dsp-{os.getuid()}"
        self.assertEqual(got["run"], str(run))
        self.assertEqual(run.stat().st_mode & 0o777, 0o700)
        self.assertEqual(got["rules"], str(self.box / "prefs/hifi-dsp/configs/custom-convert.conf"))
        self.assertEqual(env["HIFI_DSP_RULES"], got["rules"])
        self.assertEqual(env["HIFI_PROFILES_FILE"], str(self.box / "prefs/hifi-dsp/configs/profiles.json"))
        self.assertEqual(env["HIFI_DSP_PATH"], f"{self.plugin}/app/bin:/lms/Bin")
        self.assertEqual([env["HIFI_DSP_SOX"], env["OMP_NUM_THREADS"], env["OMP_WAIT_POLICY"]], [f"{self.plugin}/app/bin/sox-dsd", "12", "PASSIVE"])
        self.assertTrue((self.box / "prefs/hifi-dsp/filters").is_dir() and (self.box / "cache/hifi-dsp").is_dir())

    def test_threads_are_as_many_as_the_cores_that_lms_may_use(self):
        for cores, allowed, quota, threads in ((4, "0-1023", "max 100000", 4), (8, "0-1,8-9", "max 100000", 2), (8, "3", "max 100000", 1),
                                               (8, "0-1023", "250000 100000", 3), (4, "0-1023", "800000 100000", 4)):
            self.assertEqual(self.host(cores=cores, allowed=allowed, quota=quota)["env"]["OMP_NUM_THREADS"], str(threads), (cores, allowed, quota))
        # An LXC container counts its own processors from 0, but is allowed those of the host.
        self.assertEqual(self.host(cores=4, allowed="2,8,11,14,20,22,25,31")["env"]["OMP_NUM_THREADS"], "4")
        # Limits of the service itself and of what it is part of.
        for folder, quota, threads in (("music.slice/lms.service", 350000, 4), ("music.slice", 250000, 3)):
            (self.box / "cgroup" / folder).mkdir(parents=True, exist_ok=True)
            (self.box / "cgroup" / folder / "cpu.max").write_text(f"{quota} 100000\n")
            self.assertEqual(self.host(group="0::/music.slice/lms.service")["env"]["OMP_NUM_THREADS"], str(threads))
        self.assertEqual(self.host(group="0::/../music.slice")["env"]["OMP_NUM_THREADS"], "6")
        # The older kind of control groups has one folder for each; a container sees its own part of it only.
        (self.box / "cg/cpuacct,cpu/part").mkdir(parents=True)
        for name, value in (("quota", 150000), ("period", 100000)):
            (self.box / f"cg/cpuacct,cpu/part/cpu.cfs_{name}_us").write_text(f"{value}\n")
        for shown, folder, group, threads in (("/", "cg/cpuacct,cpu", "/part/deep", 2), ("/docker/1", "cg/cpuacct,cpu/part", "/docker/1", 2),
                                              ("/docker/1", "cg/cpuacct,cpu/part", "/docker/12", 2), ("/", "cg/cpuacct,cpu", "/elsewhere", 6)):
            mounts = (("/", "cg/cpuset", "cgroup cgroup rw,cpuset"), (shown, folder, "cgroup cgroup rw,cpu,cpuacct"), ("/", "cgroup", "cgroup2 cgroup rw"))
            got = self.host(group=f"4:cpu,cpuacct:{group}\n0::/", mounts=mounts)
            self.assertEqual(got["env"]["OMP_NUM_THREADS"], str(threads), (shown, folder, group))

    def test_threads_are_not_bound_to_cores(self):
        """The programs that work on a track would all take the same first cores, and DSD512 would be made at a third of the speed."""
        env = self.host(env={"OMP_PROC_BIND": "close", "OMP_PROC_BIND_ALL": "spread", "OMP_PLACES": "cores", "GOMP_CPU_AFFINITY": "0-3", "OMP_NUM_THREADS": "3"})["env"]
        self.assertEqual({name: value for name, value in env.items() if "OMP" in name}, {"OMP_NUM_THREADS": "3", "OMP_WAIT_POLICY": "PASSIVE"})

    def test_a_computer_that_cannot_run_it_is_left_alone(self):
        for without in ("avx2", "fma"):
            got = self.host([f for f in FLAGS if f != without])
            self.assertEqual([got["ok"], got["problem"]], [0, "PLUGIN_HIFIDSPCAPS_NEEDS_X86"])
        self.engine("exit 127")
        got = self.host()
        self.assertEqual([got["ok"], got["problem"], "HIFI_DSP_RUN" in got["env"]], [0, "PLUGIN_HIFIDSPCAPS_CANNOT_RUN", False])
        (self.box / "cache/hifi-dsp").rmdir()
        (self.box / "cache/hifi-dsp").write_text("")
        self.assertEqual(self.host()["problem"], "PLUGIN_HIFIDSPCAPS_NO_FOLDER")

    def test_a_computer_that_is_too_slow_is_left_alone(self):
        for speed, shown, times in ((2.96, "3.0", 2), (0.4, "< 1", 2)):
            self.engine(self.runs_at(speed))
            for _ in range(2):  # a bad result is not kept
                got = self.host()
                self.assertEqual([got["ok"], got["say"], self.measured()], [0, ["PLUGIN_HIFIDSPCAPS_TOO_SLOW", 3, shown], times])
        self.engine('[ "$1" = --help ]')
        self.assertEqual(self.host()["say"], ["PLUGIN_HIFIDSPCAPS_TOO_SLOW", 3, "< 1"])

    def test_the_speed_is_measured_once(self):
        self.engine(self.runs_at(3))
        self.assertEqual([(self.host()["ok"], self.measured()) for _ in range(2)], [(1, 1), (1, 0)])
        # Less time on the same number of cores is another speed as well.
        for change in ({"cores": 2}, {"model": "Zen 3"}, {"quota": "100000 100000"}, {"quota": "25000 100000"}):
            self.assertEqual([(self.host(**change)["ok"], self.measured()) for _ in range(2)], [(1, 1), (1, 0)], change)
        self.engine(self.runs_at(3.25))  # another engine
        self.assertEqual((self.host()["ok"], self.measured()), (1, 1))

    def test_a_folder_of_somebody_else_is_not_used(self):
        elsewhere = self.box / "elsewhere"
        elsewhere.mkdir()
        (self.box / f"memory/hifi-dsp-{os.getuid()}").symlink_to(elsewhere)
        got = self.host()
        self.assertEqual([got["ok"], got["run"]], [1, str(self.box / "cache/hifi-dsp/run")])
        self.assertEqual((self.box / "cache/hifi-dsp/run").stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_what_the_panel_is_told_of_lms(self):
        def told(**prefs):
            file = Path(self.host(**prefs)["run"]) / "server.json"
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual([p.name for p in file.parent.iterdir()], ["server.json"])
            return json.loads(file.read_text())

        self.assertEqual(told(username="u", password="x", mediadirs=["/music", "", "relative", "/pictures", "/more"], ignoreInAudioScan=["/pictures"]),
                         {"language": "EN", "http_port": 9001, "music_dirs": ["/music", "/more"]})
        got = told(authorize=1, username="u", password="x", language="ZH_CN")
        self.assertEqual([got["username"], got["password"], got["language"], got["music_dirs"]], ["u", "x", "ZH_CN", []])
        self.assertEqual(told(addr="10.0.0.5")["http_addr"], "10.0.0.5")

    def test_the_panel_is_told_of_each_scan_of_the_library(self):
        got = run_perl("scanned", {"run": str(self.box)}, PERL_PLUGIN + r"""
my (%on, @told);
sub Slim::Control::Request::subscribe { my ($do, $what) = @_; $on{join ' ', map { join '|', @$_ } @$what} = $do }
sub Slim::Control::Request::unsubscribe { my ($do) = @_; delete @on{grep { $on{$_} == $do } keys %on} }
my $run = $ENV{HIFI_TELEMETRY_DIR} = decode_json(do { local $/; <STDIN> })->{run};
sub told { open my $fh, '<', "$run/server.json" or die; my $at = decode_json(<$fh>)->{library_scanned}; push @told, defined $at ? $at >= $^T && $at <= time : undef }
$p->initPlugin;
told();
$on{'rescan done'}->(bless {}, 'Slim::Control::Request');
told();
Plugins::HiFiDSPCaps::Host::hostWriteState();  # a setting of LMS changed
told();
no warnings 'redefine';
local *Plugins::HiFiDSPCaps::RuleTable::shutdown = sub {};
$p->shutdownPlugin;
print encode_json([\@told, [keys %on]]);
""")
        self.assertEqual(got, [[None, 1, 1], []])

    def test_the_panel_is_told_when_any_of_it_changes(self):
        got = run_perl("watched", {"run": str(self.box)}, PERL_PLUGIN + r"""
my (@watched, %asked);
sub Slim::Utils::Prefs::setChange { push @watched, @_[2 .. $#_] }
sub Slim::Utils::Prefs::get { $asked{$_[1]} = 1; $PREFS{$_[1]} }
$ENV{HIFI_TELEMETRY_DIR} = decode_json(do { local $/; <STDIN> })->{run};
$PREFS{authorize} = 1;
$p->initPlugin;
%asked = ();
Plugins::HiFiDSPCaps::Host::hostWriteState();
print encode_json([[sort @watched], [sort keys %asked]]);
""")
        self.assertIn("ignoreInAudioScan", got[1])
        self.assertEqual(*got)

    def test_what_the_skins_are_given(self):
        """The link under Extras works at the address of every skin, and an album shelf says when the library holds more than it was asked for."""
        got = run_perl("skins", {"run": str(self.box)}, PERL_PLUGIN + r"""
BEGIN { @INC{qw(Slim/Schema.pm Slim/Web/Settings.pm)} = (__FILE__) x 2 }
{ package Albums; sub prepare { $_[0] } sub execute { $_[0]{left} = $_[1] < 46 ? $_[1] : 46 } sub fetchrow_array { my $n = $_[0]{left}--; $n > 0 ? ($n, "A$n", undef, 'B', $n < 7 ? (44100 + 3900 * ($n % 2)) * 64 * 2 ** ($n - 1) : 96000, 24) : () } }
my (%links, %shelves, %names);
sub main::WEBUI { 1 }
sub Slim::Web::Settings::new {}
sub Slim::Web::Pages::addPageLinks { $links{$_[1]} = $_[2]{PLUGIN_HIFIDSPCAPS} }
sub Slim::Utils::PluginManager::isEnabled { 1 }
sub Slim::Schema::dbh { bless {}, 'Albums' }
sub Plugins::MaterialSkin::Plugin::registerHomeExtra { $shelves{$_[1]} = $_[2]{handler} }
$ENV{HIFI_TELEMETRY_DIR} = decode_json(do { local $/; <STDIN> })->{run};
$p->initPlugin;
$p->postinitPlugin;
my %said;
for my $shelf (keys %shelves) {
    for my $asked (0, 20, 45, 46, 25000) { $shelves{$shelf}->(undef, sub { push @{$said{$shelf}}, [$_[0]{count}, scalar @{$_[0]{item_loop}}]; $names{$shelf} = [map { (split ' ', $_->{text})[-1] } @{$_[0]{item_loop}}] }, {quantity => $asked}) }
}
print encode_json([$links{plugins}, \%said, [@{$names{hifi_dsd}}[-6 .. -1]]]);
""")
        self.assertEqual(got, ["/dsp/", dict.fromkeys(("hifi_dsd", "hifi_hires"), [[21, 20], [21, 20], [46, 45], [46, 46], [46, 46]]),
                               [f"DSD{times}" for times in (2048, 1024, 512, 256, 128, 64)]])

    def test_all_that_the_repository_names_lies_beside_it(self):
        spec = importlib.util.spec_from_file_location("package", REPO / "packaging/package.py")
        package = importlib.util.module_from_spec(spec)
        with mock.patch("subprocess.run", return_value=mock.Mock(stdout=b"1800000000")):  # the time of the last commit
            spec.loader.exec_module(package)
        for menu in (filter_styles.FILES, modulators.FILES):  # the pipeline looks for them beside its scripts, as here
            folder = os.path.relpath(menu.shipped_dir, REPO)
            self.assertIn((folder, f"app/{folder}"), package.PARTS)
        out = self.box / "out"
        out.mkdir()
        (self.box / "cache/src").mkdir(parents=True)
        (self.box / "cache/src/fftw.tar").write_bytes(b"fftw")
        (self.box / "sources.tsv").write_text("# name\tversion\tlicence\tsha256\tfile\turl\tshipped\tby\n"
                                              + "\t".join(["fftw", "3", "GPL-2.0-or-later", hashlib.sha256(b"fftw").hexdigest(), "fftw.tar", "u", "yes", "x"]) + "\n"
                                              + "\t".join(["zlib", "1", "Zlib", "0", "zlib.tar", "u", "yes", "x"]) + "\n")
        empty = io.BytesIO()
        tarfile.open(fileobj=empty, mode="w").close()
        with (mock.patch.object(package, "HERE", self.box), mock.patch.object(package, "collect", lambda stage: (stage / "x").write_text("x")),
              mock.patch("subprocess.run", return_value=mock.Mock(stdout=empty.getvalue())), mock.patch("sys.argv", ["package.py", "https://example.org/a/"]), mock.patch("builtins.print")):
            package.main()
        plugin = ElementTree.parse(out / "repo.xml").find("plugins/plugin")
        files = {tag: plugin.findtext(tag).removeprefix("https://example.org/a/") for tag in ("icon", "url")}
        source = files["url"].removesuffix(".zip") + "-sources.tar"
        self.assertEqual({p.name for p in out.iterdir()}, {"repo.xml", source, *files.values()})
        with tarfile.open(out / source) as tar:
            self.assertEqual(tar.getnames(), [source.removesuffix(".tar") + "/packaging/cache/src/fftw.tar"])
        with zipfile.ZipFile(out / files["url"]) as z:
            self.assertIn(f"https://example.org/a/{source}\n", z.read("app/licenses/dsp-console/NOTICE").decode())
        self.assertEqual(hashlib.sha1((out / files["url"]).read_bytes()).hexdigest(), plugin.findtext("sha"))
        self.assertEqual((out / files["icon"]).read_bytes()[:4], b"\x89PNG")

    def test_pages_of_lms_are_plain_ascii(self):
        """LMS reads the templates as Latin-1: any other character must be written as an entity."""
        pages = sorted((REPO / "lms-plugin/HiFiDSPCaps/HTML").rglob("*.html"))
        self.assertTrue(pages)
        for page in pages:
            with self.subTest(page=page.name):
                self.assertTrue(page.read_bytes().isascii())

    def test_notices_are_left_out_only_if_they_just_apply_the_gpl(self):
        spec = importlib.util.spec_from_file_location("notices", REPO / "packaging/steps/notices.py")
        notices = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(notices)
        lgpl = ("This library is free software; you can redistribute it and/or modify it under\n * the terms of the GNU Lesser General Public License as "
                "published by\n * the Free Software Foundation; either version 2.1 of the License, or (at\n * your option) any later version.\n *\n * This library is "
                "distributed in the hope that it will be useful, but\n * WITHOUT ANY WARRANTY; without even the implied warranty of\n * MERCHANTABILITY or FITNESS "
                "FOR A PARTICULAR PURPOSE. See the GNU Lesser\n * General Public License for more details.\n *\n * You should have received a copy of the GNU Lesser "
                "General Public License\n * along with this library. If not, write to the Free Software Foundation,\n * Fifth Floor, 51 Franklin Street, Boston, MA "
                "02111-1301, USA.\n */")
        self.assertFalse(notices.is_notice(f"/* Copyright (c) 2008 A. Uthor\n *\n * {lgpl}"))
        for more in ("This source code is freely redistributable and may be used for any purpose.", "based on BSD licensed work of B. Uthor", "Public domain.", "SPDX-License-Identifier: MIT"):
            self.assertTrue(notices.is_notice(f"/* Copyright (c) 2008 A. Uthor\n * {more}\n *\n * {lgpl}"), more)
        self.assertTrue(notices.is_notice("; Copyright (C) 2005 A. Uthor\n"))
        self.assertFalse(notices.is_notice("/* the distribution of the error */"))
        self.assertEqual(notices.COMMENT.findall("// one\n  // two\nint a; // no\n/* three */ x\n; four"), ["// one\n  // two\n", "/* three */", "; four"])

    def test_rules_of_the_package_are_read_from_its_settings(self):
        got = run_perl("rules", {"file": str(self.box / "settings/custom-convert.conf")}, r"""
use strict; use warnings; use File::Basename qw(dirname); use File::Path qw(make_path); use JSON::PP;
use Plugins::HiFiDSPCaps::RuleTable;
my $file = decode_json(do { local $/; <STDIN> })->{file};
my @asked;
our (%cmd, %cap); *cmd = *Slim::Player::TranscodingHelper::commandTable; *cap = *Slim::Player::TranscodingHelper::capabilities;
sub Slim::Control::Request::addDispatch {}
sub Slim::Player::TranscodingHelper::enabledFormat { 1 }
sub Slim::Utils::PluginManager::dirsFor { return ('/plugin', '/other') }
sub Slim::Utils::OSDetect::dirsFor { return '/lms' }
sub Slim::Player::TranscodingHelper::loadConversionTables {
    my @dirs = (Slim::Utils::OSDetect::dirsFor('convert'), Slim::Utils::PluginManager->dirsFor('convert'));
    push @asked, "@dirs";
    $cmd{'flc-flc-*-*'} = (grep { $_ eq dirname($file) && -f $file } @dirs) ? 'ours' : (grep { $_ eq '/lms' } @dirs) ? '-' : return;
    $cap{'flc-flc-*-*'} = {F => 'noArgs'};
}
Slim::Player::TranscodingHelper::loadConversionTables();
my $rules = sub { return join ' ', map { "$_=$cmd{$_}" } sort keys %cmd };
my @out;
my $look = sub { Plugins::HiFiDSPCaps::RuleTable::init($file, {}); push @out, Plugins::HiFiDSPCaps::RuleTable::withOurs($rules), $rules->(); Plugins::HiFiDSPCaps::RuleTable::shutdown() };
$look->();
make_path(dirname($file)); open my $fh, '>', $file or die; close $fh;
$look->();
print encode_json([@out, \@asked, join ' ', Slim::Utils::OSDetect::dirsFor(), Slim::Utils::PluginManager->dirsFor()]);
""")
        # There are none before the panel ran for the first time.
        self.assertEqual(got[:4], ["flc-flc-*-*=-", "flc-flc-*-*=-", "flc-flc-*-*=ours flc-flc-*-*-1=-", "flc-flc-*-*=-"])
        # LMS keeps looking for its rules where it always does.
        settings = str(self.box / "settings")
        self.assertEqual(got[4:], [["/lms /plugin /other", settings, settings], "/lms /plugin /other"])

    def test_requests_pass_through_lms_to_the_panel(self):
        got = run_perl("proxy", {"run": str(self.box)}, PERL_PLUGIN + r"""
use Plugins::HiFiDSPCaps::Host; use Plugins::HiFiDSPCaps::Panel;
{ package Head; sub new { my ($c, %h) = @_; bless {%h}, $c } sub header { my ($s, $n, @v) = @_; $s->{$n} = $v[0] if @v; $s->{$n} } sub content_length { 17 } }
{ package Uri; sub path { $_[0][0] } sub query { $_[0][1] } }
{ package Req; our @ISA = 'Head'; sub uri { $_[0]{uri} } sub method { $_[0]{method} } sub content { $_[0]{body} } }
{ package Res; our @ISA = 'Head'; sub request { $_[0]{request} } sub code { $_[0]{code} = $_[1] } sub content_type { $_[0]{type} = $_[1] } sub content_length { $main::length = $_[1] } }
{ package Browser; sub connected { 1 } }
{ package Panel; sub alive { 1 } sub pid { 7 } sub die {} }
{ package Answer; sub headers { $_[0]{headers} } sub content { 'text' } }
my $in = decode_json(do { local $/; <STDIN> }); my (@asked, @answer, $out, $raw);
our ($fail, $outside, $length);
sub Slim::Utils::Network::ip_is_host { !$outside }
sub Slim::Utils::Network::ip_is_gateway { 0 }
sub Slim::Utils::Network::ip_on_different_network { $outside }
sub Slim::Networking::SimpleAsyncHTTP::new { my ($c, $done, $failed) = @_; bless {done => $done, failed => $failed}, $c }
for my $verb (qw(get post delete head)) {
    no strict 'refs';
    *{"Slim::Networking::SimpleAsyncHTTP::$verb"} = sub {
        my ($s, @rest) = @_; push @asked, [$verb, @rest];
        $fail ? $s->{failed}->($s) : $s->{done}->(bless {headers => shift @answer}, 'Answer');
    };
}
sub Slim::Web::HTTP::addHTTPResponse { $out = [$_[1]{code}, ${$_[2]}, map { $_[1]{$_} } qw(Location Refresh ETag Set-Cookie)] }
sub Slim::Web::Pages::addRawFunction { $raw = [@_[1, 2]] }
sub Slim::Utils::Timers::setTimer {}
sub Slim::Utils::OSDetect::dirsFor { $in->{run} }
sub Proc::Background::new { bless {}, 'Panel' }
no warnings 'redefine';
local *Plugins::HiFiDSPCaps::Panel::hostBundled = sub { 1 };
local *Plugins::HiFiDSPCaps::Panel::hostApp = sub { '/app' };
local *Plugins::HiFiDSPCaps::Panel::hostRun = sub { $in->{run} };
sub ask {
    my ($method, $path, $query, %head) = @_;
    my $request = Req->new(uri => bless([$path, $query], 'Uri'), method => $method, body => 'B', Host => 'lms:9000', %head);
    die 'not taken' unless $path =~ $raw->[0];
    $raw->[1]->(bless({}, 'Browser'), Res->new(request => $request));
    return $out;
}
my $base = '/plugins/HiFiDSPCaps/panel'; my @said;
panelStart();
push @said, ask(GET => $base), ask(GET => "$base/"), ask(GET => "$base/api/live");
for my $pid (3, 7) { open my $fh, '>', "$in->{run}/panel.json"; print $fh encode_json({port => 5, pid => $pid, key => 'K'}); close $fh; @answer = (Head->new(ETag => 'e', 'Set-Cookie' => 'c')); push @said, ask(GET => "$base/", 'mac=1') }
@answer = (Head->new('X-Panel-Status' => 409));
push @said, ask(POST => "$base/api/save", undef, Origin => 'http://lms:9000', Cookie => 'secret', Authorization => 'secret', 'X-Panel-Host' => 'fake');
$fail = 1; push @said, ask(POST => "$base/api/brir/files/a%20b.wav");
($PREFS{protectSettings}, $outside) = (1, 1);
push @said, ask(GET => "$base/"), ask(GET => "$base/api/live"); $PREFS{authorize} = 1; push @said, ask(GET => "$base/api/live"), ask(POST => "$base/api/save");
my @lengths;
($PREFS{protectSettings}, $fail) = (0, 0);
for my $method (qw(GET HEAD)) { @answer = (Head->new(ETag => 'e')); ask($method => "$base/"); push @lengths, $length }
print encode_json([\@said, [@asked[0 .. 5]], '/plugins/HiFiDSPCaps/panels' =~ $raw->[0] ? 1 : 0, \@lengths]);
""")
        wait = "PLUGIN_HIFIDSPCAPS_STARTING"
        self.assertEqual(got[0], [
            [302, "", "panel/", None, None, None], [503, wait, None, 2, None, None], [503, wait, None, None, None, None],
            [503, wait, None, 2, None, None],  # the note is that of an earlier panel
            [200, "text", None, None, "e", None], [409, "text", None, None, None, None], [503, wait, None, None, None, None],
            # from outside the local network, without a password and with one
            [403, "PLUGIN_HIFIDSPCAPS_OUTSIDE", None, None, None, None], *[[503, wait, None, None, None, None]] * 3])
        self.assertEqual(got[3], [4, 17])  # an answer without its text still says how long that is
        key = ["X-Panel-Host", "lms:9000", "X-Panel-Key", "K"]
        self.assertEqual(got[1], [
            ["get", "http://127.0.0.1:5/?mac=1", *key], ["post", "http://127.0.0.1:5/api/save", "Origin", "http://lms:9000", *key, "B"],
            ["post", "http://127.0.0.1:5/api/brir/files/a%20b.wav", *key, "B"], ["get", "http://127.0.0.1:5/api/live", *key],
            ["get", "http://127.0.0.1:5/api/live", *key], ["post", "http://127.0.0.1:5/api/save", *key, "B"]])
        self.assertEqual(got[2], 0)


@unittest.skipUnless(managed, "needs aiohttp")
class ManagedPanelTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_plugin_is_answered_and_errors_keep_their_text(self):
        async def say(request):
            return web.json_response({"same": api.check_same_origin(request)}, status=int(request.query.get("status", 200)))

        async def gone(request):
            raise web.HTTPNotFound(text="none")

        app = web.Application(middlewares=[managed.middleware("k")])
        app.router.add_post("/say", say)
        app.router.add_get("/gone", gone)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        head = {"X-Panel-Key": "k", "X-Panel-Host": "lms:9000"}

        async def ask(method, path, **more):
            reply = await client.request(method, path, headers={**head, **more})
            return reply.status, reply.headers.get("X-Panel-Status"), await reply.text()

        with mock.patch.object(constants, "MANAGED", True):
            self.assertEqual((await ask("POST", "/say", **{"X-Panel-Key": "other"}))[0], 403)
            self.assertEqual(await ask("POST", "/say", Origin="http://lms:9000"), (200, None, '{"same": true}'))
            self.assertEqual(await ask("POST", "/say?status=409", Origin="http://other"), (200, "409", '{"same": false}'))
            self.assertEqual(await ask("GET", "/gone"), (200, "404", "none"))
            self.assertEqual((await ask("POST", "/say?status=202"))[:2], (202, "202"))
            # A sparse HTTPS proxy hides the scheme; the browser itself says where the request comes from.
            for site, same in (("same-origin", "true"), ("cross-site", "false")):
                self.assertIn(same, (await ask("POST", "/say", Origin="https://lms", **{"Sec-Fetch-Site": site}))[2])

    async def test_moved_settings_are_followed_before_the_panel_starts(self):
        done = []

        def app(_middlewares):
            done.append("app")
            raise RuntimeError("enough")

        for failure in (None, OSError("read-only")):
            with (mock.patch.object(managed.storage, "follow_moved_folder", side_effect=failure or (lambda: done.append("follow"))),
                  mock.patch.dict(os.environ), self.assertRaisesRegex(RuntimeError, "enough")):
                managed.run(app)
        self.assertEqual(done, ["follow", "app", "app"])

    async def test_new_music_is_measured_when_a_preset_needs_it_or_the_library_was_measured_before(self):
        def config(track_mode, bound):
            match = {"loudness_match": {"enabled": True, "track_mode": track_mode}}
            return {"default_preset": "a", "device_bindings": {"m": "b"} if bound else {}, "presets": {"a": {"effects": {}}, "b": {"effects": match}}}

        for track_mode, bound, tracks, wanted in (("album", True, 0, True), ("album", False, 0, False), ("off", True, 0, False), ("off", False, 9, True)):
            start = mock.AsyncMock()
            with (mock.patch.object(lufs_schedule, "SCAN_FIRST_SEC", 0), mock.patch.object(lufs_api, "_is_scanner_locked", lambda: False),
                  mock.patch.object(lufs_api, "start_scan", start), mock.patch.object(lufs_api, "_load_lufs_db_counts", lambda: {"tracks": 0, "missing": tracks}),
                  mock.patch.object(lufs_api.storage, "ensure_config", lambda: config(track_mode, bound))):
                music = lufs_schedule.NewMusic()
                for _ in range(2):
                    await music.measure_when_due()
                self.assertEqual(start.await_args_list, [mock.call("missing", False)] if wanted else [], (track_mode, bound, tracks))

    async def test_new_music_is_measured_after_a_scan_of_lms(self):
        with tempfile.TemporaryDirectory() as tmp:
            told, clock, running, wanted, scans, refuse = Path(tmp) / "server.json", 1000.0, False, True, [], 0

            async def start(scope, force):
                nonlocal refuse
                scans.append(clock - 1000)
                refuse -= 1
                return web.Response(status=409 if refuse >= 0 else 202)

            async def later(seconds, scanned=None):
                """What was started since, after so many seconds with a look at every other one."""
                nonlocal clock
                if scanned is not None:
                    new = told.with_suffix(".tmp")  # as the plug-in does
                    new.write_text(json.dumps({"language": "EN", **({"library_scanned": scanned} if scanned else {})}))
                    new.replace(told)
                scans.clear()
                for _ in range(seconds // 2):
                    clock += 2
                    await music.measure_when_due()
                return scans[:]

            with (mock.patch.object(constants, "LMS_STATE_FILE", told), mock.patch.object(lufs_api, "_is_scanner_locked", lambda: running),
                  mock.patch.object(lufs_api, "start_scan", start), mock.patch.object(lufs_schedule, "_wanted", lambda cfg: wanted),
                  mock.patch.object(lufs_api, "_read_lufs_status_sync", lambda: {"state": "done", "job_id": "", "retry": False}),
                  mock.patch.object(lufs_api.storage, "ensure_config", dict), mock.patch.object(lufs_schedule, "time", SimpleNamespace(monotonic=lambda: clock))):
                music = lufs_schedule.NewMusic()
                self.assertEqual(await later(3600, 0), [120])  # an older plug-in does not tell
                self.assertEqual(await later(12 * 3600), [120 + 12 * 3600])
                clock = 1000.0
                music.due = 1e9
                self.assertEqual(await later(60, 5), [12])
                # Several in a row, and one written anew because a setting changed.
                self.assertEqual([await later(4, 6), await later(4, 7), await later(60, 8), await later(60, 8)], [[], [], [72], []])
                # Two while a scan runs: one more follows it, even if somebody else was quicker to start one.
                running, refuse = True, 2
                self.assertEqual([await later(60, 9), await later(60, 10)], [[], []])
                running = False
                self.assertEqual(await later(60), [310, 312, 314])
                wanted = False
                self.assertEqual(await later(60, 11), [])

    async def test_a_scan_that_failed_is_tried_again_soon(self):
        """Such as before a share is mounted. Each further failure doubles the time, as a disc may have to wake up."""
        clock, results, scans = 0.0, [], []
        ends = {"done": {"state": "done"}, "failed": {"state": "failed"}, "killed": {"state": "idle"}, "unread": {"state": "done", "retry": True},
                "never began": {"state": "done", "job_id": "b"}}

        async def start(scope, force):
            scans.append(clock / 60)
            if results[0] == "refused":
                raise OSError("no room")
            return web.Response(status=202)

        with (mock.patch.object(lufs_api, "_is_scanner_locked", lambda: False), mock.patch.object(lufs_api, "start_scan", start),
              mock.patch.object(lufs_schedule, "_wanted", lambda cfg: True), mock.patch.object(lufs_api.storage, "ensure_config", dict),
              mock.patch.object(lufs_api, "_read_lufs_status_sync", lambda: {"job_id": "a", "retry": False, **ends[results.pop(0)]}),
              mock.patch.dict(lufs_api._ACTIVE_SCAN_META, {"job_id": "a"}),
              mock.patch.object(lufs_api.lms_state, "library_scanned", lambda: 1),
              mock.patch.object(lufs_schedule, "time", SimpleNamespace(monotonic=lambda: clock)), contextlib.redirect_stderr(io.StringIO())):
            music = lufs_schedule.NewMusic()
            for given, wanted in ((["killed", "unread", "never began", "done", "done"], [2, 17, 47, 107, 107 + 720]), (["failed"] * 9, [2, 17, 47, 107, 227, 467, 947, 1667, 2387]),
                                  (["refused"] * 9, [2, 17, 47, 107, 227, 467, 947, 1667, 2387])):
                results[:], scans[:], clock = given, [], 0.0
                music.__init__()
                while len(scans) < len(wanted):
                    clock += 1
                    await music.measure_when_due()
                self.assertEqual([round(s) for s in scans], wanted, given)

    async def test_the_panel_looks_for_new_music_until_lms_ends(self):
        looked = mock.AsyncMock()
        with (mock.patch.object(managed.lufs_schedule.NewMusic, "measure_when_due", looked), mock.patch.object(managed, "PARENT_CHECK_SEC", 0),
              mock.patch.object(managed.os, "getppid", side_effect=[7, 7, 1]), mock.patch.object(managed.os, "kill") as end):
            await managed._follow_lms(7)
        self.assertEqual([looked.await_count, end.call_count], [2, 1])


if __name__ == "__main__":
    unittest.main()
