"""Exercise the real native picker through a controlling PTY, without fzf."""
import contextlib
import fcntl
import os
from pathlib import Path
import pty
import select
import signal
import sqlite3
import struct
import subprocess
import tempfile
import termios
import time

BINARY = str(Path('build/atchim').resolve())


class Picker:
    def __init__(self, arguments, env, rows=40, columns=120, binary=None):
        self.master, self.slave = pty.openpty()
        self.resize(rows, columns, notify=False)
        self.before = termios.tcgetattr(self.slave)
        self.output = bytearray()
        self.reports = 0

        def terminal():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        self.process = subprocess.Popen(
            [binary or BINARY, *arguments], stdin=self.slave,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, TERM='xterm-256color', **env), preexec_fn=terminal,
        )

    def resize(self, rows, columns, notify=True):
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack('HHHH', rows, columns, 0, 0))
        if notify:
            os.kill(self.process.pid, signal.SIGWINCH)

    def pump(self):
        ready, _, _ = select.select([self.master], [], [], 0.05)
        if ready:
            self.output.extend(os.read(self.master, 65536))
            reports = self.output.count(b'\x1b[6n')
            if reports > self.reports:
                os.write(self.master, b'\x1b[1;1R' * (reports - self.reports))
                self.reports = reports

    def until(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() >= deadline:
                raise AssertionError(f'Picker timeout; rc={self.process.poll()}; UI tail={bytes(self.output[-2500:])!r}')
            self.pump()

    def wait(self, value):
        self.until(lambda: value in self.output)

    def send(self, value):
        # Finish outstanding terminal queries before injecting a user key. This
        # also avoids accidentally joining Escape with a cursor-report reply.
        deadline = time.monotonic() + 2
        quiet = time.monotonic() + 0.15
        while time.monotonic() < quiet and time.monotonic() < deadline:
            before = len(self.output)
            self.pump()
            if len(self.output) != before:
                quiet = time.monotonic() + 0.15
        self.output.clear()
        self.reports = 0
        os.write(self.master, value)

    def finish(self, key, expected=0):
        self.send(key)
        self.until(lambda: self.process.poll() is not None)
        stdout, stderr = self.process.communicate(timeout=2)
        assert self.process.returncode == expected, (self.process.returncode, stderr)
        assert termios.tcgetattr(self.slave) == self.before, 'Terminal settings were not restored'
        assert b'\x1b[?1049h' not in self.output, 'Picker entered the full-screen alternate buffer'
        return stdout

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.communicate()
        os.close(self.slave)
        os.close(self.master)


@contextlib.contextmanager
def picker(arguments, env, **size):
    instance = Picker(arguments, env, **size)
    try:
        yield instance
    finally:
        instance.close()


with tempfile.TemporaryDirectory() as tmp:
    database = str(Path(tmp) / 'history.db')
    env = {'ATCHIM_DB': database, 'XDG_CONFIG_HOME': tmp, 'ATCHIM_HEIGHT': '65%',
           'ATCHIM_BIN': BINARY, 'ATCHIM_RECORD': '1',
           'ATCHIM_IGNORE': '', 'ATCHIM_THEME': 'midnight', 'ATCHIM_SEARCH_MODE': 'literal'}
    subprocess.run([BINARY, 'log', '--', 'initialize'], env=os.environ | env, check=True)
    exact = "printf 'héllo\t世界'\necho done\n\n"
    with sqlite3.connect(database) as db:
        db.execute('DELETE FROM HISTORY')
        db.execute('INSERT INTO HISTORY(COMMAND,HOST,CWD,EXIT_STATUS) VALUES(?,?,?,?)',
                   (exact, 'laptop', str(Path.cwd()), 7))
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST) VALUES(?,?)',
                       [('order-older', 'local'), ('order-newer', 'local')])
        # Put the target beyond the old 5,000-entry window and use a unique ID
        # outside 32-bit range to guard against selection through truncated IDs.
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST,CWD) VALUES(?,?,?)',
                       [(f'newer command {i}', 'remote', '/other') for i in range(6000)])
        db.execute("INSERT INTO HISTORY(ID,COMMAND,HOST,CWD) VALUES(3000000000,'literal%_ marker','laptop','/other')")

    with picker(['pick', '--details', '--', 'héllo'], env) as ui:
        ui.wait(b'1 matches')
        ui.wait(b'COMMAND DETAILS')
        ui.wait(b'exit 7')
        assert b' ago' not in ui.output
        assert '╭'.encode() not in ui.output
        assert b'\x1b[?1049h' not in ui.output
        assert ui.finish(b'\r') == exact.encode()
    for key, action in [(b'\r', b'execute:'), (b'\t', b'insert:'), (b'\x19', b'execute:')]:
        with picker(['pick', '--shell', '--', 'héllo'], env) as ui:
            ui.wait(b'1 matches')
            assert ui.finish(key) == action + exact.encode()
    with picker(['pick', '--', 'literal%_'], env) as ui:
        ui.wait(b'1 matches')
        assert ui.finish(b'\r') == b'literal%_ marker'

    # Newest is displayed last and selected initially; Up goes older, Down returns.
    with picker(['pick', '--', 'order-'], env) as ui:
        ui.wait(b'2 matches')
        assert ui.output.index(b'order-older') < ui.output.index(b'order-newer')
        assert ui.finish(b'\t') == b'order-newer'
    with picker(['pick', '--', 'order-'], env) as ui:
        ui.wait(b'2 matches')
        ui.send(b'\x1b[A')
        assert ui.finish(b'\t') == b'order-older'
    with picker(['pick', '--', 'order-'], env) as ui:
        ui.wait(b'2 matches')
        ui.send(b'\x1b[A\x1b[B')
        assert ui.finish(b'\t') == b'order-newer'

    # Incremental search can reach old commands without loading the full table.
    with picker(['pick'], env) as ui:
        ui.wait(b'200 newest matches')
        ui.send('héllo'.encode())
        ui.wait(b'1 matches')
        assert ui.finish(b'\r') == exact.encode()

    with picker(['pick', '--cwd'], env) as ui:
        ui.wait(b'1 matches')
        ui.send(b'\x04')  # All directories.
        ui.wait(b'200 newest matches')
        ui.send(b'\x04')  # Current directory again.
        ui.wait(b'1 matches')
        assert ui.finish(b'\r') == exact.encode()

    with picker(['pick'], env) as ui:
        ui.wait(b'200 newest matches')
        ui.send(b'\x14')  # Host of selected entry: laptop.
        ui.wait(b'2 matches')
        ui.send(b'\x1b[A')
        # Wait until the selection has moved, then accept the multiline command.
        ui.until(lambda: len(ui.output) > 10)
        assert ui.finish(b'\r') == exact.encode()

    # Scroll beyond the viewport, then resize and toggle details. The focused
    # command must stay visible and selection must still refer to the full list.
    # Disable color so syntax highlighting does not split the matched command.
    with picker(['pick'], dict(env, NO_COLOR='1'), rows=16, columns=70) as ui:
        ui.wait(b'200 newest matches')
        # A full list must display the selected newest row, not merely return it.
        ui.wait('›'.encode())
        ui.wait(b'literal%_')
        ui.send(b'\x1b[5~' * 5)  # Page up toward older history, to result 50.
        ui.wait(b'newer command 5950')
        ui.send(b'\x1f')  # Narrow details panel reduces the visible list.
        ui.wait(b'COMMAND DETAILS')
        ui.resize(35, 110)
        assert ui.finish(b'\t') == b'newer command 5950'

    # Reusing the same query shape must use the new needle, not an earlier match.
    with picker(['pick', '--', 'héllo'], env) as ui:
        ui.wait(b'1 matches')
        ui.send(b'\x15newer command 5999')
        ui.wait(b'1 matches')
        ui.wait(b'newer command 5999')
        ui.send(b'\x15' + 'héllo'.encode())
        ui.wait(b'1 matches')
        assert ui.finish(b'\t') == exact.encode()

    # A cached statement must release its read transaction between requests.
    with picker(['pick', '--', 'refresh target'], env) as ui:
        ui.wait(b'0 matches')
        with sqlite3.connect(database, timeout=1) as db:
            db.execute("INSERT INTO HISTORY(COMMAND) VALUES('refresh target')")
        ui.send(b'\x12')
        ui.wait(b'1 matches')
        assert ui.finish(b'\t') == b'refresh target'

    # Resize with details visible, including a terminal too small for all widgets.
    with picker(['pick', '--details', '--', 'héllo'], env, rows=24, columns=70) as ui:
        ui.wait(b'1 matches')
        ui.resize(10, 30)
        ui.until(lambda: len(ui.output) > 100)
        ui.resize(35, 110)
        assert ui.finish(b'\x1b', expected=130) == b''
    with picker(['pick', '--', 'no such command'], env) as ui:
        ui.wait(b'0 matches')
        assert ui.finish(b'\x03', expected=130) == b''
    with picker(['pick'], env) as ui:
        ui.wait(b'200 newest matches')
        ui.process.terminate()
        ui.until(lambda: ui.process.poll() is not None)
        assert termios.tcgetattr(ui.slave) == ui.before

    # Theme selection is native too; no fzf executable is involved.
    with picker(['themes', 'pick'], env) as ui:
        ui.wait(b'catppuccin-mocha')
        ui.finish(b'\x1b', expected=0)
        assert not (Path(tmp) / 'atchim/theme').exists()
    with picker(['themes', 'pick'], env) as ui:
        ui.wait(b'catppuccin-mocha')
        ui.finish(b'\r')
        assert (Path(tmp) / 'atchim/theme').read_text() == 'catppuccin-mocha\n'

    # Test the generated widget's byte-preserving handoff, without a live ZLE.
    script = '''eval "$("$ATCHIM_BIN" init zsh)"
function zle() { return 0; }
function __atchim_search_cmd() { printf 'insert:%s' "$EXACT_COMMAND"; }
BUFFER=old
_atchim_search
print -rn -- "$LBUFFER"
'''
    result = subprocess.run(['zsh', '-f', '-c', script], env=os.environ | env | {'EXACT_COMMAND': exact},
                            capture_output=True, check=True)
    assert result.stdout == exact.encode(), result.stdout

    legacy = str(Path(tmp) / 'legacy.db')
    with sqlite3.connect(legacy) as db:
        db.execute('CREATE TABLE HISTORY(ID INTEGER PRIMARY KEY,COMMAND TEXT,HOST TEXT,TIME TEXT)')
        db.execute("INSERT INTO HISTORY VALUES(1,'old command','local','2020-01-01')")
    with picker(['pick', '--details'], env | {'ATCHIM_DB': legacy}) as ui:
        ui.wait(b'1 matches')
        ui.wait(b'unknown')
        assert ui.finish(b'\r') == b'old command'
    # Discover columns added by another process while the picker stays open.
    with picker(['pick', '--details'], env | {'ATCHIM_DB': legacy}) as ui:
        ui.wait(b'1 matches')
        subprocess.run([BINARY, 'log', '--cwd', str(Path.cwd()), '--exit-status', '7',
                        '--', 'migrated command'], env=os.environ | env | {'ATCHIM_DB': legacy}, check=True)
        ui.send(b'\x12')
        ui.wait(b'2 matches')
        ui.wait(b'exit 7')
        assert ui.finish(b'\t') == b'migrated command'
    with picker(['pick'], env | {'ATCHIM_DB': str(Path(tmp) / 'missing.db')}) as ui:
        ui.wait(b'0 matches')
        assert ui.finish(b'\x1b', expected=130) == b''
        assert not (Path(tmp) / 'missing.db').exists()

print('Native picker checks passed: exact recall, full-history search, filters, literal queries, resize, cancellation, terminal restoration, themes, zsh handoff, legacy/empty databases.')

# The optimized matcher must keep SQLite instr(lower(...)) semantics, including
# ASCII case folding, literal punctuation, Unicode, NULs, and very long queries.
with tempfile.TemporaryDirectory() as tmp:
    database = str(Path(tmp) / 'matching.db')
    env = {'ATCHIM_DB': database, 'ATCHIM_RECORD': '1', 'ATCHIM_IGNORE': '',
           'ATCHIM_HEIGHT': '65%', 'ATCHIM_PREVIEW': '0', 'ATCHIM_SEARCH_MODE': 'literal'}
    subprocess.run([BINARY, 'log', '--', 'seed'], env=os.environ | env, check=True)
    long_query = 'a' * 50001 + 'END'
    rows = [('literal %_\\ marker', 'local'), ('Alpha MIXED Case', 'local'),
            ('héllo 世界', 'local'), ('prefix\x00suffix', 'local'),
            ('embedded host', 'prefix\x00suffixhost'), ('long ' + long_query, 'local')]
    with sqlite3.connect(database) as db:
        db.execute('DELETE FROM HISTORY')
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST) VALUES(?,?)', rows)
        db.commit()
        for query in ['%_\\', 'mixed case', '世界', 'suffix', 'suffixhost', 'HÉLLO', 'no match', long_query]:
            expected = db.execute('SELECT COMMAND FROM HISTORY WHERE instr(lower(COMMAND),lower(?))>0 '
                                  'OR instr(lower(HOST),lower(?))>0 ORDER BY ID DESC LIMIT 200',
                                  (query, query)).fetchall()
            with picker(['pick', '--', query], env) as ui:
                ui.wait(f'{len(expected)} matches'.encode())
                actual = ui.finish(b'\t' if expected else b'\x03', expected=0 if expected else 130)
                assert actual == (expected[0][0].encode() if expected else b''), query[:80]
print('Picker matcher checks passed against SQLite: case folding, literal wildcards, Unicode, embedded NULs, long queries.')

# Fuzzy mode builds a deduplicated snapshot while preserving scoped invocations.
with tempfile.TemporaryDirectory() as tmp:
    database = str(Path(tmp) / 'fuzzy.db')
    env = {'ATCHIM_DB': database, 'ATCHIM_SEARCH_MODE': 'fuzzy',
           'ATCHIM_RECORD': '1', 'ATCHIM_IGNORE': '', 'ATCHIM_HEIGHT': '65%'}
    subprocess.run([BINARY, 'log', '--', 'seed'], env=os.environ | env, check=True)
    exact = "printf 'héllo\t世界'\necho done\n\n"
    with sqlite3.connect(database) as db:
        db.execute('DELETE FROM HISTORY')
        rows = [('git checkout main', 'local', str(Path.cwd()), 7)] * 8
        rows += [('git checkout main', 'remote', '/elsewhere', 0),
                 ('gco exact', 'local', str(Path.cwd()), 0),
                 ('good compile output', 'local', str(Path.cwd()), 0),
                 (exact, 'local', str(Path.cwd()), 0),
                 ('probe ê©', 'local', str(Path.cwd()), 0)]
        db.executemany('INSERT INTO HISTORY(COMMAND,HOST,CWD,EXIT_STATUS) VALUES(?,?,?,?)', rows)
    with picker(['pick', '--', 'gco'], env) as ui:
        ui.wait(b'3 matches')
        # Contiguous matches beat a much more frequent scattered match.
        assert ui.finish(b'\t') == b'gco exact'
    with picker(['pick', '--cwd', '--details', '--', 'git checkout'], env) as ui:
        ui.wait(b'1 matches')  # Repeated runs collapse into one command.
        ui.wait(b'exit 7')    # Latest matching context, not the remote run.
        assert ui.finish(b'\t') == b'git checkout main'
    with picker(['pick', '--', 'checkout'], env) as ui:
        ui.wait(b'1 matches')
        ui.send(b'\x14')  # Select remote scope, then try a nonmatching directory.
        ui.wait(b'1 matches')
        ui.send(b'\x04')
        ui.wait(b'0 matches')
        assert ui.finish(b'\x03', expected=130) == b''
    with picker(['pick', '--', '世界'], env) as ui:
        ui.wait(b'1 matches')
        assert ui.finish(b'\t') == exact.encode()
    # The bytes of é must not match pieces of unrelated Unicode codepoints.
    with picker(['pick', '--', 'probe é'], env) as ui:
        ui.wait(b'0 matches')
        assert ui.finish(b'\x03', expected=130) == b''
    # A new write or deletion invalidates the snapshot even without Ctrl-R.
    with picker(['pick', '--', 'refreshunique'], env) as ui:
        ui.wait(b'0 matches')
        with sqlite3.connect(database) as db:
            db.execute("INSERT INTO HISTORY(COMMAND) VALUES('refreshunique')")
        ui.send(b'\x15refreshunique')
        ui.wait(b'1 matches')
        with sqlite3.connect(database) as db:
            db.execute("DELETE FROM HISTORY WHERE COMMAND='refreshunique'")
        ui.send(b'\x12')
        ui.wait(b'0 matches')
        assert ui.finish(b'\x03', expected=130) == b''
    with picker(['pick', '--search-mode', 'literal', '--', 'gco'], env) as ui:
        ui.wait(b'1 matches')
        assert ui.finish(b'\t') == b'gco exact'
    with picker(['pick', '--search-mode', 'fuzzy', '--', 'gco'], env | {'ATCHIM_SEARCH_MODE': 'literal'}) as ui:
        ui.wait(b'3 matches')
        assert ui.finish(b'\t') == b'gco exact'
    # Frecency breaks equal-quality ties; original IDs still break final ties.
    with sqlite3.connect(database) as db:
        db.execute('DELETE FROM HISTORY')
        db.executemany('INSERT INTO HISTORY(COMMAND) VALUES(?)', [('rank frequent',)] * 8 + [('rank newer',)])
    with picker(['pick'], env) as ui:
        ui.wait(b'2 matches')
        assert ui.finish(b'\t') == b'rank newer'
    with picker(['pick', '--', 'rank'], env) as ui:
        ui.wait(b'2 matches')
        assert ui.finish(b'\t') == b'rank frequent'
    for arguments in [['pick', '--search-mode'], ['pick', '--search-mode', 'unknown']]:
        result = subprocess.run([BINARY, *arguments], env=os.environ | env, capture_output=True)
        assert result.returncode == 1 and b'literal or fuzzy' in result.stderr
print('Fuzzy picker checks passed: ranking, deduplication, exact recall, Unicode, scoped context, refresh, deletion, mode selection.')

# Exercise the real shell Up binding, including the visible initial selection.
with tempfile.TemporaryDirectory() as tmp:
    database = str(Path(tmp) / 'shell.db')
    capture = str(Path(tmp) / 'selection')
    env = {'ATCHIM_DB': database, 'ATCHIM_BIN': BINARY, 'ZDOTDIR': tmp,
           'CAPTURE': capture, 'ATCHIM_RECORD': '0', 'ATCHIM_HEIGHT': '65%',
           'ATCHIM_THEME': 'midnight'}
    subprocess.run([BINARY, 'log', '--', 'seed'], env=os.environ | env | {'ATCHIM_RECORD': '1'}, check=True)
    with sqlite3.connect(database) as db:
        db.execute('DELETE FROM HISTORY')
        db.executemany('INSERT INTO HISTORY(COMMAND) VALUES(?)', [(f'command-{i:03d}',) for i in range(200)])
    Path(tmp, '.zshrc').write_text('''exec > /dev/tty 2>/dev/tty
PS1='READY> '
eval "$("$ATCHIM_BIN" init zsh)"
_capture_selection() {
    print -rn -- "$BUFFER" > "$CAPTURE"
    BUFFER=exit
    zle accept-line
}
zle -N _capture_selection
bindkey '^X' _capture_selection
''')
    for mode in ['literal', 'fuzzy']:
        with picker(['-d', '-i'], env | {'ATCHIM_SEARCH_MODE': mode}, binary='zsh') as ui:
            ui.wait(b'READY> ')
            ui.send(b'\x1b[A')
            ui.wait(b'200 ranked matches' if mode == 'fuzzy' else b'200 newest matches')
            ui.wait('›'.encode())
            ui.wait(b'command-199')
            ui.send(b'\t')
            ui.wait(b'READY> ')
            ui.finish(b'\x18')
            assert Path(capture).read_bytes() == b'command-199'
print('Shell Up checks passed: newest row visibly selected on opening in literal and fuzzy modes.')
