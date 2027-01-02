#pragma once

// Physical description of the virtual listening rooms: geometry, frequency-dependent wall reflection scaled to a
// target reverberation time, loudspeaker directivity, and the statistical reverberant energy they imply.

#include "hrtf_table.hpp"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace brir {

constexpr double kPi = std::numbers::pi;
constexpr double kSoundSpeed = 343.0;

constexpr std::array<double, 8> kBands = {125, 250, 500, 1000, 2000, 4000, 8000, 16000};
using Bands = std::array<double, 8>;

struct RoomModel {
    const char* id;
    double x, y, z;       // m
    double ry, rz;        // listener position (m) from rear wall and floor
    double dist;          // loudspeaker distance (m)
    double rt60;          // mid-band target (s)
    double reverb_db;     // trim of the reflected energy against the physical prediction, except for the first scattering
    double rough[3];      // walls, floor, ceiling: frequency (Hz) from which they scatter 40 % of the reflected energy
    bool seats;           // rows of seats instead of a carpet
    int seed;             // of everything random in the room
    Bands decay;          // reverberation time that the surfaces alone would give, relative to the mid band
    // Off the centre line so paired reflections of mono material do not reach both ears identically.
    double listener_x = 0.44;  // fraction of room width
    double reflection_hp = 90.0; // Hz, keep room modes out of the bass
    double mixing_times = 1.3; // end of transition to the diffuse field
    bool reference = false;
    double diffuse_trim_db = 0.0; // relative to the mirror images
};

// Decay: WDR broadcasting house, measured with a 110-point array (Stade, Bernschuetz & Ruehl 2012, zenodo.3930833), air
// absorption taken out: CR1, CR7, small studio, mean of the small and large studio.
// Reference: CR7 main rectangle and listening height (Fig. 4, Tables 1–2). The decay fit
// includes the KU100 octave T20. Surface split and early/diffuse balance are inferred.
constexpr std::array<RoomModel, 4> kRooms = {{
    {"studio_nearfield", 5.2,  6.6,  3.0,  2.6, 1.22,  1.35, 0.25, 4.5, {1000, 1000, 2000}, false, 35, {1.17, 1.02, 1.01, 0.99, 1.02, 1.06, 1.06, 1.10}},
    {"reference_room",   7.26, 7.33, 2.90, 3.60, 1.27, 3.10, 0.25, 0.4, {1250, 2500, 1200}, false, 16,
                          {1.72, 0.75, 1.01, 1.00, 1.09, 1.36, 1.42, 1.97}, 0.475, 165.0, 0.92, true, -0.85},
    {"jazz_salon",       8.4, 11.2,  3.8,  4.1, 1.21,  3.20, 0.45, 0.0, {1000, 1500, 1000}, false, 24, {0.85, 0.97, 0.96, 1.04, 1.01, 0.97, 0.99, 1.00}},
    {"concert_hall",    22.0, 34.0, 13.0, 13.0, 1.30, 10.00, 1.20, 1.0, {1000, 1000, 1000}, true, 11, {0.83, 0.96, 0.97, 1.03, 1.03, 0.95, 0.99, 1.00}},
}};

inline int parse_room_id(const std::string& s) noexcept {
    for (size_t i = 0; i < kRooms.size(); ++i) {
        if (s == kRooms[i].id) return static_cast<int>(i);
    }
    return -1;
}

namespace room {

using hrtf::kNodes;
using hrtf::Nodes;

template <size_t N>
inline double log_interp(const std::array<double, N>& f, const std::array<double, N>& v, double x) noexcept {
    if (x <= f.front()) return v.front();
    for (size_t i = 1; i < N; ++i) {
        if (x <= f[i]) return v[i - 1] + (v[i] - v[i - 1]) * std::log(x / f[i - 1]) / std::log(f[i] / f[i - 1]);
    }
    return v.back();
}

// Two-way monitor: level drop at 180 degrees, and the exponent that shapes the drop towards the front.
struct Directivity {
    double rear_db = 0.0, shape = 1.0;

    Directivity() = default;
    explicit Directivity(double f) noexcept
        : rear_db(log_interp(kBands, {1.5, 5.0, 9.0, 13.0, 16.5, 20.0, 24.0, 28.0}, f)),
          shape(log_interp(kBands, {1.0, 1.0, 1.0, 1.0, 0.9, 0.78, 0.65, 0.58}, f)) {}

    double db(double cos_angle) const noexcept {
        return -rear_db * std::pow(std::clamp(0.5 * (1.0 - cos_angle), 0.0, 1.0), shape);
    }
    // Power radiated over the sphere relative to an omnidirectional source with the same on-axis level.
    double power() const noexcept {
        constexpr int kSteps = 64;
        double sum = 0.0;
        for (int i = 0; i < kSteps; ++i) sum += std::pow(10.0, 0.1 * db(-1.0 + 2.0 * (i + 0.5) / kSteps));
        return sum / kSteps;
    }
};

inline double air_db_per_m(double f) noexcept {
    const double k = f / 1000.0;
    return 0.0045 * k + 0.001 * k * k;
}

// Absorption coefficients of the six faces before they are scaled to the target reverberation time.
constexpr std::array<Bands, 6> kAbsorption = {{
    {0.14, 0.18, 0.22, 0.24, 0.26, 0.30, 0.34, 0.38}, // right wall (x = 0)
    {0.18, 0.24, 0.30, 0.33, 0.35, 0.38, 0.42, 0.46}, // left wall
    {0.20, 0.28, 0.34, 0.36, 0.38, 0.40, 0.44, 0.48}, // wall behind the listener
    {0.20, 0.26, 0.30, 0.32, 0.34, 0.38, 0.42, 0.46}, // wall behind the loudspeakers
    {0.06, 0.12, 0.26, 0.42, 0.52, 0.58, 0.62, 0.66}, // carpeted floor
    {0.16, 0.22, 0.28, 0.34, 0.38, 0.42, 0.46, 0.50}, // ceiling
}};
// Medium upholstered seats, unoccupied (Beranek & Hidaka, JASA 104, 1998); the last two bands repeat the 4 kHz value.
constexpr Bands kSeats = {0.54, 0.62, 0.68, 0.70, 0.68, 0.66, 0.66, 0.66};

// Share of the reflected energy that leaves in other directions than the mirror image. Every rough or furnished surface
// follows the same curve, moved along the frequency axis (Christensen & Rindel, Forum Acusticum 2005, fig. 4).
inline double scattering(double f, double rough) noexcept {
    return log_interp<6>({0.25, 0.5, 1.0, 2.0, 4.0, 8.0}, {0.02, 0.1, 0.4, 0.7, 0.9, 0.9}, f / rough);
}

inline double mean_free_path(const RoomModel& m) noexcept {
    return 2.0 * m.x * m.y * m.z / (m.x * m.y + m.y * m.z + m.x * m.z);
}

// Perceptual mixing time (Lindau 2012): 20 V/S + 12 ms.
inline double mixing_time(const RoomModel& m) noexcept {
    return 0.001 * (5.0 * mean_free_path(m) + 12.0);
}

struct Acoustics {
    std::array<Directivity, kNodes> speaker{};
    std::array<Nodes, 6> reflect_db{}; // per bounce
    std::array<Nodes, 6> scatter{};    // share of the reflected energy
    Nodes rt60{};
    Nodes radiated{};                  // power ratio
    Nodes air_db_m{};
    double volume = 0.0;

    explicit Acoustics(const RoomModel& m) {
        volume = m.x * m.y * m.z;
        const std::array<double, 6> area = {m.y * m.z, m.y * m.z, m.x * m.z, m.x * m.z, m.x * m.y, m.x * m.y};
        const auto air_rate = [](double f) { return air_db_per_m(f) * kSoundSpeed / 60.0; }; // 1 / reverberation time in air alone
        // Scaled so that the mean from 250 Hz to 4 kHz, air included, is the target.
        double mid = m.rt60;
        for (int pass = 0; pass < 3; ++pass) {
            double mean = 0.0;
            for (size_t b = 1; b < 6; ++b) mean += 0.2 / (1.0 / (mid * m.decay[b]) + air_rate(kBands[b]));
            mid *= m.rt60 / mean;
        }
        for (int k = 0; k < kNodes; ++k) {
            const size_t i = static_cast<size_t>(k);
            const double f = std::max(hrtf::node_hz(k), 1.0);
            air_db_m[i] = air_db_per_m(f);
            speaker[i] = Directivity(f);
            radiated[i] = speaker[i].power();
            const double surfaces = mid * log_interp(kBands, m.decay, f);
            rt60[i] = 1.0 / (1.0 / surfaces + air_rate(f));
            // Millington: T = 0.161 V / (scale * sum(-S ln(1-a))); the air takes its part on the way.
            const double wanted = 0.161 * volume / surfaces;
            std::array<double, 6> loss{};
            double total = 0.0;
            for (size_t w = 0; w < 6; ++w) {
                loss[w] = -std::log(1.0 - log_interp(kBands, w == 4 && m.seats ? kSeats : kAbsorption[w], f));
                total += area[w] * loss[w];
            }
            const double scale = wanted / total;
            for (size_t w = 0; w < 6; ++w) {
                reflect_db[w][i] = -scale * loss[w] * 10.0 / std::numbers::ln10;
                scatter[w][i] = scattering(f, m.rough[w < 4 ? 0 : w - 3]);
            }
        }
    }

    // Reverberant energy per second at `t` after emission, relative to the on-axis direct sound at `dist`.
    double energy_density(int node, double dist, double t) const noexcept {
        const size_t i = static_cast<size_t>(node);
        return 4.0 * kPi * kSoundSpeed * dist * dist / volume * radiated[i] * std::pow(10.0, -6.0 * t / rt60[i]);
    }
};

inline uint64_t splitmix64(uint64_t x) noexcept {
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

inline double uniform_seq(uint64_t idx, int seed) noexcept {
    const uint64_t h = splitmix64(0x9e3779b97f4a7c15ULL * (idx + 1ULL) + static_cast<uint64_t>(seed));
    return (static_cast<double>(h >> 12) + 0.5) * 0x1p-52;
}

// One direction from which sound of a loudspeaker arrives: a mirror image, the sound scattered on the way, or both.
struct Arrival {
    int side;               // 0 = left loudspeaker, 1 = right
    double range;           // m, of the earliest part
    double az, el;          // rad, azimuth positive to the left
    Nodes level_db{};       // everything except the head
    double mirror = 1.0;    // amplitude of the mirror image
    Nodes scatter{};        // amplitude of the scattered part
    std::vector<double> late{}, amp{}; // its arrivals: m behind `range`, and shares whose squares add up to 1
};

// Stratified delays for an unresolved group of edges. The pattern is fixed in the
// room, independent of rate and speaker angle. The signs stand for path phase.
inline void spread_edges(Arrival& a, int count, double seconds, double share, uint64_t offset, int seed, int sign_seed) {
    a.mirror = std::sqrt(1.0 - share);
    a.scatter.fill(std::sqrt(share));
    a.late.reserve(count);
    a.amp.reserve(count);
    for (int n = 0; n < count; ++n) {
        const uint64_t id = offset + 900 * a.side + n;
        a.late.push_back(kSoundSpeed * seconds * (n + uniform_seq(id, seed)) / count);
        a.amp.push_back((uniform_seq(id, sign_seed) < 0.5 ? -1.0 : 1.0) / std::sqrt(count));
    }
}

// Mirror images of both loudspeakers up to `max_range`; the two direct sounds come first. Reflected images move by up
// to 8 cm per axis, which breaks up the sweeping echoes of a perfect box (randomised image method). Both loudspeakers
// share the pattern, mirrored: shifting them independently would leave a phantom centre less coherent at the two ears
// than in any of the six measured listening rooms used as reference. The console and the ceiling of the reference room
// are known from loudspeakers in front only.
inline std::vector<Arrival> mirror_images(const RoomModel& m, const Acoustics& ac, double angle_deg, double max_range, double max_late) {
    constexpr int kParts = 12;
    const bool known = m.reference && angle_deg <= 45.0;
    const double az = angle_deg * kPi / 180.0;
    const double len[3] = {m.x, m.y, m.z};
    const double head[3] = {m.x * m.listener_x, m.ry, m.rz};
    const double spread = 0.25 * mean_free_path(m), cut = 1.0 - std::exp(-max_late / spread);
    std::vector<Arrival> out;
    for (int side = 0; side < 2; ++side) {
        const double sx = side ? -1.0 : 1.0;
        const double src[3] = {head[0] + sx * m.dist * std::sin(az), head[1] + m.dist * std::cos(az), m.rz};
        const double axis[3] = {-sx * std::sin(az), -std::cos(az), 0.0}; // aimed at the listener
        int lim[3];
        for (int a = 0; a < 3; ++a) lim[a] = static_cast<int>(std::ceil(max_range / len[a])) + 1;
        for (int i = -lim[0]; i <= lim[0]; ++i) {
            for (int j = -lim[1]; j <= lim[1]; ++j) {
                for (int k = -lim[2]; k <= lim[2]; ++k) {
                    const int g[3] = {i, j, k};
                    const bool direct = i == 0 && j == 0 && k == 0;
                    uint64_t jitter = 3ULL * static_cast<uint64_t>(((side ? -i : i) + 64) * 16384 + (j + 64) * 128 + (k + 64));
                    double delta[3], dot = 0.0, r2 = 0.0;
                    for (int a = 0; a < 3; ++a) {
                        const bool odd = (g[a] & 1) != 0;
                        delta[a] = g[a] * len[a] + (odd ? len[a] - src[a] : src[a]) - head[a];
                        if (!direct) delta[a] += (a == 0 ? sx : 1.0) * 0.16 * (uniform_seq(jitter++, m.seed) - 0.5);
                        dot -= delta[a] * (odd ? -axis[a] : axis[a]);
                        r2 += delta[a] * delta[a];
                    }
                    const double r = std::sqrt(r2);
                    if (r > max_range) continue;
                    Arrival im{side, r, std::atan2(delta[0], delta[1]), std::asin(std::clamp(delta[2] / r, -1.0, 1.0))};
                    if (std::abs(i) + std::abs(j) + std::abs(k) > 1) { // the first bounce has its own model, see below
                        for (int n = 0; n < kParts; ++n) {
                            const double u = (n + uniform_seq(jitter * 8 + static_cast<uint64_t>(n), m.seed + 2000)) / kParts;
                            im.late.push_back(-spread * std::log(1.0 - cut * u));
                            im.amp.push_back((uniform_seq(jitter * 8 + static_cast<uint64_t>(n), m.seed + 3000) < 0.5 ? -1.0 : 1.0) / std::sqrt(1.0 * kParts));
                        }
                    }
                    for (int n = 0; n < kNodes; ++n) {
                        const size_t q = static_cast<size_t>(n);
                        double kept = 1.0;
                        double v = (direct ? 0.0 : m.reverb_db) + 20.0 * std::log10(m.dist / r) - ac.air_db_m[q] * (r - m.dist)
                                 + ac.speaker[q].db(dot / r);
                        for (int a = 0; a < 3; ++a) {
                            const int c = std::abs(g[a]);
                            // Bounces alternate between the two faces of an axis, starting with the one the image lies behind.
                            const size_t first = static_cast<size_t>(2 * a + (g[a] > 0 ? 1 : 0));
                            v += ((c + 1) / 2) * ac.reflect_db[first][q] + (c / 2) * ac.reflect_db[first ^ 1][q];
                            for (int b = 0; b < c; ++b) kept *= 1.0 - ac.scatter[b % 2 ? first ^ 1 : first][q];
                        }
                        im.level_db[q] = v + 10.0 * std::log10(kept);
                        im.scatter[q] = std::sqrt((1.0 - kept) / kept);
                    }
                    // CR7 array: overhead arrival at 4.06 ms, further energy above the
                    // monitors. Share and width inferred from the 4–20 ms peak statistics.
                    if (known && i == 0 && j == 0 && k == 1) spread_edges(im, 32, 0.00255, 0.46, 17347, 123, 124);
                    if (direct) out.insert(out.begin() + (side ? 1 : 0), im);
                    else out.push_back(im);
                }
            }
        }
    }
    if (known) {
        // CR7 array: a weak arrival from below the monitor at about 0.6 ms, strongest around 2–4 kHz.
        // Effective path gain already includes propagation and directivity. Roll off below the finite
        // reflector's transition (Christensen & Rindel 2005, Fig. 5), not a second infinite floor.
        // inferred: a shallower grazing angle shortens the detour. The two delays
        // follow the projection towards the front wall, anchored at 30 degrees.
        const double shift = std::sqrt(0.75) - std::cos(az);
        for (int side = 0; side < 2; ++side) {
            Arrival desk{side, m.dist + (0.00060 + 0.00045 * shift) * kSoundSpeed, side ? -az : az, -21.0 * kPi / 180.0};
            for (int n = 0; n < kNodes; ++n) {
                const double x = hrtf::node_hz(n) / 1000.0;
                desk.level_db[static_cast<size_t>(n)] = -9.5 + 20.0 * std::log10(std::max(1e-3, x / std::hypot(x, 1.0)));
            }
            out.push_back(std::move(desk));

            // WDR Figs. 3–4: console, displays and side desks. Their individual paths
            // are unresolved. Direction, band limits and spread inferred from the CR7
            // near-horizontal arrivals and the first two milliseconds of the KU100 pair.
            const double start = 0.00078 + 0.00060 * shift;
            Arrival edges{side, m.dist + start * kSoundSpeed, (side ? -0.7 : 0.7) * az, -8.0 * kPi / 180.0};
            for (int n = 0; n < kNodes; ++n) {
                const double f = hrtf::node_hz(n), x = f / 1800.0;
                edges.level_db[static_cast<size_t>(n)] = -7.75 + 20.0 * std::log10(std::max(1e-3, x / std::hypot(x, 1.0)))
                                                       - 10.0 * std::log10(1.0 + std::pow(f / 16000.0, 4));
            }
            spread_edges(edges, 48, 0.002805 - start, 1.0, 0, 21, 121);
            out.push_back(std::move(edges));
        }
    }
    return out;
}

// Sound that one bounce scatters towards the listener: every direction the listener looks into shows a spot of a wall,
// lit by the loudspeaker and glowing evenly (Lambert). Rays of about the same direction and time share one head response.
inline std::vector<Arrival> scattered(const RoomModel& m, const Acoustics& ac, double angle_deg, double max_range, double max_late) {
    constexpr int kRays = 1024, kCells = 24;
    const double golden = kPi * (1.0 + std::sqrt(5.0));
    const auto direction = [&](int i, int n) {
        const double z = 1.0 - 2.0 * (i + 0.5) / n, s = std::sqrt(1.0 - z * z), a = golden * (i + 0.5);
        return std::array<double, 3>{s * std::cos(a), s * std::sin(a), z};
    };
    std::array<std::array<double, 3>, kCells> centre;
    for (int c = 0; c < kCells; ++c) centre[static_cast<size_t>(c)] = direction(c, kCells);
    const double az = angle_deg * kPi / 180.0;
    const double len[3] = {m.x, m.y, m.z}, head[3] = {m.x * m.listener_x, m.ry, m.rz};
    std::array<size_t, kBands.size()> node{};
    for (size_t b = 0; b < kBands.size(); ++b) node[b] = static_cast<size_t>(std::lround(hrtf::node_position(kBands[b])));
    struct Ray { double range, amp; std::array<double, 3> dir; Bands energy; int seat; };
    std::vector<Arrival> out;
    for (int side = 0; side < 2; ++side) {
        const double sx = side ? -1.0 : 1.0; // mirrored, like the images
        const double axis[3] = {-sx * std::sin(az), -std::cos(az), 0.0};
        std::array<std::vector<Ray>, kCells> cells;
        for (int i = 0; i < kRays; ++i) {
            auto dir = direction(i, kRays);
            size_t cell = 0;
            double best = -2.0;
            for (size_t c = 0; c < centre.size(); ++c) {
                const auto& o = centre[c];
                if (const double d = dir[0] * o[0] + dir[1] * o[1] + dir[2] * o[2]; d > best) best = d, cell = c;
            }
            dir[0] *= sx;
            double reach = 1e9;
            size_t wall = 0, across = 0;
            for (size_t a = 0; a < 3; ++a) {
                const double t = ((dir[a] > 0.0 ? len[a] : 0.0) - head[a]) / dir[a];
                if (t < reach) reach = t, across = a, wall = 2 * a + (dir[a] > 0.0 ? 1 : 0);
            }
            double leg[3], r2 = 0.0, dot = 0.0;
            for (size_t a = 0; a < 3; ++a) {
                leg[a] = reach * dir[a] + m.dist * axis[a]; // loudspeaker to spot
                r2 += leg[a] * leg[a];
                dot += leg[a] * axis[a];
            }
            const double r = std::sqrt(r2);
            if (r + reach > max_range) continue;
            Ray ray{r + reach, uniform_seq(static_cast<uint64_t>(i + side * kRays), m.seed + 1000) < 0.5 ? -1.0 : 1.0, dir, {},
                    m.seats && wall == 4 ? i : -1};
            const double lit = 4.0 * m.dist * m.dist * std::abs(leg[across]) / (r * r2 * kRays);
            for (size_t b = 0; b < kBands.size(); ++b) {
                const size_t q = node[b];
                ray.energy[b] = lit * ac.scatter[wall][q] * std::pow(10.0, 0.1 * (ac.reflect_db[wall][q]
                    + ac.speaker[q].db(dot / r) - ac.air_db_m[q] * (ray.range - m.dist)));
            }
            cells[cell].push_back(ray);
        }
        for (auto& rays : cells) {
            std::sort(rays.begin(), rays.end(), [](const Ray& a, const Ray& b) { return a.range < b.range; });
            for (size_t from = 0, to = 0; from < rays.size(); from = to) {
                while (to < rays.size() && rays[to].range <= rays[from].range + max_late) ++to;
                Bands sum{};
                double dir[3] = {}, total = 0.0;
                for (size_t i = from; i < to; ++i) {
                    for (size_t b = 0; b < kBands.size(); ++b) sum[b] += rays[i].energy[b];
                    total += rays[i].energy[4]; // 2 kHz
                    for (size_t a = 0; a < 3; ++a) dir[a] += rays[i].energy[4] * rays[i].dir[a];
                }
                Arrival b{side, rays[from].range, std::atan2(dir[0], dir[1]), std::atan2(dir[2], std::hypot(dir[0], dir[1]))};
                b.mirror = 0.0;
                b.scatter.fill(1.0);
                for (double& v : sum) v = 10.0 * std::log10(v);
                for (int n = 0; n < kNodes; ++n) b.level_db[static_cast<size_t>(n)] = log_interp(kBands, sum, hrtf::node_hz(n));
                for (size_t i = from; i < to; ++i) {
                    const double lag = rays[i].range - b.range;
                    const double amp = rays[i].amp * std::sqrt(rays[i].energy[4] / total);
                    b.late.push_back(lag);
                    b.amp.push_back(amp);
                    if (rays[i].seat < 0) continue;
                    // inferred: a ray covers several seat edges. Split its energy over 3–14 cm of
                    // path difference, reducing isolated peaks towards the WDR SBS/LBS measurements.
                    const auto id = static_cast<uint64_t>(rays[i].seat);
                    const double extra = 0.0004 * kSoundSpeed * (0.25 + 0.75 * uniform_seq(id, m.seed));
                    if (lag + extra < max_late) {
                        b.amp.back() *= std::sqrt(0.82);
                        b.late.push_back(lag + extra);
                        b.amp.push_back((uniform_seq(id, m.seed + 500) < 0.5 ? -amp : amp) * std::sqrt(0.18));
                    }
                }
                out.push_back(std::move(b));
            }
        }
    }
    return out;
}

} // namespace room
} // namespace brir
