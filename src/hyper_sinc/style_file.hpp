#pragma once

#include "common.hpp"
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

// The words of a file, line by line, and what to say about them.
class StyleReader {
    std::string name;
    std::string_view rest;
    int line = 0; // the last one read

public:
    struct Word {
        std::string_view text;
        int line;
    };
    using Words = std::vector<Word>;

    StyleReader(std::string file, std::string_view text) : name(std::move(file)), rest(text) {
        if (rest.starts_with("\xEF\xBB\xBF")) rest.remove_prefix(3); // some editors put a byte order mark in front
        if (const size_t good = utf8_until(rest); good < rest.size()) {
            refuse(1 + static_cast<int>(std::count(rest.begin(), rest.begin() + static_cast<std::ptrdiff_t>(good), '\n')), "this is not UTF-8");
        }
    }

    int last_line() const noexcept { return std::max(line, 1); }

    [[noreturn]] void refuse(int at, const std::string& what) const {
        throw std::invalid_argument(name + " line " + std::to_string(at) + ": " + what);
    }

    // Text of a file in a message, which also goes into the telemetry.
    static std::string plain(std::string_view text, size_t most) {
        std::string s(text.substr(0, most));
        for (char& c : s) if (c < ' ' || c > '~') c = '?';
        return text.size() > most ? s + "..." : s;
    }
    static std::string quoted(std::string_view text) { return '"' + plain(text, 24) + '"'; }

    // Goes on to the next line with words. False at the end.
    bool next(Words& words) {
        constexpr std::string_view blank = " \t";
        words.clear();
        while (words.empty() && !rest.empty()) {
            const std::string_view row = rest.substr(0, rest.find_first_of("\r\n"));
            rest.remove_prefix(row.size());
            rest.remove_prefix(rest.starts_with("\r\n") ? 2 : rest.empty() ? 0 : 1);
            ++line;
            for (size_t a = row.find_first_not_of(blank); a != row.npos && !(words.empty() && row[a] == '#');) {
                const size_t b = std::min(row.find_first_of(blank, a), row.size());
                words.push_back({row.substr(a, b - a), line});
                a = row.find_first_not_of(blank, b);
            }
        }
        return !words.empty();
    }

    static bool begins_like_a_number(const Word& w) noexcept { return w.text.find_first_of("0123456789+-.") == 0; }

    double number(const Word& w) const {
        const std::string s(w.text);
        char* end = nullptr;
        const double v = std::strtod(s.c_str(), &end); // the locale is always "C" here
        if (s.find_first_not_of("0123456789+-.eE") != s.npos || end != s.c_str() + s.size() || !std::isfinite(v)) refuse(w.line, quoted(s) + " is not a number");
        return v;
    }

    double number(const Word& w, double lo, double hi) const {
        const double v = number(w);
        if (v < lo || v > hi) refuse(w.line, plain(w.text, 24) + " is not between " + std::to_string(std::lround(lo)) + " and " + std::to_string(std::lround(hi)));
        return v;
    }

    int whole(const Word& w, int lo = 0, int hi = std::numeric_limits<int>::max()) const {
        int v = 0;
        if (w.text.find_first_not_of("0123456789") != w.text.npos) refuse(w.line, quoted(w.text) + " is not a whole number");
        if (std::from_chars(w.text.data(), w.text.data() + w.text.size(), v).ec != std::errc{}) v = std::numeric_limits<int>::max(); // as good as any other of that size
        if (v < lo) refuse(w.line, plain(w.text, 24) + " is less than " + std::to_string(lo));
        if (v > hi) refuse(w.line, plain(w.text, 24) + " is more than " + std::to_string(hi));
        return v;
    }

private:
    static size_t utf8_until(std::string_view s) noexcept {
        const auto byte = [&](size_t i) { return static_cast<unsigned char>(s[i]); };
        for (size_t i = 0; i < s.size();) {
            const unsigned c = byte(i);
            const size_t n = c < 0x80 ? 1 : c >= 0xC2 && c < 0xE0 ? 2 : c >= 0xE0 && c < 0xF0 ? 3 : c >= 0xF0 && c < 0xF5 ? 4 : 0;
            if (n == 0 || n > s.size() - i) return i;
            // Not in a longer form than needed, no half of a surrogate pair, nothing above U+10FFFF.
            if ((c == 0xE0 && byte(i + 1) < 0xA0) || (c == 0xED && byte(i + 1) > 0x9F) || (c == 0xF0 && byte(i + 1) < 0x90) || (c == 0xF4 && byte(i + 1) > 0x8F)) return i;
            for (size_t k = 1; k < n; ++k) if ((byte(i + k) & 0xC0) != 0x80) return i;
            i += n;
        }
        return s.size();
    }
};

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
        for (const std::string_view word : {"edge", "points", "stage", "taps"}) {
            if (!has(word)) continue;
            if (!way.empty()) in.refuse(std::max(at.at(way), at.at(word)), in.quoted(way) + " and " + in.quoted(word) + " cannot be used together");
            way = word;
        }
        if (way.empty()) in.refuse(end, "\"edge\", \"points\", \"stage\" or \"taps\" is missing");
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
            const std::string_view kind = key.substr(0, key.find('.')), language = key.substr(std::min(kind.size() + 1, key.size()));
            const bool text = (kind == "name" || kind == "short" || kind == "group") && (key == kind || (!language.empty() && std::all_of(language.begin(), language.end(),
                [](char c) { return std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '-'; })));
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
            } else if (key == "edge" || key == "tone" || key == "phase" || key == "reach" || key == "points" || key == "stage" || key == "taps") {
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
