// Compile/run through search.py. Measures search work separately from terminal frames.
#include "atchim/search.hpp"
#include <algorithm>
#include <chrono>
#include <iostream>
#include <sys/resource.h>

using Clock = std::chrono::steady_clock;
double elapsed(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}
void contains(sqlite3_context *context, int, sqlite3_value **values) {
    const auto *bytes = sqlite3_value_text(values[0]);
    if (!bytes) { sqlite3_result_int(context, 0); return; }
    std::string_view text(reinterpret_cast<const char *>(bytes), sqlite3_value_bytes(values[0]));
    const auto &needle = *static_cast<const std::string *>(sqlite3_user_data(context));
    const auto result = std::search(text.begin(), text.end(), needle.begin(), needle.end(),
        [](unsigned char a, unsigned char b) { return (a >= 'A' && a <= 'Z' ? a + 32 : a) == b; });
    sqlite3_result_int(context, result != text.end());
}
void summary(std::vector<double> values) {
    std::sort(values.begin(), values.end());
    const auto n = values.size();
    const auto median = n % 2 ? values[n / 2] : (values[n / 2 - 1] + values[n / 2]) / 2;
    std::cout << "{\"median_ms\":" << median << ",\"min_ms\":" << values.front()
              << ",\"max_ms\":" << values.back() << '}';
}
int main(int argc, char **argv) try {
    if (argc != 2) return 1;
    std::string needle;
    atchim::SQLiteDatabase db(argv[1], SQLITE_OPEN_READONLY);
    sqlite3_create_function_v2(db.get(), "contains", 1, SQLITE_UTF8 | SQLITE_DETERMINISTIC,
        &needle, contains, nullptr, nullptr, nullptr);
    atchim::HistoryIndex index;
    const auto start = Clock::now();
    index.load(db, true, true);
    const auto loadMs = elapsed(start);
    rusage usage{};
    getrusage(RUSAGE_SELF, &usage);
    std::cout << "{\"load_ms\":" << loadMs << ",\"peak_rss_kib\":" << usage.ru_maxrss << ",\"queries\":{";
    bool first = true;
    for (const auto &query : {"uniqueraretarget", "missingQQtarget"}) {
        needle = query;
        const std::vector<std::string> expected = needle == "uniqueraretarget"
            ? std::vector<std::string>{"uniqueraretarget"} : std::vector<std::string>{};
        atchim::Statement sql(db.get(), "SELECT COMMAND FROM HISTORY WHERE contains(COMMAND) OR contains(HOST) ORDER BY ID DESC LIMIT 200;");
        std::vector<double> baseline, candidate;
        for (int iteration = 0; iteration < 33; ++iteration) {
            const auto sqlRun = [&] {
                const auto begin = Clock::now();
                std::vector<std::string> result;
                int rc;
                while ((rc = sql.step()) == SQLITE_ROW) result.push_back(sql.columnText(0));
                if (rc != SQLITE_DONE || result != expected) throw std::runtime_error("SQL result mismatch");
                sql.reset();
                if (iteration >= 3) baseline.push_back(elapsed(begin));
            };
            const auto indexRun = [&] {
                const auto begin = Clock::now();
                const auto result = index.search(needle, "", "", [] { return false; });
                if (result.size() != expected.size() || (!result.empty() && result[0].command != expected[0]))
                    throw std::runtime_error("Index result mismatch");
                if (iteration >= 3) candidate.push_back(elapsed(begin));
            };
            if (iteration % 2) { indexRun(); sqlRun(); }
            else { sqlRun(); indexRun(); }
        }
        if (!first) std::cout << ',';
        first = false;
        std::cout << '"' << query << "\":{\"sql\":";
        summary(baseline);
        std::cout << ",\"index\":";
        summary(candidate);
        std::cout << '}';
    }
    std::cout << "}}\n";
} catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
}
