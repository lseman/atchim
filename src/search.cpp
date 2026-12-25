#include "atchim/search.hpp"
#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <ctime>
#include <optional>
#include <tuple>
#include <unordered_map>

namespace atchim {
namespace {
using CharacterMask = std::array<std::uint64_t, 4>;
CharacterMask characterMask(std::string_view text) {
    CharacterMask mask{};
    for (unsigned char c : text) mask[c / 64] |= std::uint64_t{1} << (c % 64);
    return mask;
}

std::string folded(std::string_view text) {
    std::string out(text);
    for (char &c : out) if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
    return out;
}

// Contiguous matches always outrank scattered matches. The subsequence pass
// rewards adjacent characters and shell word boundaries, with no query cutoff.
// Match whole UTF-8 sequences so a match cannot combine unrelated codepoints.
std::optional<std::pair<int, long long>> match(std::string_view text, const CharacterMask &textMask,
    std::string_view query, const CharacterMask &queryMask) {
    if (query.empty()) return {{0, 0}};
    for (size_t i = 0; i < queryMask.size(); ++i)
        if (queryMask[i] & ~textMask[i]) return std::nullopt;
    if (text == query) return {{4, 0}};
    const auto exact = text.find(query);
    if (exact != std::string_view::npos)
        return {{exact == 0 ? 3 : 2, -static_cast<long long>(exact)}};
    size_t pos = 0, q = 0;
    long long score = 0;
    while (q < query.size()) {
        size_t end = q + 1;
        while (end < query.size() && (static_cast<unsigned char>(query[end]) & 0xc0) == 0x80) ++end;
        const auto found = text.find(query.substr(q, end - q), pos);
        if (found == std::string_view::npos) return std::nullopt;
        if (found == pos) score += 16;
        if (found == 0 || std::string_view(" /_-.|;&").find(text[found - 1]) != std::string_view::npos) score += 12;
        score -= static_cast<long long>(found - pos);
        pos = found + end - q;
        q = end;
    }
    return {{1, score}};
}

long long epoch(std::string_view value) {
    long long result = 0;
    const auto parsed = std::from_chars(value.data(), value.data() + value.size(), result);
    return parsed.ec == std::errc{} && parsed.ptr == value.data() + value.size() ? result : 0;
}

double frecency(size_t count, long long timestamp, long long now) {
    // Imported timestamps may be extreme: clamp before doing subtraction.
    const auto age = timestamp >= now ? 0 : timestamp < 0 ? now : now - timestamp;
    const double recency = age < 3600 ? 100 : age < 86400 ? 70 : age < 604800 ? 30 : 5;
    return recency + std::min(100.0, std::log1p(static_cast<double>(count)) * 20);
}
}

struct HistoryIndex::Command {
    struct Context {
        HistoryEntry entry;
        std::string foldedHost;
        CharacterMask mask;
        sqlite3_int64 id;
        size_t count = 1;
    };
    std::string original, normalized;
    CharacterMask mask;
    std::vector<Context> contexts;
};
HistoryIndex::HistoryIndex() = default;
HistoryIndex::~HistoryIndex() = default;

void HistoryIndex::load(SQLiteDatabase &db, bool hasCwd, bool hasExit) {
    std::vector<Command> loaded;
    std::unordered_map<std::string, size_t> indices;
    using ContextKey = std::tuple<size_t, std::string, std::string>;
    struct ContextHash {
        size_t operator()(const ContextKey &key) const {
            const auto combine = [](size_t a, size_t b) { return a ^ (b + 0x9e3779b9 + (a << 6) + (a >> 2)); };
            return combine(combine(std::get<0>(key), std::hash<std::string>{}(std::get<1>(key))),
                std::hash<std::string>{}(std::get<2>(key)));
        }
    };
    // Lookup is bounded even when one command has run in thousands of directories.
    std::unordered_map<ContextKey, size_t, ContextHash> contextIndices;
    Statement rows(db.get(), "SELECT COMMAND, HOST, TIME, " + std::string(hasCwd ? "CWD" : "NULL") +
        ", " + (hasExit ? "EXIT_STATUS" : "NULL") + ", strftime('%s', TIME), ID FROM HISTORY ORDER BY ID DESC;");
    int rc;
    while ((rc = rows.step()) == SQLITE_ROW) {
        auto original = rows.columnText(0);
        auto [it, added] = indices.try_emplace(original, loaded.size());
        if (added) {
            auto normalized = folded(original);
            const auto mask = characterMask(normalized);
            loaded.push_back({std::move(original), std::move(normalized), mask, {}});
        }
        auto &command = loaded[it->second];
        auto host = rows.columnText(1), cwd = rows.columnText(3);
        const auto [context, newContext] = contextIndices.try_emplace(
            ContextKey(it->second, host, cwd), command.contexts.size());
        if (!newContext) { ++command.contexts[context->second].count; continue; }
        auto normalizedHost = folded(host);
        const auto hostMask = characterMask(normalizedHost);
        command.contexts.push_back({{"", std::move(host), rows.columnText(2), std::move(cwd),
            rows.columnText(4), rows.columnText(5)}, std::move(normalizedHost), hostMask, sqlite3_column_int64(rows.get(), 6)});
    }
    if (rc != SQLITE_DONE) throw std::runtime_error(sqlite3_errmsg(db.get()));
    commands_.swap(loaded);
}

std::vector<HistoryEntry> HistoryIndex::search(std::string_view query, std::string_view cwd,
    std::string_view host, const std::function<bool()> &canceled) const {
    struct Hit {
        const Command *command;
        const Command::Context *context;
        std::pair<int, long long> quality;
        double frecency;
    };
    constexpr size_t resultLimit = 200;
    if (query.empty() && cwd.empty() && host.empty()) {
        // load() visits descending IDs. Each command and its first context
        // therefore already represent the newest invocation in global history.
        std::vector<HistoryEntry> result;
        const auto count = std::min(resultLimit, commands_.size());
        result.reserve(count);
        for (size_t i = 0; i < count; ++i) {
            if (canceled()) return {};
            const auto &command = commands_[i];
            result.push_back(command.contexts.front().entry);
            result.back().command = command.original;
        }
        return result;
    }
    const auto needle = folded(query);
    const auto queryMask = characterMask(needle);
    const auto now = static_cast<long long>(std::time(nullptr));
    std::vector<Hit> hits;
    for (const auto &command : commands_) {
        if (canceled()) return {};
        // Scope first: do not run the matcher for commands outside this scope.
        const auto eligible = [&](const auto &context) {
            return (cwd.empty() || context.entry.cwd == cwd) && (host.empty() || context.entry.host == host);
        };
        if (std::none_of(command.contexts.begin(), command.contexts.end(), eligible)) continue;
        const auto commandMatch = match(command.normalized, command.mask, needle, queryMask);
        const Command::Context *selected = nullptr;
        std::pair<int, long long> quality{-1, 0};
        size_t count = 0;
        for (const auto &context : command.contexts) {
            if (!eligible(context)) continue;
            const auto hostMatch = match(context.foldedHost, context.mask, needle, queryMask);
            auto best = commandMatch;
            if (hostMatch && (!best || *hostMatch > *best)) best = hostMatch;
            if (!best) continue;
            count += context.count;
            if (!selected || *best > quality || (*best == quality && context.id > selected->id)) {
                selected = &context; quality = *best;
            }
        }
        if (selected) hits.push_back({&command, selected, quality, frecency(count, epoch(selected->entry.epoch), now)});
    }
    const auto better = [&](const Hit &a, const Hit &b) {
        // Opening history is chronological; relevance ranking starts when the
        // user types a query. The first result is drawn/highlighted at the bottom.
        if (needle.empty()) return a.context->id > b.context->id;
        return std::tuple(a.quality, a.frecency, a.context->id) > std::tuple(b.quality, b.frecency, b.context->id);
    };
    if (hits.size() > resultLimit) {
        std::nth_element(hits.begin(), hits.begin() + resultLimit, hits.end(), better);
        hits.resize(resultLimit);
    }
    std::sort(hits.begin(), hits.end(), better);
    std::vector<HistoryEntry> result;
    result.reserve(hits.size());
    for (const auto &hit : hits) {
        result.push_back(hit.context->entry);
        result.back().command = hit.command->original;
    }
    return result;
}
}
