#!/usr/bin/env python3
"""The texts of the panel: English in the sources, and complete in every other language.

    python3 -m unittest tests.test_i18n
"""

import json
import re
import shutil
import subprocess
import sys
import unittest

from tests import texts

sys.path.insert(0, str(texts.REPO / "web"))
from dsp_app import i18n  # noqa: E402

SCRIPT = (texts.APP / "static/zh_CN.js").read_text(encoding="utf-8")
PAGE = json.loads(SCRIPT.removeprefix("window.HIFI_LOCALE = ").rstrip().removesuffix(";"))
BUTTON = texts.PLUGIN / "HTML/EN/plugins/HiFiDSPCaps/html/dsp-button.js"
# Names that these files once had on disk. They are compared with what is stored, never shown.
STORED = ('"Meridian · Apodizing 消振铃"', '"Meridian · Apodizing 无前振铃"', '"OTL 阻尼 & HD 820 校准"')


def slots(text):
    return sorted(re.findall(r"\{\w+\}", text))


def button_table():
    return dict(re.findall(r'^    "([^"]+)": "([^"]+)",?$', BUTTON.read_text(encoding="utf-8"), re.M))


class TextTest(unittest.TestCase):
    def test_sources_are_english(self):
        files = [p for p in (*texts.APP.rglob("*.py"), *texts.APP.glob("static/*.*"), *(texts.REPO / "scripts/hifi_pipeline").glob("*.py"),
                             *(texts.REPO / "scripts/hifi_lufs").glob("*.py"), *texts.PLUGIN.glob("*.pm"), texts.REPO / "configs/effects.json") if p.name != "zh_CN.js"]
        self.assertGreater(len(files), 40)
        for path in files:
            source = path.read_text(encoding="utf-8")
            for known in STORED:
                source = source.replace(known, "")
            self.assertEqual([line for line in source.splitlines() if texts.CHINESE.search(line)], [], path.name)

    def test_every_text_has_its_chinese(self):
        server = i18n.table("zh_CN")
        for wanted, table in (({**texts.frame(), **texts.server(), **texts.shipped()}, server), (texts.page(), PAGE)):
            # What is the same in both languages, such as the name of a machine, is not in the table.
            self.assertEqual([t for t in table if t not in wanted], [], "no longer used")
            for text, where in wanted.items():
                with self.subTest(text, where=where):
                    shown = table.get(text, "")
                    if not shown:
                        self.assertNotRegex(re.sub(r"\{\w+\}", "", text), r"[a-z]{3,} [a-z]{3,}", "has no Chinese")
                        continue
                    self.assertEqual(slots(shown), slots(text))
                    self.assertRegex(shown, texts.CHINESE)
            self.assertEqual(len(set(table.values())), len(table), "two texts have the same Chinese")

    def test_texts_can_stand_where_they_are_put(self):
        for text in (*texts.page(), *PAGE.values()):
            self.assertNotRegex(text, r'["<>&]', "goes into HTML as it is")
        for text in texts.frame():
            self.assertNotRegex(text, r"""["'<>&]""", "goes into a script of the page as well")

    def test_messages_and_hints_end_without_a_full_stop(self):
        def stops(text):
            return re.sub(r"(?<=[^}][.。])\{\w+\}$", "", text).removesuffix("freq.").endswith((".", "。"))  # what is put in at the end may be nothing

        listening = json.loads((texts.REPO / "addons/abx/hifi_abx/locale/zh_CN.json").read_text(encoding="utf-8"))
        plugin = {text["EN"]: text["ZH_CN"] for key, text in texts.plugin_strings().items() if not key.endswith("_DESC")}
        ends = [text for table in (PAGE, i18n.table("zh_CN"), button_table(), listening, plugin) for text, shown in table.items()
                if text not in texts.shipped() and (stops(text) or stops(shown))]
        # Only what an effect does, and the two that another sentence follows.
        self.assertEqual([text.split(";")[0].split(" first")[0] for text in ends], ["Save failed", "Click “Recheck”"])

    def test_names_are_shown_in_the_language_of_the_page_whichever_is_stored(self):
        table = i18n.table("zh_CN")
        self.addCleanup(i18n.use, "en")
        for name, where in texts.shipped().items():
            what = "preset" if where == "presets.py" else "effect"
            for lang, meant in (("zh_CN", table.get(name, name)), ("en", name)):
                i18n.use(lang)
                self.assertEqual([i18n.shipped(name, what), i18n.shipped(table.get(name, name), what)], [meant] * 2)
        i18n.use("zh_CN")
        for name, once in i18n.table("zh_CN.stored").items():  # the Chinese of earlier releases
            self.assertNotEqual(once, table[name])
            self.assertEqual(i18n.shipped(once), table[name])
        for name in ("mine", "Players", "Room correction", "Linear phase"):  # the user's own, of which the page uses some for other things
            self.assertEqual(i18n.shipped(name, "preset"), name)
        self.assertEqual(i18n.shipped("Players"), "Players")

    def test_frame_of_the_page(self):
        self.addCleanup(i18n.use, "en")
        frame = (texts.APP / "static/index.html").read_text(encoding="utf-8")
        for lang, chinese in (("en", False), ("zh_CN", True)):
            i18n.use(lang)
            page = i18n.fill(frame)
            self.assertNotIn("{{", page)
            self.assertEqual(bool(texts.CHINESE.search(page)), chinese)

    def test_strings_of_the_plugin(self):
        strings = texts.plugin_strings()
        used = set()
        for path in (*texts.PLUGIN.glob("*.pm"), *texts.PLUGIN.rglob("*.html"), texts.PLUGIN / "install.xml"):
            used |= set(re.findall(r"PLUGIN_HIFIDSPCAPS\w*", path.read_text(encoding="utf-8")))
        self.assertEqual(set(strings), used)
        for key, text in strings.items():
            self.assertEqual(list(text), ["EN", "ZH_CN"], key)
            self.assertNotRegex(text["EN"], texts.CHINESE)
            self.assertRegex(text["ZH_CN"], texts.CHINESE)

    def test_button_of_the_toolbar(self):
        source = BUTTON.read_text(encoding="utf-8")
        table = button_table()
        body = source[source.index("function say("):]
        self.assertGreater(len(table), 30)
        for text, shown in table.items():
            self.assertIn(f'"{text}"', body)
            self.assertEqual(slots(text), slots(shown))
        self.assertNotRegex(body, texts.CHINESE)
        self.assertEqual(set(re.findall(r'say\("([^"]+)"', body)) - set(table), set())

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_page_takes_the_table(self):
        code = "globalThis.window = {}; const fs = require('fs'); const run = f => (0, eval)(fs.readFileSync(process.argv[1] + '/' + f, 'utf8') + '; globalThis.tr = tr;');" \
               "if (process.argv[2]) (0, eval)(fs.readFileSync(process.argv[1] + '/zh_CN.js', 'utf8')); run('i18n.js'); console.log(JSON.stringify(tr(process.argv[3], {file: 'x'})))"
        text, shown = next((t, s) for t, s in PAGE.items() if slots(t) == ["{file}"])
        for lang, meant in (("", text), ("zh_CN", shown)):
            out = subprocess.run(["node", "-e", code, str(texts.APP / "static"), lang, text], capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(out), meant.replace("{file}", "x"))


if __name__ == "__main__":
    unittest.main()
