#pragma once

#include "shellac_record.hpp"

namespace brand_dsp::shellac {

// Acoustic responses fitted from Frithjof Vollmer & Boris-Alexander Bolles (2024),
// In Search of the ‘Phonograph Effect’, https://doi.org/10.5281/zenodo.10493795,
// CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Close-mic magnitudes
// smoothed and fitted to minimum-phase sections. Low-frequency extensions inferred.
//
// The needle and sound box (or electrical pickup) drive the horn throat (or output
// pentode), whose products see the remaining bandwidth of the horn or cabinet.
struct Player {
    Curve pickup, speaker;
    double even = 0, compression = 0, throat = 0, last = 0;

    void configure(double rate, Era era, const std::string& needle) {
        pickup.at.H = speaker.at.H = rate;
        // EMG Xb, emgmark7.com/dish.html fig.4: soft against loud steel. Midpoint
        // inferred. Keep the tilt, match loudness, and let the stronger needle drive harder.
        const int steel = needle == "soft" ? -1 : needle == "loud" ? 1 : 0;
        if (steel) {
            pickup.shelf(2456, 5.52 * steel);
            pickup.bell(1176, 1.095, -0.62 * steel);
            pickup.bell(3887, 1.294, 1.28 * steel);
        }
        // Whole-machine responses. Partition at the diaphragm/pentode inferred. Edie
        // (1998) reports 4.2-6.3% THD at the mica, without drive level. RCA manual
        // p.107: 6F6 rated at 8% at 3.2 W. The curves and operating points below are
        // inferred, below rated output at normal programme level.
        if (era == Era::Acoustic) {
            // Median of seven external horns (Vollmer & Bolles, Zenodo 10493795),
            // Wilson & Webb fig.26, Maxfield & Harrison fig.20 B, Woodward & Halter
            // fig.9 (velocity basis) and DAGA 2018 fig.3. Below 200 Hz inferred.
            pickup.hp(532.56, 0.6844);
            speaker.sections.push_back(speaker.at.hp(278.78));
            speaker.bell(444.76, 2.7026, -3.96);
            speaker.bell(627.51, 2.2883, -5.93);
            speaker.bell(1320.47, 1.9588, 5.54);
            // HMV #1, close, at 1157 and 2616 Hz. Heights between this specimen and
            // the seven external horns inferred, Q reduced for the loaded diaphragm.
            speaker.bell(1157, 5.5, 1.3);
            speaker.bell(2616, 5, 1.5);
            speaker.bell(1498.61, 2.4383, -2.91);
            speaker.bell(2774.17, 1.506, -3.54);
            speaker.lowpass(2830, 6);
            even = 0.0085;
            compression = 0.0015;
        } else if (era == Era::Orthophonic) {
            // HMV 163, Vollmer & Bolles #11, close mic. Below 200 Hz inferred from
            // Wilson & Webb fig.26 and the 115 Hz horn limit (M&H fig.20 A).
            pickup.hp(141.12, 0.3045);
            speaker.hp(147.32, 0.7916);
            speaker.hp(131.85, 2.1336);
            speaker.bell(113.68, 3.4452, 7.93);
            pickup.bell(422.2, 0.8784, -4.93);
            speaker.bell(638.02, 4.2371, -2.62);
            speaker.bell(861.26, 2.3916, 1.7);
            speaker.bell(1697.29, 3.6959, 5.03);
            speaker.bell(2107.65, 0.9713, -7.65);
            speaker.bell(3642.76, 2.4003, -3.96);
            speaker.lowpass(3600, 6);
            even = 0.0042;
            compression = 0.00085;
        } else {
            // 1939 crystal pickup (Woodward & Halter fig.12, converted from a 500 Hz
            // turnover to velocity), Olney fig.4 open cabinet and Chinn & Eisenberg fig.1
            // narrow. Half the cabinet excess at 140 Hz, inferred for other placements.
            speaker.hp(91.24, 0.9429);
            pickup.shelf(1011.3, -21.89);
            speaker.bell(135.98, 3.3056, 7.56);
            speaker.bell(196.61, 4.4033, 2.37);
            speaker.bell(357.78, 2.818, 5.54);
            speaker.bell(492.22, 4.1056, -2.47);
            speaker.bell(582.69, 2.3295, 3.14);
            pickup.bell(1274.25, 4.4115, -1.19);
            pickup.bell(2233.4, 2.0235, -1.78);
            pickup.bell(4178.63, 3.5534, 7.6);
            pickup.sections.push_back(pickup.at.lp2(5208.93, 2.7611));
            speaker.sections.push_back(speaker.at.lp2(3906.04, 0.5875));
            speaker.sections.push_back(speaker.at.lp2(3685.47, 0.7124));
            even = 0.0019;
            compression = 0.0014;
        }
        // Kolbrek, audioXpress (2008) eq.33: at 5 cm/s RMS the 1 kHz second harmonic
        // is at most 1.04% if all power enters the throat. Inferred 70% pressure.
        if (era != Era::Radio) throat = 0.0073 * rate / (2 * PI * 1000 * std::sqrt(50.0));
        const double drive = db2lin(steel * 1.5);
        even *= drive;
        throat *= drive;
        compression *= drive * drive;
        pickup.normalise();
        speaker.normalise();
    }

    double power(Complex z) const noexcept { return pickup.power(z) * speaker.power(z); }

    void play(double* x, size_t n) noexcept {
        pickup.run(x, n);
        for (size_t i = 0; i < n; ++i) {
            // Unity slope at rest. The asymmetric part of the diaphragm is predominantly
            // second harmonic. The air term is proportional to d(pressure^2)/dt.
            const double v = x[i];
            const double s = v / std::sqrt(1 + compression * v * v);
            const double square = s * s;
            x[i] = s + even * square + throat * (square - last);
            last = square;
        }
        speaker.run(x, n);
    }
};

} // namespace brand_dsp::shellac
