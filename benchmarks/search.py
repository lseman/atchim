"""Benchmark index loading, Linux peak RSS, and warm query work without PTY timing."""
import argparse
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--rows', type=int, default=200000)
parser.add_argument('--unique', type=int, default=20000)
args = parser.parse_args()
if not 1 <= args.unique <= args.rows:
    parser.error('require 1 <= unique <= rows')
root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as tmp:
    binary = str(Path(tmp) / 'search-bench')
    flags = ['-std=c++23', '-O3', '-DNDEBUG']
    compiler = shlex.split(os.environ.get('CXX', 'c++'))
    subprocess.run(compiler + flags + ['-Iinclude', 'src/search.cpp', 'benchmarks/search.cpp',
                                     '-lsqlite3', '-o', binary], cwd=root, check=True)
    database = str(Path(tmp) / 'history.db')
    env = dict(os.environ, ATCHIM_DB=database, ATCHIM_RECORD='1', ATCHIM_IGNORE='', ATCHIM_IGNORE_SPACE='0')
    subprocess.run([str(root / 'build/atchim'), 'log', '--', 'uniqueraretarget'], env=env, check=True)
    with sqlite3.connect(database) as db:
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST,CWD) VALUES(?,?,?)',
                       ((f'git status --worktree /project/{i % args.unique}', 'local', '/project')
                        for i in range(args.rows)))
    # Separate processes give independent high-water RSS and index-load samples.
    runs = [json.loads(subprocess.check_output([binary, database])) for _ in range(3)]
    print(json.dumps({'rows': args.rows + 1, 'unique_commands': args.unique + 1,
                      'compiler': subprocess.check_output(compiler + ['--version'], text=True).splitlines()[0],
                      'flags': flags, 'query_warmups': 3, 'query_repetitions': 30,
                      'runs': runs}, indent=2))
