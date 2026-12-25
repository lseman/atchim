"""Compare CLI process latency against an explicitly supplied baseline binary."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import tempfile
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('baseline', type=Path)
parser.add_argument('--candidate', type=Path, default=Path('build/atchim'))
parser.add_argument('--rows', type=int, default=200000)
parser.add_argument('--repetitions', type=int, default=30)
args = parser.parse_args()
if args.rows < 2 or args.repetitions < 1:
    parser.error('rows must be >= 2 and repetitions must be positive')
binaries = {'before': str(args.baseline.resolve()), 'after': str(args.candidate.resolve())}


def summarize(values):
    return {'median_ms': round(statistics.median(values), 3),
            'min_ms': round(min(values), 3), 'max_ms': round(max(values), 3)}


with tempfile.TemporaryDirectory() as tmp:
    database = str(Path(tmp) / 'history.db')
    env = dict(os.environ, ATCHIM_DB=database, ATCHIM_RECORD='1', ATCHIM_IGNORE='')
    subprocess.run([binaries['after'], 'log', '--', 'seed'], env=env, check=True)
    with sqlite3.connect(database) as db:
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST) VALUES(?,?)',
                       ((f'git status {i}', 'local') for i in range(args.rows // 2)))
        db.execute("INSERT INTO HISTORY(COMMAND,HOST) VALUES('rare target', 'local')")
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST) VALUES(?,?)',
                       ((f'echo {i}', 'local') for i in range(args.rows - args.rows // 2)))
    results = {}
    cases = [('suggest-missing', ['suggest', 'missing-prefix']),
             ('suggest-rare', ['suggest', 'rare ']),
             ('suggest-common-recent', ['suggest', 'echo ']),
             ('suggest-common-older', ['suggest', 'git ']),
             ('history-5000', ['history', '-n', '5000']),
             ('log', ['log', '--', 'benchmark']),
             ('log-context', ['log', '--cwd', '/project', '--exit-status', '0', '--', 'benchmark'])]
    for label, command in cases:
        if command[0] != 'log':
            outputs = [subprocess.check_output([binary, *command], env=env) for binary in binaries.values()]
            assert outputs[0] == outputs[1], f'Output mismatch for {label}'
        samples = {name: [] for name in binaries}
        for iteration in range(3 + args.repetitions):
            order = ['before', 'after'] if iteration % 2 == 0 else ['after', 'before']
            for name in order:
                start = time.perf_counter()
                subprocess.run([binaries[name], *command], env=env, check=True, stdout=subprocess.DEVNULL)
                elapsed = (time.perf_counter() - start) * 1000
                if iteration >= 3:
                    samples[name].append(elapsed)
        results[label] = {name: summarize(values) for name, values in samples.items()}
    print(json.dumps({'rows': args.rows + 2, 'warmups': 3, 'repetitions': args.repetitions,
                      'results': results}, indent=2))
