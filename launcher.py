"""Verified entry point for Screen Narrator launchers, desktop actions and ocrvox.service.

Runs with the system Python (`/usr/bin/python3 -I`, standard library only) directly from the
plugin directory so every plugin update updates the receipt check immediately on disk, without
waiting for asynchronous migration and even while the plugin is disabled.

Modes:
  launcher.py --service            Verify the base runtime receipt under a shared runtime lock,
                                   then exec DATA/venv/bin/python DATA/app/reader.py.
  launcher.py <command> [value]    Run migrate() synchronously, verify the base runtime receipt,
                                   and send the command over the reader's owner-only Unix socket
                                   (never executing the private venv directly for CLI shortcuts).
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'reader'))

import lock_install  # noqa: E402
import setup_backend as setup  # noqa: E402

# Always check against this plugin checkout's locks, never an inherited env variable.
lock_install.LOCKS = ROOT / 'reader'

CLI_COMMANDS = frozenset({
    'status', 'on', 'off', 'toggle', 'read', 'pause', 'settings',
    'select-area', 'clear-area', 'quit',
})
START_COMMANDS = frozenset({'settings', 'on', 'toggle', 'read', 'select-area', 'clear-area'})
NOFOLLOW = os.O_NOFOLLOW | os.O_CLOEXEC


def _notify(message):
    try:
        subprocess.run(
            ['notify-send', '-a', 'Screen Narrator', 'Screen Narrator', message],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _is_own_file(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022


@contextlib.contextmanager
def _shared_runtime_lock():
    """Acquire a non-blocking shared lock on DATA/runtime.lock (closed on exec via O_CLOEXEC)."""
    setup.DATA.mkdir(parents=True, exist_ok=True)
    fd = os.open(setup.DATA / 'runtime.lock', os.O_RDWR | os.O_CREAT | NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise setup.Busy('Screen Narrator setup is rebuilding the runtime; try again in a moment.') from error
        yield fd
    finally:
        os.close(fd)


def _runtime_dir():
    raw = os.environ.get('XDG_RUNTIME_DIR')
    base = Path(raw) if raw and os.path.isabs(raw) else Path(f'/run/user/{os.getuid()}')
    return base / 'kindle-reader'


def run_service():
    """Verify the current plugin's base lock receipt and installed app code, then exec the daemon."""
    try:
        folder = setup.locks()
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    try:
        with _shared_runtime_lock():
            if not lock_install.verified(setup.DATA / 'venv', 'base') or not setup.app_current():
                print(lock_install.NEEDS_SETUP, file=sys.stderr)
                return 1
            python = setup.DATA / 'venv/bin/python'
            reader = setup.DATA / 'app/reader.py'
            if not python.is_file() or not _is_own_file(reader):
                print(lock_install.NEEDS_SETUP, file=sys.stderr)
                return 1
            os.environ['SCREEN_NARRATOR_LOCKS'] = folder
            os.environ['OCRVOX_BAR_WIDGET'] = '1'
            os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
            os.execv(str(python), [str(python), str(reader)])
    except (OSError, setup.Busy) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 1


def _migrate_with_retry():
    """Run setup.migrate(), briefly retrying if another migration (not full setup) holds setup.lock."""
    deadline = time.monotonic() + 2.0
    while True:
        try:
            setup.migrate()
            return
        except setup.Busy:
            if setup.setup_state().get('busy') or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def run_cli(argv):
    """Handle a desktop shortcut or CLI invocation using only stdlib + the reader's Unix socket."""
    if not argv:
        print('usage: simple-reader <command> [value]', file=sys.stderr)
        return 2
    command = argv[0]
    if command not in CLI_COMMANDS:
        print(f'Unknown command: {command}', file=sys.stderr)
        return 2
    try:
        setup.locks()
    except RuntimeError as error:
        _notify(str(error))
        print(str(error), file=sys.stderr)
        return 1
    try:
        _migrate_with_retry()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        msg = 'Screen Narrator could not verify its launchers: ' + str(error)
        _notify(msg)
        print(msg, file=sys.stderr)
        return 1
    try:
        with _shared_runtime_lock():
            if not setup.runtime_verified() or not setup.app_current():
                _notify(lock_install.NEEDS_SETUP)
                print(lock_install.NEEDS_SETUP, file=sys.stderr)
                return 1
            endpoint = _runtime_dir() / 'control.sock'
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(8)
                connected = False
                if command in START_COMMANDS:
                    for attempt in range(50):
                        try:
                            client.connect(str(endpoint))
                            connected = True
                            break
                        except (FileNotFoundError, ConnectionRefusedError):
                            if attempt == 0:
                                subprocess.run(
                                    ['systemctl', '--user', 'start', 'ocrvox.service'],
                                    check=True, timeout=10,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                )
                            time.sleep(0.1)
                else:
                    try:
                        client.connect(str(endpoint))
                        connected = True
                    except OSError:
                        connected = False
                if not connected:
                    print('Screen Narrator is not running.', file=sys.stderr)
                    return 1
                payload = {'command': command}
                if len(argv) > 1:
                    payload['value'] = argv[1]
                client.sendall((json.dumps(payload) + '\n').encode())
                chunks = bytearray()
                while b'\n' not in chunks:
                    part = client.recv(65536)
                    if not part:
                        break
                    chunks.extend(part)
                    if len(chunks) > 1048576:
                        print('Reader response too large.', file=sys.stderr)
                        return 1
                print(chunks.split(b'\n', 1)[0].decode('utf-8', 'replace').strip())
                return 0
    except (OSError, setup.Busy, subprocess.SubprocessError) as error:
        _notify(str(error))
        print(str(error), file=sys.stderr)
        return 1


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ['--service']:
        return run_service()
    return run_cli(args)


if __name__ == '__main__':
    sys.exit(main())
