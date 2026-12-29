#!/usr/bin/env python3
"""The reverberation of the synthetic rooms. Needs numpy and the binary (HYPER_SINC, else the installed one).

    HYPER_SINC=/path/to/hyper-sinc python3 -m unittest tests.test_engine_rooms
"""

import unittest

from tests.test_engine import EngineTest, np


class DecayTest(EngineTest):
    def swell(self, room):
        """Relative strength of a 62.5 Hz swell in the energy from 40 to 200 ms, the exponential decay taken out."""
        fs, frame, frames = 48000, 768, 10  # the noise is made in frames of 16 ms
        h = self.impulses("--brir", f"{room},1,1,30", "--brir-head", "ku100", fs=fs).reshape(4, -1)
        start = int(np.argmax(np.abs(h[0]) > 0.2 * np.abs(h[0]).max())) + fs // 25
        spec, f, total = np.fft.rfft(h), np.fft.rfftfreq(h.shape[1], 1 / fs), 0
        for low in 250 * 2 ** (np.arange(12) / 2):
            band = np.fft.irfft(spec * ((f >= low) & (f < low * 2**0.5)), h.shape[1])[:, start:start + frames * frame]
            energy = (band.reshape(4, frames * 16, -1) ** 2).sum(2)
            for path in energy:
                level = np.log(path.reshape(frames, 16).mean(1))
                decay = np.polyval(np.polyfit(16 * np.arange(frames) + 7.5, level, 1), np.arange(16 * frames))
                total += (path * np.exp(-decay)).reshape(frames, 16).sum(0) * low**0.5
        return abs(np.fft.fft(total)[1]) / total.sum() * 2

    def test_reverberation_dies_away_smoothly(self):
        swells = {room: self.swell(room) for room in ("studio_nearfield", "reference_room", "jazz_salon")}
        self.assertLess(np.mean(list(swells.values())), 0.05, swells)  # 0.4 dB from crest to trough


if __name__ == "__main__":
    unittest.main()
