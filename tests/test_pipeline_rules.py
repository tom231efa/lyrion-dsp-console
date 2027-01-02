#!/usr/bin/env python3
"""What the pipeline makes of the effects of a preset: what it refuses, what it leaves out, and what the engine is told.

    python3 -m unittest tests.test_pipeline_rules
"""

from pathlib import Path
import tempfile
import unittest

from tests.test_effect_schema import ON, accepted, effect_resolver, pipe_constants, resolve


def command(effects: dict, catalog: list[dict] | None = None) -> dict[str, str]:
    """The options of the engine for a track at 44.1 kHz."""
    fx = effect_resolver.resolve_active_effects(effects, catalog or pipe_constants.FALLBACK_EFFECTS, "", "", False, 44100, False)
    _program, *told = effect_resolver.build_hyper_sinc_cmd(fx, "p", 44100, 44100, 1, 32, "flc", -4.5)
    return dict(zip(told[::2], told[1::2], strict=True))


class RefusedTest(unittest.TestCase):
    def test_one_record_at_a_time(self):
        """The engine would end with an error instead, and nothing would play."""
        for other in ("turntable_vinyl", "analog_tape"):
            self.assertRaisesRegex(ValueError, other, resolve, {"shellac_78": ON, other: ON})
            self.assertTrue(accepted(resolve, {"shellac_78": ON, other: {"enabled": False}}))
        self.assertTrue(accepted(resolve, {"shellac_78": ON, "analog_tape": {**ON, "mix": 0.0}}))

    def test_an_unknown_effect_counts_only_while_it_is_on(self):
        """Such as one of a later version, or of the user's own that the catalogue has lost."""
        for off in ({}, {"enabled": False}, {"enabled": False, "amount": 3}):
            self.assertEqual(resolve({"from_later": off, "tube_300b": ON}), resolve({"tube_300b": ON}))
        for refused in (ON, {"enabled": 1}, None):
            self.assertFalse(accepted(resolve, {"from_later": refused}), refused)

    def test_unknown_settings_of_the_programs_ahead_of_the_engine_do_no_harm(self):
        """Presets with them play today. The console and the plug-in do refuse them."""
        for fid in ("camilladsp", "sox_chain"):
            self.assertTrue(accepted(resolve, {fid: {**ON, "surprise": 1}, "tube_300b": ON}))
            self.assertFalse(accepted(resolve, {fid: {"enabled": None}}))
        self.assertFalse(accepted(resolve, {"tube_300b": {**ON, "surprise": 1}}))


class CatalogueTest(unittest.TestCase):
    """What the user's own list of effects has to say."""

    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.box = Path(box.name)

    def test_the_usual_values_do_not_come_from_the_catalogue(self):
        """But for an equaliser without a mode: up to version 13 a preset relied on that. The console writes it down."""
        rules = self.box / "peq.txt"
        rules.write_text("Filter 1: ON PK Fc 100 Hz Gain 6 dB Q 2\n")
        for given, st, mode in (("linear", {}, "linear"), ("linear", {"mode": "minimum"}, "minimum"), ("loud", {}, "minimum"), (None, {}, "minimum"), (["linear"], {}, "minimum")):
            with self.subTest(given=given, st=st):
                catalog = [{"id": "crossfeed", "engine": "builtin_crossfeed", "options": {"default": "high"}},
                           {"id": "peq", "engine": "builtin_peq", "config": {"file": str(rules)}, "options": {"default": given}}]
                told = command({"crossfeed": ON, "peq": {**ON, **st}}, catalog)
                self.assertEqual((told["--crossfeed"], told["--peq"], told["--peq-mode"]), ("low", str(rules), mode))


if __name__ == "__main__":
    unittest.main()
