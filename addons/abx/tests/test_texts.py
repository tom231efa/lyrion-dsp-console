"""The texts of the add-on: English in the sources, complete in Chinese, and shown in the language LMS is set to."""

import ast
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_abx import MAC, REPO, Sandbox  # noqa: E402  (also puts the add-on on the path)
from hifi_abx import catalog, config, i18n, server, session  # noqa: E402
from hifi_abx.lms import Lms, LmsError  # noqa: E402

ADDON = Path(__file__).resolve().parents[1]
APP = ADDON / "hifi_abx"
CHINESE = re.compile(r"[\u2e80-\u303f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")
TABLE = json.loads((APP / "locale/zh_CN.json").read_text(encoding="utf-8"))
OLD_NAME, NEW_NAME = "原码直通", "Bit-perfect"


def slots(text):
    return sorted(re.findall(r"\{(\w+)\}", text))


def server_texts():
    """(text, names of the values given with it, where) for every message made in Python."""
    for path in sorted(APP.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("Text", "NotReady") and isinstance(node.args[0], ast.Constant):
                yield node.args[0].value, sorted(k.arg for k in node.keywords), f"{path.name}:{node.lineno}"


def page_texts():
    """(text, code that follows it, where) for every text of the page and its script."""
    page, script = ((APP / "static" / name).read_text(encoding="utf-8") for name in ("index.html", "abx.js"))
    for m in re.finditer(r"\{\{(.+?)\}\}", page):
        yield m[1], "", "index.html"
    for m in re.finditer(r"(?<![\w$.])tr\('((?:\\.|[^'\\])*)'(?=(.{0,160}))", script, re.S):
        yield ast.literal_eval(f"'{m[1]}'"), m[2], f"abx.js:{script.count(chr(10), 0, m.start()) + 1}"


class Speaker:
    """LMS as far as its language goes."""

    def __init__(self, value="EN"):
        self.value, self.asked = value, 0

    def language(self):
        self.asked += 1
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class TableTest(unittest.TestCase):
    def test_sources_are_english(self):
        files = [p for p in ADDON.rglob("*") if p.is_file() and p.parent.name not in ("tests", "locale", "__pycache__") and p.name != "README.zh-CN.md"]
        self.assertGreater(len(files), 18)
        for path in files:
            lines = path.read_text(encoding="utf-8").replace("[简体中文](README.zh-CN.md)", "").splitlines()
            self.assertEqual([line for line in lines if CHINESE.search(line)], [], path.name)

    def test_every_text_has_its_chinese_and_none_is_left_over(self):
        used = set(i18n.PRESETS)
        for text, given, where in server_texts():
            with self.subTest(text, where=where):
                used.add(text)
                self.assertIn(text, TABLE)
                self.assertEqual(slots(text), given)
        for text, code, where in page_texts():
            with self.subTest(text, where=where):
                used.add(text)
                self.assertIn(text, TABLE)
                for name in slots(text):
                    self.assertRegex(code, rf"\b{name}\b")
        self.assertGreater(len(used), 90)
        self.assertEqual(set(TABLE) - used, set(), "no longer used")

    def test_both_languages_say_the_same_with_the_same_slots(self):
        for text, shown in TABLE.items():
            with self.subTest(text):
                self.assertEqual(slots(shown), slots(text))
                self.assertRegex(shown, CHINESE)
                self.assertNotRegex(text, CHINESE)
                self.assertEqual(text.endswith("."), shown.endswith("。"))
        self.assertEqual(len(set(TABLE.values())), len(TABLE), "two texts have the same Chinese")

    def test_page_is_filled_before_it_is_sent(self):
        source = (APP / "static/index.html").read_text(encoding="utf-8")
        for lang, tag, title in (("", "en", "Blind listening test"), ("en", "en", "Blind listening test"), ("zh_CN", "zh-CN", "盲听对比")):
            page = i18n.page(source, lang)
            self.assertIn(f'<html lang="{tag}"', page)
            self.assertIn(f"<title>{title}</title>", page)
            self.assertNotRegex(page, r"\{\{|\}\}|@[A-Z]+@")
            self.assertIn(f'<a id="console" href="{config.CONSOLE}" data-port="{config.CONSOLE_PORT}">', page)
            data = page.split('type="application/json">')[1].split("</script>")[0]
            self.assertEqual(json.loads(data), TABLE if lang == "zh_CN" else {})
            self.assertEqual(bool(CHINESE.search(page)), lang == "zh_CN")
        with mock.patch.object(i18n, "table", return_value={"a": "</script>\"<b>"}):
            page = i18n.page("{{a}}|@TEXTS@", "zh_CN")
        self.assertEqual(page, '&lt;/script&gt;&quot;&lt;b&gt;|{"a": "\\u003c/script>\\"\\u003cb>"}')

    def test_installer_brings_every_file(self):
        script = (ADDON / "install.sh").read_text(encoding="utf-8")
        command = re.search(r"\$\(cd \"\$here\" && (find hifi_abx .+?)\) (README.+?); do", script)
        found = subprocess.run(["bash", "-c", command[1]], cwd=ADDON, capture_output=True, text=True, check=True).stdout.split()
        wanted = {str(p.relative_to(ADDON)) for p in APP.rglob("*") if p.is_file() and p.parent.name != "__pycache__"}
        self.assertEqual(set(found), wanted)
        self.assertIn("hifi_abx/locale/zh_CN.json", wanted)
        self.assertEqual(command[2].split(), ["README.md", "README.zh-CN.md", "uninstall.sh"])

    def test_both_scripts_know_the_snippet_by_its_first_line(self):
        first = (ADDON / "deploy/nginx.conf").read_text(encoding="utf-8").splitlines()[0]
        for name in ("install.sh", "uninstall.sh"):
            self.assertIn(f"\nMARK='{first}'", (ADDON / name).read_text(encoding="utf-8"), name)


class PresetNameTest(unittest.TestCase):
    def test_same_names_as_the_console(self):
        tree = ast.parse((REPO / "web/dsp_app/presets.py").read_text(encoding="utf-8"))
        names = {n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "make_preset"}
        console = json.loads((REPO / "web/dsp_app/locale/zh_CN.json").read_text(encoding="utf-8"))
        self.assertEqual({n: TABLE.get(n, n) for n in i18n.PRESETS}, {n: console.get(n, n) for n in names})

    def test_built_in_names_follow_the_page_whichever_is_stored(self):
        for name in i18n.PRESETS:
            for stored in (name, TABLE[name]):
                shown = i18n.preset_name(stored)
                self.assertEqual((shown.show("en"), shown.show("zh_CN"), shown.show("")), (name, TABLE[name], name))

    def test_names_of_the_user_stay_as_typed(self):
        # Some are texts of the page as well, and one looks like a template.
        for name in ("mine", "我的方案", "Track", "曲目", "Bit-perfect 2", "{name} ({reason})", ""):
            self.assertEqual(i18n.preset_name(name), name)
            self.assertIsInstance(i18n.preset_name(name), str)


class LanguageTest(unittest.TestCase):
    def test_only_simplified_chinese_is_chinese(self):
        for value, lang in (("ZH_CN", "zh_CN"), ("EN", "en"), ("DE", "en"), ("ZH_TW", "en"), ("zh_cn", "en"), ("", "en")):
            self.assertEqual(i18n.Language(Speaker(value)).now(), lang)

    def test_english_until_known_and_the_last_known_during_an_outage(self):
        lms = Speaker(LmsError("down"))
        language = i18n.Language(lms)
        self.assertEqual(language.now(), "")
        self.assertEqual(i18n.Text("Track").show(language.now()), "Track")
        lms.value = "ZH_CN"
        self.assertEqual(language.now(fresh=True), "zh_CN")
        lms.value = LmsError("down")
        self.assertEqual(language.now(fresh=True), "zh_CN")

    def test_asked_once_in_a_while(self):
        lms = Speaker()
        language = i18n.Language(lms)
        for value in ("EN", LmsError("down")):  # an outage is not asked about every time either
            lms.value, lms.asked = value, 0
            with mock.patch.object(i18n.time, "monotonic", return_value=1000.0 + 1000 * isinstance(value, Exception)) as clock:
                for _ in range(20):
                    self.assertEqual(language.now(), "en")
                self.assertEqual(lms.asked, 1)
                clock.return_value += config.LMS_KEEP_SEC
                language.now()
                self.assertEqual(lms.asked, 2)

    def test_question_put_to_lms(self):
        with mock.patch.object(http.client, "HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            for result, lang in (({"_p2": "ZH_CN"}, "ZH_CN"), ({"_p2": None}, ""), ({}, "")):
                response.read.return_value = json.dumps({"result": result}).encode()
                self.assertEqual(Lms().language(), lang)
            sent = json.loads(connection.return_value.request.call_args.args[2])
        self.assertEqual(sent["params"], ["", ["pref", "language", "?"]])


class SentTextTest(Sandbox):
    """What was kept in one language arrives in the one that is set by then."""

    def setUp(self):
        super().setUp()
        self.speaker = Speaker()
        self.manager = session.Manager(self.lms)
        handler = type("H", (server.Handler,), {"manager": self.manager, "language": i18n.Language(self.speaker)})
        self.httpd = server.Server(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def ask(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        conn.request(method, path, body, {"Content-Type": "application/json"} if body else {})
        text = conn.getresponse().read().decode()
        conn.close()
        return text

    def test_reload_shows_a_new_language_at_once(self):
        for value, tag in (("EN", "en"), ("ZH_CN", "zh-CN"), ("EN", "en")):
            self.speaker.value = value
            self.assertIn(f'<html lang="{tag}"', self.ask("GET", "/"))
            asked = self.speaker.asked
            for _ in range(5):
                self.assertEqual(json.loads(self.ask("GET", "/api/state"))["lang"], tag)
            self.assertEqual(self.speaker.asked, asked)

    def test_page_is_not_told_a_language_nobody_knows(self):
        self.speaker.value = LmsError("down")
        self.assertIn('<html lang="en"', self.ask("GET", "/"))
        self.assertEqual(json.loads(self.ask("GET", "/api/state"))["lang"], "")

    def test_stored_messages_and_names(self):
        names = {"a": i18n.preset_name(OLD_NAME), "b": "我的 mix"}
        self.manager._test = session.Test(MAC, "P", "T", names, 10, 10, 0.0, phase="testing", rates={"a": 1, "b": 1})
        seen = {}
        for value in ("EN", "ZH_CN"):
            self.speaker.value = value
            self.ask("GET", "/")
            seen[value] = json.loads(self.ask("GET", "/api/state"))
        self.assertEqual([s["names"] for s in seen.values()], [{"a": NEW_NAME, "b": "我的 mix"}, {"a": OLD_NAME, "b": "我的 mix"}])
        self.manager._acted -= config.SESSION_IDLE_SEC + 1
        self.manager.tick()
        for value in ("EN", "ZH_CN"):
            self.speaker.value = value
            self.ask("GET", "/")
            notice = json.loads(self.ask("GET", "/api/state"))["notice"]
            self.assertEqual(bool(CHINESE.search(notice)), value == "ZH_CN")
            self.assertTrue(notice)

    def test_lists_and_errors(self):
        profiles = {"presets": {"a": {"name": NEW_NAME}, "b": {"name": OLD_NAME}, "c": {"name": "Track"},
                                "d": {"name": "D", "effects": {"wta_upsampler": {"enabled": True, "mode": "dsd512"}}}}}
        self.lms.players = lambda: [{"playerid": MAC, "name": "播放器", "connected": 0}]
        with mock.patch.object(catalog, "read_json", return_value=profiles):
            for value, name, reason, dsd in (("EN", NEW_NAME, "The player is not connected.", "DSD output"), ("ZH_CN", OLD_NAME, "播放器未连接。", "输出为 DSD")):
                self.speaker.value = value
                self.ask("GET", "/")
                options = json.loads(self.ask("GET", "/api/options"))
                self.assertEqual([p["name"] for p in options["presets"]], [name, name, "Track", "D"])
                self.assertEqual([p["why"] for p in options["presets"]], ["", "", "", dsd])
                self.assertEqual([(p["name"], p["why"]) for p in options["players"]], [("播放器", reason)])
                body = json.dumps({"player": MAC, "a": "a", "b": "b", "seconds": 10, "trials": 10})
                self.assertEqual(json.loads(self.ask("POST", "/api/start", body)), {"error": reason})
                with mock.patch.object(config, "MIN_FREE_BYTES", 2 * 1024**5), self.assertRaises(catalog.NotReady) as refused:
                    self.manager._prepare_files({}, {})
                self.assertIn(f"{2 * 1024**2} GiB", refused.exception.text.show("zh_CN" if value == "ZH_CN" else "en"))


if __name__ == "__main__":
    unittest.main()
