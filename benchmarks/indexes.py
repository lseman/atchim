"""Compare history indexes on repeated imports and sparse directory searches."""
import json
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

ROWS = 100000
REPETITIONS = 15
with tempfile.TemporaryDirectory() as tmp:
    databases = {}
    for name in ('before', 'after'):
        db = sqlite3.connect(str(Path(tmp) / name))
        db.execute('CREATE TABLE HISTORY(ID INTEGER PRIMARY KEY, COMMAND TEXT, HOST TEXT, TIME TEXT, CWD TEXT)')
        db.executemany('INSERT INTO HISTORY VALUES(?,?,?,?,?)', (
            (i, 'git status', 'local', str(i), '/rare' if i % 1000 == 0 else '/common')
            for i in range(1, ROWS + 1)))
        db.execute('CREATE INDEX IDX_HISTORY_HOST ON HISTORY(HOST)')
        db.execute('CREATE INDEX IDX_HISTORY_TIME ON HISTORY(TIME)')
        db.execute('CREATE INDEX command_lookup ON HISTORY(COMMAND' +
                   (', HOST, TIME)' if name == 'after' else ')'))
        if name == 'after':
            db.execute('CREATE INDEX directory_lookup ON HISTORY(CWD)')
        db.commit()
        databases[name] = db
    queries = {
        'import_duplicate': ("SELECT 1 FROM HISTORY WHERE COMMAND=? AND HOST=? AND TIME=? LIMIT 1",
                             ('git status', 'local', '1')),
        'directory_search': ("SELECT COMMAND FROM HISTORY WHERE CWD=? ORDER BY ID DESC LIMIT 200", ('/rare',)),
    }
    results = {}
    for workload, (sql, params) in queries.items():
        samples = {name: [] for name in databases}
        for iteration in range(REPETITIONS + 3):
            outputs = []
            for name in (('before', 'after') if iteration % 2 == 0 else ('after', 'before')):
                start = time.perf_counter()
                outputs.append(databases[name].execute(sql, params).fetchall())
                elapsed = (time.perf_counter() - start) * 1000
                if iteration >= 3:
                    samples[name].append(elapsed)
            assert outputs[0] == outputs[1]
        results[workload] = {
            name: {'median_ms': statistics.median(values), 'min_ms': min(values), 'max_ms': max(values)}
            for name, values in samples.items()
        }
    print(json.dumps({'rows': ROWS, 'repetitions': REPETITIONS, 'warmups': 3,
                      'sqlite': sqlite3.sqlite_version, 'results': results}, indent=2))
