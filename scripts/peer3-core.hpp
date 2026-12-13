// SPDX-License-Identifier: MIT
// Host-independent numerical contract and orchestration for peer3.
#ifndef PEER3_CORE_HPP
#define PEER3_CORE_HPP

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstddef>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#if defined(__HIPCC__) || defined(__HIP__)
#define PEER3_HD __host__ __device__
#else
#define PEER3_HD
#endif

namespace peer3 {
using Word = std::uint32_t;
constexpr std::size_t guard_words = 1024;  // 4 KiB on either side
constexpr std::size_t mib = std::size_t{1} << 20;
constexpr double gib = 1073741824.0;
constexpr std::size_t chunk_words = mib; // 4 MiB bounded host readback

enum class Buffer { source, destination };
enum class Mode { copy, store, load };
constexpr std::array<Mode, 3> modes{Mode::copy, Mode::store, Mode::load};

inline const char* name(Mode m) {
    switch (m) {
    case Mode::copy: return "hipMemcpyPeerAsync";
    case Mode::store: return "SM-store";
    case Mode::load: return "SM-load";
    }
    throw std::logic_error("invalid transfer mode");
}

inline const char* name(Buffer b) {
    return b == Buffer::source ? "source" : "destination";
}

inline void require(bool ok, const std::string& reason) {
    if (!ok) throw std::runtime_error(reason);
}

// The two streams can access either device's allocation. Always attempt
// both drains, but never release memory, streams or peer mappings unless
// both succeeded and no earlier runtime operation left completion uncertain.
// Stop at the first release failure: ownership after a failed call may be
// ambiguous. The owner must not retry the destructive sequence.
template<class DrainA, class DrainB, class... Release>
bool cleanup_pair(bool prior_uncertainty, DrainA drain_a, DrainB drain_b,
                  Release... release) {
    const bool a_drained = drain_a();
    const bool b_drained = drain_b();
    return !prior_uncertainty && a_drained && b_drained && (release() && ...);
}

struct Options {
    unsigned devices = 0; // mandatory, not inferred from whatever HIP sees
    std::vector<std::string> expected_bdfs;
    unsigned size_mib = 512;
    unsigned iters = 3;
    unsigned warmup = 1;
    Word seed = 0x5a31b791u;
    bool help = false;
};

inline std::uint64_t decimal(const std::string& s, std::uint64_t max) {
    require(!s.empty(), "missing integer");
    std::uint64_t n = 0;
    for (char c : s) {
        require(c >= '0' && c <= '9', "expected unsigned decimal integer: " + s);
        const auto digit = static_cast<unsigned>(c - '0');
        require(digit <= max && n <= (max - digit) / 10, "integer out of range: " + s);
        n = n * 10 + digit;
    }
    return n;
}

// Canonical full PCI addresses. HIP implementations may use uppercase
// hex or an eight-digit domain with leading zeroes. Never truncate a
// nonzero high domain or accept omitted domain/function components.
inline std::string canonical_bdf(std::string s) {
    if (s.size() == 16 && s.substr(0,4) == "0000") s.erase(0,4);
    require(s.size() == 12 && s[4] == ':' && s[7] == ':' && s[10] == '.',
            "invalid full PCI BDF");
    for (std::size_t i = 0; i < s.size(); ++i) {
        if (i == 4 || i == 7 || i == 10) continue;
        auto& c = s[i];
        if (c >= 'A' && c <= 'F') c = static_cast<char>(c-'A'+'a');
        require((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'),
                "invalid PCI BDF hex digit");
    }
    require((s[8] == '0' || s[8] == '1') && s[11] >= '0' && s[11] <= '7',
            "PCI slot or function outside range");
    return s;
}

inline std::vector<std::string> distinct_bdfs(const std::vector<std::string>& addresses) {
    std::vector<std::string> normalized;
    for (const auto& bdf : addresses) {
        const auto value = canonical_bdf(bdf);
        require(std::find(normalized.begin(), normalized.end(), value) == normalized.end(),
                "duplicate PCI identity");
        normalized.push_back(value);
    }
    return normalized;
}

inline std::vector<std::string> parse_bdfs(const std::string& value) {
    std::vector<std::string> result;
    std::size_t start = 0;
    do {
        const auto comma = value.find(',',start);
        result.push_back(canonical_bdf(value.substr(start,comma-start)));
        require(result.size() <= 8, "too many expected PCI identities");
        if (comma == std::string::npos) break;
        start = comma+1;
    } while (true);
    return distinct_bdfs(result);
}

inline std::vector<std::string> verify_bdfs(const std::vector<std::string>& observed,
                                            const Options& o) {
    auto ordered = distinct_bdfs(observed);
    auto actual = ordered;
    auto expected = distinct_bdfs(o.expected_bdfs);
    require(actual.size() == o.devices && expected.size() == o.devices,
            "PCI identity count differs from expected count");
    std::sort(actual.begin(),actual.end());
    std::sort(expected.begin(),expected.end());
    require(actual == expected, "HIP PCI inventory differs from reviewed expected set");
    return ordered;
}

template<class Backend>
void recheck_bdfs(Backend& backend, const Options& o,
                  const std::vector<std::string>& initial) {
    require(verify_bdfs(backend.device_bdfs(),o) == initial,
            "HIP ordinal-to-PCI mapping changed during run");
}

inline Options parse(int argc, const char* const* argv) {
    Options o;
    if (argc == 2 && std::string(argv[1]) == "--help") {
        o.help = true;
        return o;
    }
    std::vector<std::string> seen;
    for (int i = 1; i < argc; ++i) {
        std::string key = argv[i];
        require(std::find(seen.begin(), seen.end(), key) == seen.end(), "duplicate option: " + key);
        seen.push_back(key);
        require(i + 1 < argc, "missing value: " + key);
        std::string value = argv[++i];
        if (key == "--devices") o.devices = static_cast<unsigned>(decimal(value, 8));
        else if (key == "--expected-bdfs") o.expected_bdfs = parse_bdfs(value);
        else if (key == "--size-mib") o.size_mib = static_cast<unsigned>(decimal(value, 1024));
        else if (key == "--iters") o.iters = static_cast<unsigned>(decimal(value, 10));
        else if (key == "--warmup") o.warmup = static_cast<unsigned>(decimal(value, 5));
        else if (key == "--seed") o.seed = static_cast<Word>(decimal(value, UINT32_MAX));
        else throw std::runtime_error("unknown option: " + key);
    }
    require(o.devices >= 2 && o.devices <= 8, "--devices must specify the expected count (2..8)");
    require(o.size_mib >= 1 && o.iters >= 1, "size and measured iterations must be positive");
    require(o.expected_bdfs.size() == o.devices, "--expected-bdfs must specify the complete reviewed PCI set");
    return o;
}

inline void usage(std::ostream& out) {
    out << "Usage: peer3 --devices N --expected-bdfs BDF,BDF,... [--size-mib 512] [--iters 3] [--warmup 1] [--seed DECIMAL]\n"
        << "  N: exact expected visible GPU count, 2..8\n"
        << "  BDFs: complete independently reviewed full PCI addresses, comma-separated.\n"
        << "  size: 1..1024 MiB per payload, iterations: 1..10, warmup: 0..5\n"
        << "  Tests every ordered pair and all three modes; no skipped pairs count as PASS.\n"
        << "  Stop other GPU workloads; requires prior host/guest identity validation.\n";
}

// Bijective 32-bit mixing: different seeds produce different words at a fixed
// index; different indices do not alias within the supported payload size.
// All arithmetic is unsigned and explicitly defined on CPU and GPU.
PEER3_HD inline Word mix(Word x) {
    x ^= x >> 16;
    x *= 0x7feb352du;
    x ^= x >> 15;
    x *= 0x846ca68bu;
    x ^= x >> 16;
    return x;
}

PEER3_HD inline Word expected_word(std::size_t i, std::size_t words,
                                  Word seed, Buffer buffer, bool poison) {
    if (i < guard_words || i >= guard_words + words) {
        const Word tag = buffer == Buffer::source ? 0x1b873593u : 0xa5f1523du;
        return mix(static_cast<Word>(i) + (seed ^ tag));
    }
    const Word v = mix(static_cast<Word>(i - guard_words) + seed);
    return poison && buffer == Buffer::destination ? ~v : v;
}

inline Word trial_seed(Word base, int a, int b, Mode m, unsigned trial) {
    // Fixed nonoverlapping slots for all supported pairs/modes/iterations.
    const Word slot = (((static_cast<Word>(a)*8u + static_cast<Word>(b))*3u
                        + static_cast<Word>(m))*16u + trial);
    return base + slot * 0x9e3779b1u;
}

inline std::size_t total_words(std::size_t payload) {
    require(payload > 0 && payload <= (1024*mib)/sizeof(Word),
            "payload outside supported bounds");
    return payload + 2*guard_words;
}

// The CPU reads the allocation through the device that owns it. No remote
// verifier kernel, remote atomics, stamp races, sampling or checksum-only
// acceptance. Every word, including both guard regions, is compared.
template<class Pair>
void verify(Pair& pair, Buffer buffer, std::size_t words, Word seed,
            bool poison, const std::string& phase) {
    const auto total = total_words(words);
    std::vector<Word> chunk(std::min(total, chunk_words));
    std::uint64_t wrong = 0;
    std::size_t first = 0;
    Word actual = 0, wanted = 0;
    for (std::size_t offset = 0; offset < total;) {
        const auto count = std::min(chunk.size(), total - offset);
        // Fill with a value guaranteed wrong, so an accidentally incomplete
        // backend read cannot pass merely by reusing a previous host buffer.
        for (std::size_t i = 0; i < count; ++i)
            chunk[i] = ~expected_word(offset+i, words, seed, buffer, poison);
        pair.read(buffer, offset, count, chunk.data());
        for (std::size_t i = 0; i < count; ++i) {
            const Word expect = expected_word(offset+i, words, seed, buffer, poison);
            if (chunk[i] != expect) {
                if (!wrong) {
                    first = offset+i;
                    actual = chunk[i];
                    wanted = expect;
                }
                ++wrong;
            }
        }
        offset += count;
    }
    if (wrong) {
        std::ostringstream e;
        const char* region = first < guard_words ? "prefix" :
            first >= guard_words + words ? "suffix" : "payload";
        e << phase << ' ' << name(buffer) << " wrong=" << wrong
          << " first_word=" << first << " region=" << region
          << " expected=0x" << std::hex << wanted << " actual=0x" << actual;
        throw std::runtime_error(e.str());
    }
}

inline double throughput(std::size_t bytes, double seconds) {
    require(std::isfinite(seconds) && seconds > 0.0, "invalid transfer duration");
    const double rate = static_cast<double>(bytes) / gib / seconds;
    require(std::isfinite(rate) && rate > 0.0, "invalid transfer bandwidth");
    return rate;
}

struct Summary {
    double min, median, max;
};
inline Summary summarize(std::vector<double> samples) {
    require(!samples.empty(), "missing timed samples");
    for (double v : samples) require(std::isfinite(v) && v > 0, "invalid sample");
    std::sort(samples.begin(), samples.end());
    const auto n = samples.size();
    const double median = n % 2 ? samples[n/2] : samples[n/2-1]/2 + samples[n/2]/2;
    return {samples.front(), median, samples.back()};
}

struct Counts {
    std::uint64_t pairs = 0, transfers = 0, timed = 0;
};

template<class Pair>
void run_pair(Pair& pair, int a, int b, std::size_t words,
              const Options& o, Counts& counts, std::ostream& out) {
    const auto bytes = words * sizeof(Word);
    for (Mode m : modes) {
        std::vector<double> rates;
        for (unsigned i = 0; i < o.warmup + o.iters; ++i) {
            const bool warm = i < o.warmup;
            const Word seed = trial_seed(o.seed, a, b, m, i);
            std::ostringstream label;
            label << "pair=" << a << "->" << b << " mode=" << name(m)
                  << " trial=" << i << " phase=" << (warm ? "warmup" : "timed");
            const auto phase = label.str();
            out << "START " << phase << " seed=" << seed << '\n' << std::flush;
            pair.initialize(Buffer::source, seed, false);
            pair.initialize(Buffer::destination, seed, true);
            verify(pair, Buffer::source, words, seed, false, phase + " before");
            verify(pair, Buffer::destination, words, seed, true, phase + " before");
            const double seconds = pair.transfer(m);
            // Check destination first; stop at the first failing buffer/mode.
            verify(pair, Buffer::destination, words, seed, false, phase + " after");
            verify(pair, Buffer::source, words, seed, false, phase + " after");
            const double rate = throughput(bytes, seconds);
            ++counts.transfers;
            if (!warm) {
                rates.push_back(rate);
                ++counts.timed;
            }
            out << "VERIFIED " << phase << " bytes=" << bytes << " payload_words=" << words
                << " guard_words_per_buffer=" << 2*guard_words
                << " wrong=0 seconds=" << std::defaultfloat
                << std::setprecision(std::numeric_limits<double>::max_digits10) << seconds
                << " GiB/s=" << rate << '\n' << std::flush;
        }
        const auto s = summarize(rates);
        out << "SUMMARY pair=" << a << "->" << b << " mode=" << name(m)
            << " timed=" << rates.size() << " min_GiB/s="
            << std::defaultfloat << std::setprecision(std::numeric_limits<double>::max_digits10) << s.min
            << " median_GiB/s=" << s.median << " max_GiB/s=" << s.max << '\n' << std::flush;
    }
}

template<class Backend>
Counts run_all(Backend& backend, const Options& o, std::ostream& out,
               const std::vector<std::string>& initial) {
    const int n = backend.count();
    require(o.devices >= 2 && o.devices <= 8 && n == static_cast<int>(o.devices),
            "visible GPU count differs from expected count");
    require(o.size_mib >= 1 && o.size_mib <= 1024 && o.iters >= 1 &&
            o.iters <= 10 && o.warmup <= 5, "invalid benchmark bounds");
    recheck_bdfs(backend,o,initial);
    // Preflight the complete directed matrix before allocating or writing GPU memory.
    for (int a = 0; a < n; ++a)
        for (int b = 0; b < n; ++b)
            if (a != b)
                require(backend.can_access(a,b), "peer access unavailable: " +
                        std::to_string(a) + "->" + std::to_string(b));
    Counts counts;
    const auto words = std::size_t{o.size_mib} * mib / sizeof(Word);
    for (int a = 0; a < n; ++a) {
        for (int b = 0; b < n; ++b) {
            if (a == b) continue;
            recheck_bdfs(backend,o,initial);
            auto pair = backend.open(a,b,words);
            run_pair(*pair,a,b,words,o,counts,out);
            pair->close(); // checked cleanup, before counting the pair
            recheck_bdfs(backend,o,initial);
            ++counts.pairs;
        }
    }
    const auto expected = std::uint64_t(n)*(n-1);
    require(counts.pairs == expected && counts.transfers == expected*modes.size()*(o.warmup+o.iters)
            && counts.timed == expected*modes.size()*o.iters, "incomplete directed matrix");
    return counts;
}
} // namespace peer3

#undef PEER3_HD
#endif
