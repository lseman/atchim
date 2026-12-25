#pragma once
#include "atchim/db.hpp"
#include <functional>
#include <vector>

namespace atchim {
struct HistoryEntry {
    std::string command, host, time, cwd, result, epoch;
};

// A picker-local snapshot. Loading commits atomically; canceled searches return
// no results. Original command bytes are kept separately from searchable text.
class HistoryIndex {
    struct Command;
    std::vector<Command> commands_;
public:
    HistoryIndex();
    ~HistoryIndex();
    HistoryIndex(const HistoryIndex &) = delete;
    HistoryIndex &operator=(const HistoryIndex &) = delete;
    void load(SQLiteDatabase &db, bool hasCwd, bool hasExit);
    std::vector<HistoryEntry> search(std::string_view query, std::string_view cwd,
        std::string_view host, const std::function<bool()> &canceled) const;
};
}
