#pragma once

#include "dsd_trial.hpp"
#include "text_reader.hpp"
#include <map>

// ============================================================
// Modulators for DSD output: the coefficients of dsd_loop.hpp as text files, see docs/dsd-modulators.md
//
//   dsd 1                 then name, short, group and order as in a filter style, and for each DSD rate, 64, 128, 256 or 512:
//   rate 256
//   sum    7 numbers      the weights of x, p0, q0, p1, q1, p2 and q2 in silence, the first one 1
//   zeros  3 numbers      Hz, where the noise is pressed down most
//   adapt  2 numbers      how the weights of x and p0 change up to full level
//   drive  1 number       the weight of the music itself
//   dither 1 number       the largest random number that is added
//
// Nothing in a file is trusted, and one that breaks a rule is refused as a whole, with one sentence that says where.
// ============================================================

struct ModulatorFile {
    std::string name; // for the messages
    std::map<int, DsdCoefficients> rates;
    std::map<int, int> lines; // where each rate begins
    int last_line;

    ModulatorFile(std::string file, std::string_view file_text) : name(std::move(file)) {
        struct Rule {
            std::string_view key;
            size_t count;
            double low, high;
            const char* range;
        };
        static constexpr std::array<Rule, 5> kRules{{{"sum", 7, -2.0, 2.0, "-2 and 2"}, {"zeros", 3, 0.0, 1e6, "0 and 1000000"}, {"adapt", 2, -1.0, 1.0, "-1 and 1"},
                                                     {"drive", 1, -4.0, 4.0, "-4 and 4"}, {"dither", 1, 0.0, 0.1, "0 and 0.1"}}};
        StyleReader in(name, file_text);
        std::map<std::string_view, int> once, here; // the lines that concern the whole file, and those of the last rate
        int rate = 0;
        const auto complete = [&] {
            for (const Rule& r : kRules) if (rate > 0 && !here.contains(r.key)) in.refuse(lines.at(rate), "the rate " + std::to_string(rate) + " has no " + in.quoted(r.key));
            here.clear();
        };
        StyleReader::Words words;
        while (in.next(words)) {
            const auto [key, line] = words[0];
            const bool text = is_page_text(key);
            const auto rule = std::find_if(kRules.begin(), kRules.end(), [key = key](const Rule& r) { return r.key == key; });
            if (once.empty()) {
                if (key != "dsd" || words.size() != 2 || words[1].text != "1") in.refuse(line, "the first line must be \"dsd 1\"");
                once[key] = line;
            } else if (text || key == "order") {
                if (words.size() < 2 || (!text && words.size() > 2)) in.refuse(line, in.quoted(key) + (text ? " takes a text" : " takes one number"));
                if (!text) in.whole(words[1]);
                if (!once.try_emplace(key, line).second) in.refuse(line, in.quoted(key) + " is there twice");
            } else if (key == "rate") {
                complete();
                if (words.size() != 2) in.refuse(line, "\"rate\" takes one number");
                rate = in.whole(words[1]);
                if (rate != 64 && rate != 128 && rate != 256 && rate != 512) in.refuse(line, "the rate must be 64, 128, 256 or 512");
                if (!lines.try_emplace(rate, line).second) in.refuse(line, "the rate " + std::to_string(rate) + " is there twice");
                rates[rate].rate = rate;
            } else if (rule == kRules.end()) {
                in.refuse(line, "unknown word " + in.quoted(key));
            } else {
                if (rate == 0) in.refuse(line, in.quoted(key) + " must come after a \"rate\"");
                if (!here.try_emplace(key, line).second) in.refuse(line, in.quoted(key) + " is there twice");
                if (words.size() != rule->count + 1) in.refuse(line, in.quoted(key) + " takes " + std::to_string(rule->count) + (rule->count == 1 ? " number" : " numbers"));
                DsdCoefficients& c = rates[rate];
                const std::array<double*, 5> to{c.sum.data(), c.zeros.data(), c.adapt.data(), &c.drive, &c.dither};
                for (size_t i = 0; i < rule->count; ++i) {
                    const double v = to[static_cast<size_t>(rule - kRules.begin())][i] = in.number(words[i + 1]);
                    if (v < rule->low || v > rule->high) in.refuse(line, in.plain(words[i + 1].text, 24) + " is not between " + rule->range);
                }
                if (key == "sum" && c.sum[0] != 1.0) in.refuse(line, "the first number of \"sum\" must be 1");
            }
        }
        last_line = in.last_line();
        if (once.empty()) in.refuse(1, "the first line must be \"dsd 1\"");
        complete();
        if (rates.empty()) in.refuse(last_line, "there is no \"rate\"");
    }

    static ModulatorFile load(const std::string& path) {
        const std::string file = StyleReader::plain(fs::path(path).filename().string(), 64);
        return {file, small_file(path, file)};
    }

    // What to play one rate with, after a short trial.
    DsdCoefficients tried(int rate) const {
        const StyleReader in(name, {});
        const auto found = rates.find(rate);
        if (found == rates.end()) in.refuse(last_line, "there is nothing for DSD" + std::to_string(rate));
        const DsdTrial trial(found->second);
        if (!trial.passed()) in.refuse(lines.at(rate), "the modulator for DSD" + std::to_string(rate) + (trial.stable ? " makes too much noise" : " is not stable"));
        return found->second;
    }
};
