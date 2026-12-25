"""Measure native picker query-to-render latency with a real controlling PTY."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pty
import resource
import select
import sqlite3
import statistics
import struct
import subprocess
import tempfile
import termios
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('baseline', type=Path)
parser.add_argument('--candidate', type=Path, default=Path('build/atchim'))
parser.add_argument('--candidate-search-mode', choices=['literal', 'fuzzy'], default='literal')
parser.add_argument('--baseline-order', choices=['top', 'bottom'], default='bottom',
                    help='where the baseline places its newest result')
parser.add_argument('--rows', type=int, default=200000)
parser.add_argument('--repetitions', type=int, default=12)
parser.add_argument('--command-words', type=int, default=0,
                    help='append shell arguments to exercise syntax-heavy rendering')
args = parser.parse_args()
if args.rows < 200 or args.repetitions < 1 or args.command_words < 0:
    parser.error('rows must be >= 200, repetitions positive, and command-words nonnegative')
binaries = {'before': str(args.baseline.resolve()), 'after': str(args.candidate.resolve())}


def command(index):
    return f'git status {index}' + ' --flag=value' * args.command_words


def measure(binary, env, query, expected, expected_command, mode):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 120, 0, 0))

    def controlling_terminal():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    usage_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    launched = time.perf_counter()
    process = subprocess.Popen([binary, 'pick'], stdin=slave, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=env | {'ATCHIM_SEARCH_MODE': mode}, preexec_fn=controlling_terminal)
    buffer = bytearray()
    reports = 0

    def pump():
        nonlocal reports
        if select.select([master], [], [], 0.02)[0]:
            buffer.extend(os.read(master, 65536))
            count = buffer.count(b'\x1b[6n')
            if count > reports:
                os.write(master, b'\x1b[1;1R' * (count - reports))
                reports = count

    def wait_for(value):
        deadline = time.monotonic() + 10
        while value not in buffer:
            if time.monotonic() > deadline or process.poll() is not None:
                raise RuntimeError(f'Picker did not render {value!r}; output tail={bytes(buffer[-300:])!r}')
            pump()

    try:
        wait_for(b'200 ranked matches' if mode == 'fuzzy' else b'200 newest matches')
        startup_ms = (time.perf_counter() - launched) * 1000
        # Finish the initial frame and terminal queries outside the timed region.
        deadline = time.monotonic() + 0.12
        while time.monotonic() < deadline:
            pump()
        buffer.clear()
        reports = 0
        if query is None:
            elapsed = startup_ms
        else:
            start = time.perf_counter()
            os.write(master, query.encode())
            wait_for(b'200 ranked matches' if mode == 'fuzzy' and expected == b'200 newest matches' else expected)
            elapsed = (time.perf_counter() - start) * 1000
        # Linux process high-water RSS includes transient index-loading memory.
        status = Path(f'/proc/{process.pid}/status').read_text()
        peak_rss_kib = int(next(line.split()[1] for line in status.splitlines() if line.startswith('VmHWM:')))
        # Validate the actual selection, not only the result-count label.
        os.write(master, b'\t' if expected_command else b'\x03')
        deadline = time.monotonic() + 5
        while process.poll() is None:
            if time.monotonic() > deadline:
                raise RuntimeError('Picker failed to close')
            pump()
        stdout, stderr = process.communicate()
        assert process.returncode == (0 if expected_command else 130), stderr
        assert stdout == expected_command.encode(), stdout
        usage_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_ms = ((usage_after.ru_utime + usage_after.ru_stime) -
                  (usage_before.ru_utime + usage_before.ru_stime)) * 1000
        return elapsed, cpu_ms, peak_rss_kib
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
        os.close(master)
        os.close(slave)


with tempfile.TemporaryDirectory() as tmp:
    env = dict(os.environ, ATCHIM_DB=tmp + '/history.db', ATCHIM_RECORD='1', ATCHIM_IGNORE='',
               ATCHIM_HEIGHT='65%', ATCHIM_PREVIEW='0', TERM='xterm-256color')
    subprocess.run([binaries['after'], 'log', '--', 'rare target'], env=env, check=True)
    with sqlite3.connect(env['ATCHIM_DB']) as db:
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST,CWD) VALUES(?,?,?)',
                       ((command(i), 'remote' if i in (0, args.rows - 1) else 'local', '/project')
                        for i in range(args.rows)))
    results = {}
    for name, query, expected, expected_command in [
        ('startup', None, b'200 newest matches', command(args.rows - 1)),
        ('navigation', '\x1b[5~' * 10, f'git status {args.rows - 101}'.encode(),
         command(args.rows - 101)),
        ('common-command', 'git', b'200 newest matches', command(args.rows - 1)),
        ('rare-old-command', 'rare target', b'1 matches', 'rare target'),
        ('missing-command', 'no-such-command', b'0 matches', ''),
        ('host-filter', '\x14', b'2 matches', command(args.rows - 1)),
    ]:
        # Long syntax-colored rows can clip the navigation marker horizontally.
        if name == 'navigation' and args.command_words:
            continue
        samples = {name: [] for name in binaries}
        cpu_samples = {name: [] for name in binaries}
        memory_samples = {name: [] for name in binaries}
        for iteration in range(2 + args.repetitions):
            order = ['before', 'after'] if iteration % 2 == 0 else ['after', 'before']
            for binary_name in order:
                mode = args.candidate_search_mode if binary_name == 'after' else 'literal'
                keys = '\x1b[6~' * 10 if name == 'navigation' and binary_name == 'before' and args.baseline_order == 'top' else query
                elapsed, cpu_ms, peak_rss_kib = measure(binaries[binary_name], env, keys, expected, expected_command, mode)
                if iteration >= 2:
                    samples[binary_name].append(elapsed)
                    cpu_samples[binary_name].append(cpu_ms)
                    memory_samples[binary_name].append(peak_rss_kib)
        results[name] = {key: {'median_ms': round(statistics.median(values), 3),
                              'min_ms': round(min(values), 3), 'max_ms': round(max(values), 3),
                              'process_cpu_median_ms': round(statistics.median(cpu_samples[key]), 3),
                              'peak_rss_median_kib': statistics.median(memory_samples[key])}
                         for key, values in samples.items()}
    print(json.dumps({'rows': args.rows + 1, 'warmups': 2, 'repetitions': args.repetitions,
                      'command_words': args.command_words, 'candidate_search_mode': args.candidate_search_mode,
                      'baseline_order': args.baseline_order,
                      'results': results}, indent=2))
