#!/usr/bin/env python3
"""The output rate and the readings on the page are those of the pipeline for every rate of a file, also for one that FLAC cannot hold
or whose multiples are between the rates of the player. Needs what test_live_text does.

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_unusual_rates
"""

import itertools
import shutil
import unittest

from tests import test_live_text, test_pipeline
from hifi_pipeline import config_routing, effect_resolver, effect_rules, route_plan

RATES = (8000, 11025, 16000, 22050, 32000, 44056, 44100, 47952, 48000, 64000, 65535, 65537, 80005, 88112, 88115, 88200, 95904, 96000, 176400, 192000, 352800, 384000, 705600, 768000)
CAPS = (32000, 44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)


@unittest.skipUnless(test_pipeline.READY and test_live_text.live_api and shutil.which("node"), "needs aiohttp, numpy, FFmpeg, Node and a hyper-sinc binary")
class UnusualRateTest(unittest.TestCase):
    track, command, setUp, played = (vars(test_live_text.LiveTextTest)[name] for name in ("track", "command", "setUp", "played"))

    def test_the_page_arrives_at_the_rate_that_the_pipeline_chooses(self):
        cases, want = [], []
        for rate, cap, mode, channels in itertools.product(RATES, CAPS, ("pcm192", "pcm384", "pcm768", "dsd256", "dsd512"), (2, 6)):
            base = 44100 if rate in (11025, 22050) or rate % 44100 == 0 else 48000
            dsd = {"dsd256": 8, "dsd512": 16}.get(mode, 99) * base <= cap and channels == 2
            out = "dsf" if dsd else "wav" if mode == "pcm768" and channels == 2 else "flc"
            effects = {"wta_upsampler": {**effect_rules.read("wta_upsampler", {}), "mode": mode, "enabled": True}}
            plan = route_plan.compute_route_plan(
                effect_resolver.ResolvedEffects(on={"wta_upsampler": effects["wta_upsampler"]}), raw_rate=rate, detected_fmt="wav", in_fmt="wav", out_fmt=out,
                in_bits=24, src_channels=channels, player_max_rate=cap, headroom_db=-4.5)
            cases.append([{"effects": effects}, plan.dec_rate, {"maxRate": cap, "allChannels": channels > 2}])
            want.append(plan.out_rate)
        got = test_live_text.page("cases => cases.map(([p, rate, player]) => resolvePreviewAnalogPlan(p, rate, player).Fo)", cases)
        self.assertEqual([(case, a, b) for case, a, b in zip(cases, got, want) if a != b], [])

    def test_the_limits_of_the_two_families_of_rates(self):
        cases = [(cd, limit) for cd in (True, False) for limit in (*CAPS, 8000, 44099, 47999, 191999, 200000, 1536000)]
        got = test_live_text.page("cases => cases.map(([cd, limit]) => familyRateCap(cd, limit))", cases)
        self.assertEqual(got, [config_routing.family_rate_cap(*case) for case in cases])

    def test_the_readings_of_a_file_whose_rate_flac_cannot_hold(self):
        for self.RATE in (88112, 95904):
            for loudness in ({}, {"loudness_match": {"track_mode": "album"}}):
                with self.subTest(rate=self.RATE, loudness=loudness):
                    route, telemetry = self.played({"wta_upsampler": {"mode": "pcm192", "taps": 262144}, **loudness})
                    self.assertEqual([route["source_rate"], route["dec_rate"], route["out_rate"], telemetry["loudness_method"]], [self.RATE, 96000, 192000, "pcm_v2_native"])
        # No other file is measured at a rate that is not that of the decoder.
        told = {"in_fmt": "wav", "out_fmt": "flc", "dec_rate": 96000, "loudness_cache": "off", "loudness_miss_reason": "", "loudness_prevent_clipping": False, "headroom_db": -4.5}
        read = {"loudness_track_gain_db": 0, "loudness_dsp_gain_db": 0, "loudness_total_gain_db": 0}
        for raw, method, more, good in ((88112, "pcm_v2_native", {}, True), (88112, "pcm_v2_native", {"out_fmt": "wav"}, False), (192000, "pcm_v2_native", {}, False), (0, "pcm_v2_ar48000", {}, False)):
            state = {**told, **more, "raw_rate": raw, "measured_rate": raw, "loudness_method": method}
            self.assertEqual(test_live_text.live_api._validate_and_sanitize_telemetry(read, state)[0] is not None, good, (raw, more))


if __name__ == "__main__":
    unittest.main()
