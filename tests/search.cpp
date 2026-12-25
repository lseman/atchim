#include "atchim/search.hpp"
#include <iostream>

void require(bool condition, const char *message) {
    if (!condition) throw std::runtime_error(message);
}
int main() try {
    atchim::SQLiteDatabase db(":memory:");
    atchim::createAtchimSchema(db);
    atchim::Statement insert(db.get(), "INSERT INTO HISTORY(COMMAND,HOST,CWD) VALUES(?1,?2,?3)");
    const auto add = [&](std::string_view command, std::string_view host, std::string_view cwd) {
        insert.bindText(1, command); insert.bindText(2, host); insert.bindText(3, cwd);
        require(insert.step() == SQLITE_DONE, "insert failed"); insert.reset();
    };
    for (int i = 0; i <= 500; ++i) add("rank " + std::to_string(i), "local", "/here");
    for (int i = 0; i < 100; ++i) add("rank 0", "local", "/here");
    add("most recent", "local", "/here");
    atchim::HistoryIndex index;
    index.load(db, true, true);
    const auto active = [] { return false; };
    require(index.search("", "", "", active)[0].command == "most recent", "empty search must highlight newest, not most frequent");
    auto results = index.search("rank", "", "", active);
    require(results.size() == 200, "wrong top-k limit");
    require(results[0].command == "rank 0", "frequency must break quality ties");
    for (size_t i = 1; i < results.size(); ++i)
        require(results[i].command == "rank " + std::to_string(501 - i), "wrong top-k order");
    require(index.search("rank", "", "", [] { return true; }).empty(), "canceled search returned rows");
    db.execute("UPDATE HISTORY SET TIME='2000-01-01' WHERE COMMAND='rank 0'");
    index.load(db, true, true);
    require(index.search("rank", "", "", active)[0].command == "rank 500", "recency must decay old frequent commands");
    add("rank", "local", "/here");
    index.load(db, true, true);
    require(index.search("rank", "", "", active)[0].command == "rank", "exact match must beat frequent prefix");
    // Many contexts for one command exercise the loader's context lookup.
    for (int i = 0; i < 1000; ++i) add("context target", "remote", "/dir/" + std::to_string(i));
    index.load(db, true, true);
    results = index.search("ct", "/dir/123", "remote", active);
    require(results.size() == 1 && results[0].cwd == "/dir/123", "wrong scoped invocation");
    require(index.search("ct", "/dir/123", "local", active).empty(), "combined filters must intersect");
    add("host match", "staging-box", "/host");
    add("host match", "production", "/other");
    add("probe ê©", "local", "/unicode");
    index.load(db, true, true);
    results = index.search("", "", "", active);
    require(results.size() == 200 && results[1].command == "host match" && results[1].host == "production",
        "opening history must use the newest invocation of each command");
    require(index.search("", "/host", "", active).front().host == "staging-box",
        "opening scoped history must use the newest eligible invocation");
    require(index.search("", "", "", [] { return true; }).empty(), "canceled opening returned rows");
    results = index.search("stgbox", "", "", active);
    require(results.size() == 1 && results[0].host == "staging-box", "host query selected unrelated invocation");
    require(index.search("probe é", "", "", active).empty(), "matched unrelated UTF-8 bytes");
    // A canceled load must leave the previous snapshot intact.
    sqlite3_progress_handler(db.get(), 1, [](void *) { return 1; }, nullptr);
    bool interrupted = false;
    try { index.load(db, true, true); } catch (const std::runtime_error &) { interrupted = true; }
    sqlite3_progress_handler(db.get(), 0, nullptr, nullptr);
    require(interrupted && !index.search("rank", "", "", active).empty(), "partial load replaced snapshot");
    db.execute("DELETE FROM HISTORY");
    index.load(db, true, true);
    require(index.search("", "", "", active).empty(), "reload retained deleted commands");
    std::cout << "Search index checks passed: top-k, ranking, cancellation, many contexts, host matching, UTF-8, deletion.\n";
} catch (const std::exception &e) {
    std::cerr << e.what() << '\n';
    return 1;
}
