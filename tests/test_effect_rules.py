#!/usr/bin/env python3
"""The rules of the effects: what effect_rules.json may hold, and whether the pipeline, the plug-in and the page read it alike.

    python3 -m unittest tests.test_effect_rules
"""

import json
import random
import re
import shutil
import subprocess
import unittest

from tests.test_effect_schema import REPO, run_perl
from hifi_pipeline import effect_rules as rules

PERL = r"""
use strict; use warnings; use JSON::PP;
use Plugins::HiFiDSPCaps::EffectRules;
my $js = JSON::PP->new->utf8(1)->canonical(1)->allow_nonref(1);
local $/; my $cases = $js->decode(<STDIN>);
print $js->encode([map {
    my $fx = $_;
    my %read = map { $_ => _readSettings($_, $fx->{$_}) } keys %$fx;
    { valid => { map { $_ => $read{$_} ? 1 : 0 } keys %$fx },
      acts  => { map { my $f = $_; $f => [map { $read{$f} && _isOn($fx, $f) && !_isIdle($f, $read{$f}, $_) ? 1 : 0 } (0, 36000, 44100, 80000, 96000)] } keys %$fx },
      fatal => _hasRuntimeFatalConflict($fx, ['sox_chain']) }
} @$cases]);
"""
NODE = """const fs = require('fs'), [, dir, rules] = process.argv;
const page = new Function(`const RULES = ${fs.readFileSync(rules, 'utf8')}; ${fs.readFileSync(dir + '/effect_rules.js', 'utf8')}; return {acts, conflictsOf, withoutConflicts};`)();
console.log(JSON.stringify(JSON.parse(fs.readFileSync(0, 'utf8')).map(effects => {
  const p = {effects}, acts = Object.fromEntries(Object.keys(effects).map(id => [id, [0, 36000, 44100, 80000, 96000].map(rate => +page.acts(p, id, rate))]));
  const save = page.conflictsOf(p, ['sox_chain']).map(([rule, used]) => [rule.text, used]);
  page.withoutConflicts(p, ['sox_chain']);
  return {acts, save, left: page.conflictsOf(p, ['sox_chain']).length};
})));"""
ODD = [0, 1, -1, 0.0, -0.0, 1.0, 1e-9, 1.1e-9, 5e-6, 5.1e-6, 0.25, 0.24999999999999997, 15, 15.0, "1", "", "off", True, False, None, [], {}, 1e300, 10**400]
NAMES = ["nope", "style:x", "style:-x", "style:" + "a" * 33, "a.wav", "a..b.wav", "ä.wav", "A-1.WAV", "a.wav\n", "hd820", "hd650-oem", "Hd650"]


def tried(d: dict) -> list:
    """Values that are allowed, at a limit, or wrong."""
    if "count" in d:
        flat = d["default"]
        return [flat, flat[1:], [0] * d["count"], "x", *([*flat[:3], x, *flat[4:]] for x in (*d["range"], d["range"][1] + 0.01, 0.25, -0.25, 0.24999999999999997, 0.3, "1", True, None))]
    if limits := d.get("range") or d.get("whole"):
        lo, hi = limits
        return [lo, hi, float(lo), float(hi), lo - 0.001, hi + 0.001, lo - 1, hi + 1, (lo + hi) / 2, (lo + hi) // 2, *ODD]
    return [*d.get("one_of", []), *NAMES, *ODD]


def allowed(d: dict) -> list:
    def fits(v):
        try:
            return rules.value(d, v, "") is not None
        except rules.RuleError:
            return False
    return [v for v in tried(d) if fits(v)]


def cases() -> list[dict]:
    rnd, every = random.Random(7), list(rules.EFFECTS)
    good = {fid: {key: allowed(d) for key, d in effect["settings"].items()} for fid, effect in rules.EFFECTS.items()}

    def some(fid: str) -> dict:
        return {"enabled": rnd.random() < 0.9, **{key: rnd.choice(good[fid][key]) for key in good[fid] if rnd.random() < 0.5}}

    out = [{fid: {**st, **more}} for fid in every for st in ({"enabled": True}, {"enabled": False}, {}, {"enabled": 1}, {"enabled": None}) for more in ({}, {"surprise": 1})]
    out += [{fid: {"enabled": on, key: v}} for fid, effect in rules.EFFECTS.items() for key, d in effect["settings"].items() for v in tried(d) for on in (True, False)]
    out += [{a: some(a), b: some(b)} for a in every for b in every if a < b for _ in range(4)]
    return out + [{fid: some(fid) for fid in rnd.sample(every, rnd.randint(1, 8))} for _ in range(3000)]


class RulesFileTest(unittest.TestCase):
    def sentences(self):
        for fid, effect in rules.EFFECTS.items():
            for sentence in (effect.get("idle"), effect.get("pcm_only")):
                if sentence and sentence != "always":
                    yield fid, sentence, effect["settings"]
            for d in effect["settings"].values():
                for sentence in (d.get("when"), d.get("omit"), d.get("needed"), *d.get("only", {}).values()):
                    if sentence:
                        yield fid, sentence, effect["settings"]
        for rule in rules.RULES["conflicts"]:
            if "if" in rule:
                yield "conflicts", rule["if"], {f"{fid}.{key}": d for fid, effect in rules.EFFECTS.items() for key, d in effect["settings"].items()}

    def test_every_word_is_known(self):
        self.assertEqual(list(rules.RULES), ["preset", "names", "effects", "groups", "conflicts"])
        for fid, effect in rules.EFFECTS.items():
            self.assertLessEqual(set(effect), {"engine", "option", "settings", "idle", "headroom", "pcm_only", "stereo"}, fid)
            self.assertIs(effect.get("stereo", True), True, fid)
            for key, d in effect["settings"].items():
                with self.subTest(fid, key=key):
                    self.assertLessEqual(set(d), {"default", "range", "whole", "one_of", "or_name", "count", "when", "omit", "only", "needed", "above"})
                    self.assertEqual(("range" in d) + ("whole" in d) + ("one_of" in d or "or_name" in d) + isinstance(d["default"], bool), 1)
                    self.assertIn(d.get("or_name"), (None, *rules.RULES["names"]))
                    self.assertLessEqual({*d.get("only", ()), *d.get("above", ())}, {*map(str, d.get("one_of", ()))})
        for rule in rules.RULES["conflicts"]:
            self.assertLessEqual(set(rule), {"at", "sides", "if", "needs", "without", "text"})
            self.assertIn(rule.get("at"), (None, "save", "play"))
            self.assertEqual("text" in rule, rule.get("at") != "play")
            for name in (*(name for side in rule["sides"] for name in side), rule.get("needs", "brir"), rule.get("without", "brir")):
                self.assertIn(name, (*rules.EFFECTS, *rules.RULES["groups"], "stages"))

    def test_every_sentence_can_be_read(self):
        found = 0
        for where, sentence, settings in self.sentences():
            with self.subTest(where, sentence=sentence):
                for test in re.split(" and | or ", sentence):
                    left, op, right, *more = test.split(" ")
                    d = settings[left]
                    if op in ("=", "!="):  # each word is one of the choices
                        told = {str(c).lower() for c in d.get("one_of", [True, False] if isinstance(d["default"], bool) else ())}
                        self.assertTrue(set(right.split(",")) <= told or {"whole", "range", "or_name"} & set(d), test)
                    else:
                        self.assertIn(op, ("<", "<=", ">", ">=", "~"))
                        self.assertTrue(right in settings or float(right) is not None)
                        self.assertEqual([sign in "+-" and float(term) is not None for sign, term in zip(more[::2], more[1::2])], [True] * (len(more) // 2))
                found += 1
        self.assertGreater(found, 50)

    def test_defaults_are_allowed_by_their_own_rules(self):
        for fid, effect in rules.EFFECTS.items():
            usual = {key: d["default"] for key, d in effect["settings"].items()}
            self.assertEqual([rules.read(fid, {}), rules.heard(fid, {})], [usual] * 2, fid)
            self.assertEqual([type(v) for v in rules.read(fid, {}).values()], [type(v) for v in usual.values()], fid)


class ReadersTest(unittest.TestCase):
    """The pipeline and the console read the file in Python, the plug-in in Perl, the page in JavaScript."""

    @classmethod
    def setUpClass(cls):
        cls.cases, cls.told = cases(), []
        for fx in cls.cases:
            told = {"valid": {}, "acts": {}}
            for fid, st in fx.items():
                try:
                    p = rules.read(fid, st)
                    told["valid"][fid], told["acts"][fid] = 1, int(st.get("enabled") is True and not rules.idle(fid, p))
                except rules.RuleError:
                    told["valid"][fid], told["acts"][fid] = 0, 0
            cls.told.append(told)

    def test_plug_in(self):
        refused = 0
        for fx, told, perl in zip(self.cases, self.told, run_perl("", self.cases, PERL)):
            self.assertEqual(perl["valid"], told["valid"], fx)
            self.assertEqual({fid: at[0] for fid, at in perl["acts"].items()}, told["acts"], fx)
            if all(told["valid"].values()):
                fatal = any("without" not in rule for rule, _ in rules.conflicts(fx, ["sox_chain"], "play"))
                self.assertEqual(bool(perl["fatal"]), fatal, fx)
                refused += fatal
        self.assertGreater(refused, 300)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_page(self):
        valid = [(fx, told) for fx, told in zip(self.cases, self.told) if all(told["valid"].values())]
        out = subprocess.run(["node", "-e", NODE, str(REPO / "web/dsp_app/static"), str(REPO / "scripts/hifi_pipeline/effect_rules.json")],
                             input=json.dumps([fx for fx, _ in valid]).encode(), capture_output=True, check=True).stdout
        plugin = run_perl("", [fx for fx, _ in valid], PERL)
        refused = 0
        for (fx, told), node, perl in zip(valid, json.loads(out), plugin):
            self.assertEqual({fid: at[0] for fid, at in node["acts"].items()}, told["acts"], fx)
            self.assertEqual(node["acts"], perl["acts"], fx)
            save = [[rule["text"], used] for rule, used in rules.conflicts(fx, ["sox_chain"], "save")]
            self.assertEqual([node["save"], node["left"]], [save, 0], fx)
            self.assertLessEqual(bool(perl["fatal"]), bool(save), fx)  # what does not play cannot be stored
            refused += bool(save)
        self.assertGreater(refused, 1000)


if __name__ == "__main__":
    unittest.main()
