#pragma once

#include "text_reader.hpp"
#include <map>

// ============================================================
// Filter styles: upsampling filters that are text files, see docs/filter-styles.md
// Nothing in a file is trusted, and one that breaks a rule is refused as a whole, with one sentence that says where. This part
// reads a file, style_design.hpp makes the filter. Files are accepted and refused as in tests/filter_style_reference.py.
// ============================================================

inline bool is_style_id(std::string_view id) noexcept {
    return !id.empty() && id.size() <= 32 && id.front() != '-' &&
           id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") == std::string_view::npos;
}

// The description of one filter, for all input rates or from one on.
struct StyleSection {
    static constexpr int kMaxSpan = 4096; // input samples
    struct Stage {
        int factor;
        std::vector<double> taps; // all of them, divided
    };

    int from = 0;                                 // Hz
    std::map<std::string_view, int> at;           // the line of each word that is there
    double full = 0.0, silent = 0.0;              // Hz, of `edge`
    std::vector<std::pair<double, double>> curve; // of `tone` or `points`: Hz or parts of the input rate, and dB
    bool in_parts = false;                        // the latter
    double cutoff = 0.0, side = 0.0;              // of `sinc`: parts of the input rate, and input samples on each side
    bool flat_top = false;                        // its window, else the Gaussian one
    double phase = 0.0;                           // 0 linear .. 1 minimum
    int reach = 0;                                // input samples, 0 = the usual
    std::vector<Stage> stages;
    int factor = 1, span = 0;                     // of all stages together, and their length in steps of the last one
    int delay = -1;                               // of `taps`, input samples; -1 = the middle

    bool has(std::string_view word) const { return at.contains(word); }

    // A line of the description, and the numbers on the lines below it.
    void add(const StyleReader& in, const StyleReader::Words& words, const StyleReader::Words& list) {
        const std::string_view key = words[0].text;
        const int line = words[0].line;
        const auto takes = [&](size_t n, const char* what) {
            if (words.size() != n + 1) in.refuse(line, in.quoted(key) + " takes " + what);
        };
        if (key == "edge") {
            takes(2, "two numbers");
            full = in.number(words[1]);
            silent = in.number(words[2]);
            if (!(full >= 0.0 && silent - full >= 2000.0)) in.refuse(line, "\"edge\" takes two frequencies that are at least 2000 Hz apart, the lower one first");
        } else if (key == "tone") {
            takes(2, "two numbers");
            if (in.number(words[1]) == 0.0) in.refuse(line, "the curve begins at 0 Hz by itself, \"tone\" needs a frequency above it");
            add_point(in, words[1], words[2], -24.0, 6.0);
        } else if (key == "phase") {
            takes(1, "one number");
            phase = in.number(words[1], 0.0, 100.0) / 100.0;
        } else if (key == "reach") {
            takes(1, "one number");
            reach = in.whole(words[1], 16, 2048);
        } else if (key == "points") {
            takes(1, "one word, \"hz\" or \"rate\"");
            in_parts = words[1].text == "rate";
            if (!in_parts && words[1].text != "hz") in.refuse(line, "\"points\" takes one word, \"hz\" or \"rate\"");
            if (list.size() < 4 || list.size() % 2) in.refuse(line, "\"points\" needs at least two pairs of a frequency and a level on the next lines");
            for (size_t i = 0; i < list.size(); i += 2) add_point(in, list[i], list[i + 1], -320.0, 48.0);
        } else if (key == "sinc") {
            takes(3, "a cutoff, a length and a window, \"gauss\" or \"flat\"");
            cutoff = in.number(words[1]);
            side = in.number(words[2], 16.0, 262144.0);
            flat_top = words[3].text == "flat";
            if (!(cutoff >= 0.05 && cutoff <= 0.5)) in.refuse(line, "the cutoff is given in parts of the input rate, 0.05 to 0.5");
            if (!flat_top && words[3].text != "gauss") in.refuse(line, "the window must be \"gauss\" or \"flat\"");
        } else if (key == "stage") {
            takes(3, "a factor, the number of taps and a divisor");
            add_stage(in, words, list);
        } else {
            takes(4, "a factor, the number of taps, a divisor and a delay");
            add_stage(in, words, list);
        }
        if (!at.try_emplace(key, line).second && key != "tone" && key != "stage") in.refuse(line, in.quoted(key) + " is there twice");
    }

    // Whether the words go together. `end` is the line to blame for one that is missing. Returns that of the main one.
    int check(const StyleReader& in, int end) const {
        std::string_view way;
        for (const std::string_view word : {"edge", "points", "sinc", "stage", "taps"}) {
            if (!has(word)) continue;
            if (!way.empty()) in.refuse(std::max(at.at(way), at.at(word)), in.quoted(way) + " and " + in.quoted(word) + " cannot be used together");
            way = word;
        }
        if (way.empty()) in.refuse(end, "\"edge\", \"points\", \"sinc\", \"stage\" or \"taps\" is missing");
        for (const std::string_view word : {"tone", "phase", "reach"}) {
            if (has(word) && way != "edge" && (way != "points" || word == "tone")) in.refuse(at.at(word), in.quoted(word) + " cannot be used with " + in.quoted(way));
        }
        return at.at(way);
    }

private:
    void add_point(const StyleReader& in, const StyleReader::Word& hz, const StyleReader::Word& db, double lo, double hi) {
        const double f = in.number(hz), level = in.number(db, lo, hi);
        if (!curve.empty() && !(f > curve.back().first)) in.refuse(hz.line, "the frequencies must rise");
        if (f < 0.0) in.refuse(hz.line, "a frequency is below 0 Hz");
        curve.emplace_back(f, level);
    }

    void add_stage(const StyleReader& in, const StyleReader::Words& words, const StyleReader::Words& list) {
        const bool half = words.size() == 4; // `stage`, not `taps`
        const int own = in.whole(words[1]);
        if (own < 2 || own > 16 || !std::has_single_bit(static_cast<unsigned>(own)) || factor * own > 16) in.refuse(words[1].line, "the factor must be 2, 4, 8 or 16, also that of all stages together");
        const int n = in.whole(words[2], 1);
        factor *= own;
        if (n - 1 > kMaxSpan * factor - span * own) in.refuse(words[2].line, "the filter is longer than " + std::to_string(kMaxSpan) + " input samples");
        span = span * own + n - 1;
        const double divisor = in.number(words[3]);
        if (!(divisor > 0.0)) in.refuse(words[3].line, "the divisor must be above 0");
        if (!half) {
            delay = in.whole(words[4]);
            if (delay > (n - 1) / own) in.refuse(words[4].line, "the delay is longer than the filter");
        }
        const size_t listed = static_cast<size_t>(half ? n - n / 2 : n);
        if (list.size() != listed) in.refuse(words[0].line, std::to_string(n) + " taps need " + std::to_string(listed) + " numbers on the next lines, not " + std::to_string(list.size()));
        Stage stage{own, std::vector<double>(static_cast<size_t>(n))};
        for (size_t i = 0; i < listed; ++i) {
            const double v = in.number(list[i]) / divisor;
            if (!std::isfinite(v)) in.refuse(list[i].line, in.plain(list[i].text, 24) + " divided by " + in.plain(words[3].text, 24) + " is too large");
            if (half) stage.taps[static_cast<size_t>((n - 1) / 2) - i] = stage.taps[static_cast<size_t>(n / 2) + i] = v;
            else stage.taps[i] = v;
        }
        stages.push_back(std::move(stage));
    }
};

struct StyleFile {
    std::vector<StyleSection> sections;          // by rising rate
    int at_1x = std::numeric_limits<int>::max(); // Hz, from which on it filters without upsampling as well

    explicit StyleFile(StyleReader& in) {
        std::map<std::string_view, int> once;  // the lines that concern the whole file
        StyleReader::Words words, begun, list; // a line, the last one of a description, and the numbers below that
        const auto finish = [&] {
            if (!begun.empty()) sections.back().add(in, begun, list);
            begun.clear();
            list.clear();
        };
        while (in.next(words)) {
            const auto [key, line] = words[0];
            const bool text = is_page_text(key);
            if (once.empty()) {
                if (key != "fir" || words.size() != 2 || words[1].text != "1") in.refuse(line, "the first line must be \"fir 1\"");
                once[key] = line;
            } else if (text || key == "order" || key == "at-1x") {
                if (words.size() < 2 || (!text && words.size() > 2)) in.refuse(line, in.quoted(key) + (text ? " takes a text" : " takes one number"));
                const int value = text ? 0 : in.whole(words[1]);
                if (key == "at-1x") at_1x = value;
                if (!once.try_emplace(key, line).second) in.refuse(line, in.quoted(key) + " is there twice");
            } else if (key == "rate") {
                finish();
                if (words.size() != 2) in.refuse(line, "\"rate\" takes one number");
                const int from = in.whole(words[1], 1);
                if (!sections.empty() && sections.back().from == 0) in.refuse(line, "\"rate\" must come before the first filter");
                if (!sections.empty() && from <= sections.back().from) in.refuse(line, "the rates must rise");
                sections.emplace_back().from = from;
                sections.back().at[key] = line;
            } else if (key == "edge" || key == "tone" || key == "phase" || key == "reach" || key == "points" || key == "sinc" || key == "stage" || key == "taps") {
                finish();
                if (sections.empty()) sections.emplace_back();
                begun = words;
            } else if (!in.begins_like_a_number(words[0])) {
                in.refuse(line, "unknown word " + in.quoted(key));
            } else if (begun.empty() || (begun[0].text != "points" && begun[0].text != "stage" && begun[0].text != "taps")) {
                in.refuse(line, "there is no list that these numbers could belong to");
            } else {
                list.insert(list.end(), words.begin(), words.end());
            }
        }
        if (once.empty()) in.refuse(1, "the first line must be \"fir 1\"");
        finish();
        if (sections.empty()) sections.emplace_back();
        for (const StyleSection& s : sections) {
            s.check(in, s.has("rate") ? s.at.at("rate") : in.last_line());
            if (!s.stages.empty() && once.contains("at-1x")) in.refuse(once["at-1x"], "\"at-1x\" cannot be used with coefficients");
        }
    }

    // The last one that is not above the rate, else the first.
    const StyleSection& for_rate(int rate) const noexcept {
        size_t i = sections.size() - 1;
        while (i > 0 && sections[i].from > rate) --i;
        return sections[i];
    }
};
