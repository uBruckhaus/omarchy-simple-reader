"""First-use setup, runnable with system Python before the reader exists."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import selectors
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'reader'))
import languages  # noqa: E402  (stdlib only, shared with the reader runtime)
import lock_install  # noqa: E402
lock_install.LOCKS = ROOT / 'reader'
DATA = Path.home() / '.local/share/kindle-reader'
UNIT = Path.home() / '.config/systemd/user/ocrvox.service'
PROGRESS = DATA / 'setup-progress.json'
PACKAGES = {'grim': 'grim', 'slurp': 'slurp', 'magick': 'imagemagick',
            'tesseract': 'tesseract', 'mpv': 'mpv', 'wtype': 'wtype',
            'quickshell': 'quickshell', 'hyprctl': 'hyprland', 'pactl': 'libpulse'}
MODULES = ('PySide6', 'kokoro_onnx', 'numpy', 'soundfile', 'onnxruntime')
# Every pip install takes exact files from a lock with sha256 hashes (reader/lock-*.txt,
# installed by reader/lock_install.py into a runtime made fresh from the system Python).
# Nothing starts the runtime's Python before its lock receipt is checked against this
# plugin's current locks: the launcher and the service run check_command() with the system
# Python first and stop when it fails.
SAFE_PATH = re.compile(r'[A-Za-z0-9._/+-]+')
MANAGED = '# Managed by ubruckhaus.simple-reader'
OVERRIDE = 'read-aloud-runtime.conf'
KOKORO_LAUNCHER_MARKERS = ('Kindle Reader Kokoro-82M TTS Wrapper', 'Managed by Read Aloud',
                           'Managed by ubruckhaus.simple-reader')
current = None  # (helper process, its scope or None)
phase = ''


def missing_packages(language):
    result = [package for command, package in PACKAGES.items() if not shutil.which(command)]
    if shutil.which('tesseract'):
        available = subprocess.run(['tesseract', '--list-langs'], capture_output=True, text=True, timeout=10).stdout.split()
        for lang in dict.fromkeys(('eng', languages.ocr_language(language))):
            if lang not in available and not (DATA / 'tessdata' / (lang + '.traineddata')).is_file():
                result.append('tesseract-data-' + lang)
    else:
        result.extend('tesseract-data-' + lang for lang in dict.fromkeys(('eng', languages.ocr_language(language))))
    return list(dict.fromkeys(result))


def app_sources(reader):
    """The files setup installs into DATA/app (and the bridge compares with the installed ones)."""
    return sorted(source for source in Path(reader).iterdir()
                  if (source.suffix in ('.py', '.qml') or (source.name.startswith('lock-') and source.suffix == '.txt'))
                  and not source.name.startswith('test_'))


def app_current(data=None, root=None):
    """Whether every source file in ROOT/reader matches its installed regular user-owned copy in DATA/app."""
    app = (data or DATA) / 'app'
    try:
        sources = app_sources((root or ROOT) / 'reader')
    except OSError:
        return False
    if not sources:
        return False
    for source in sources:
        target = app / source.name
        try:
            fd = os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o002:
                    return False
                expected = source.read_bytes()
                if info.st_size != len(expected):
                    return False
                chunks = bytearray()
                while len(chunks) <= len(expected):
                    part = os.read(fd, 65536)
                    if not part:
                        break
                    chunks.extend(part)
                if bytes(chunks) != expected:
                    return False
            finally:
                os.close(fd)
        except OSError:
            return False
    return True


def locks():
    """This plugin's lock folder, spelled so it needs no quoting in a unit or shell line."""
    folder = str(ROOT / 'reader')
    if not SAFE_PATH.fullmatch(folder):
        raise RuntimeError('Move the plugin to a folder whose path has only letters, digits and . _ + - /')
    return folder


def check_command(folder=None):
    """The receipt check of the base runtime against this plugin's current lock."""
    return (lock_install.SYSTEM_PYTHON + ' -I ' + (folder or locks()) + '/lock_install.py check '
            '%h/.local/share/kindle-reader/venv base')


def plugin_launcher(folder):
    """This plugin's stdlib-only launcher.py path, validated by SAFE_PATH, or None."""
    if not folder:
        return None
    path = str(Path(folder).parent / 'launcher.py')
    return path if SAFE_PATH.fullmatch(path) else None


def launcher_text(folder):
    """~/.local/bin/simple-reader: thin delegator into this plugin's launcher.py (system Python -I),
    so every plugin update updates receipt verification immediately on disk without waiting for
    asynchronous migration and even when the plugin is disabled."""
    entry = plugin_launcher(folder)
    if not entry:
        return ('#!/usr/bin/env bash\n' + MANAGED + '\n'
                'notify-send -a "Screen Narrator" "Screen Narrator" ' +
                shlex.quote(lock_install.NEEDS_SETUP) + ' 2>/dev/null\nexit 1\n')
    return ('#!/usr/bin/env bash\n' + MANAGED + '\n'
            'exec ' + lock_install.SYSTEM_PYTHON + ' -I -B ' + entry + ' "$@"\n')


def desktop_text(folder):
    """~/.local/share/applications/simple-reader.desktop rendered to invoke this plugin's
    launcher.py directly via system Python -I -B (or /usr/bin/false if the plugin path is unsafe)."""
    template = (ROOT / 'screen-narrator.desktop').read_text()
    entry = plugin_launcher(folder)
    cmd = (lock_install.SYSTEM_PYTHON + ' -I -B ' + entry) if entry else '/usr/bin/false'
    lines = []
    for line in template.splitlines():
        if line.startswith('Exec=@LAUNCHER@'):
            rest = line[len('Exec=@LAUNCHER@'):]
            lines.append('Exec=' + cmd + (rest if entry else ''))
        elif line.startswith('Exec=simple-reader'):
            rest = line[len('Exec=simple-reader'):]
            lines.append('Exec=' + cmd + (rest if entry else ''))
        else:
            lines.append(line)
    return '\n'.join(lines) + '\n'


class Busy(RuntimeError):
    """setup.lock is held: setup or another migration is changing the entry points."""


def read_own(path, limit=65536):
    """The text of a regular file of this user, opened without following a link and without
    blocking, at most `limit` bytes; None when it does not exist. RuntimeError otherwise (a link,
    not a regular file, someone else's, too large)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RuntimeError(f'{path} is not a plain file of yours') from error
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
            raise RuntimeError(f'{path} is not a plain file of yours')
        data = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise RuntimeError(f'{path} is not a plain file of yours')
    return data.decode('utf-8')


def write_file(path, text, mode):
    """Replaces `path` atomically (a link at `path` is replaced, not followed)."""
    fd, temporary = tempfile.mkstemp(prefix='.screen-narrator-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            output.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def service_override(folder):
    """(path, current text or None, wanted text) of the managed ocrvox.service drop-in. It
    replaces the start command and the condition of every earlier unit; folder None (a plugin
    path that cannot be written into a unit) makes the condition always skip the start.
    A linked drop-in folder or file, or one that is not this user's plain file, is refused."""
    drop = UNIT.with_name('ocrvox.service.d')
    if drop.is_symlink() or (drop.exists() and not drop.is_dir()):
        raise RuntimeError(f'{drop} is not a plain folder; remove it and run setup again')
    override = drop / OVERRIDE
    old = read_own(override)
    # Keep a user-chosen Qwen model folder across upgrades.
    kept = [line for line in (old or '').splitlines()
            if line.startswith('Environment=QWEN_TTS_MODEL_DIR=')][-1:]
    entry = plugin_launcher(folder)
    start_cmd = (lock_install.SYSTEM_PYTHON + ' -I -B ' + entry + ' --service') if entry else '/usr/bin/false'
    text = MANAGED + '''
[Service]
# Stopping the reader ends its whole cgroup, installers included; 30 s leaves the
# installer supervisors their 5 s TERM grace and the reaping after it.
KillMode=control-group
TimeoutStopSec=30
# The runtime starts only with a current lock receipt (otherwise the start is skipped).
ExecCondition=
ExecCondition=''' + (check_command(folder) if folder else '/usr/bin/false') + '''
ExecStart=
ExecStart=''' + start_cmd + '''
Environment=OCRVOX_BAR_WIDGET=1
Environment=PYTHONDONTWRITEBYTECODE=1
''' + ('Environment=SCREEN_NARRATOR_LOCKS=' + folder + '\n' if folder else '')
    return override, old, text + ''.join(line + '\n' for line in kept)


def runtime_verified():
    """The runtime has a current receipt for this plugin's lock (nothing of it runs)."""
    return lock_install.verified(DATA / 'venv', 'base') and (DATA / 'venv/bin/python').is_file()


def runtime_ready():
    python = DATA / 'venv/bin/python'
    if not runtime_verified():
        return False
    code = 'import importlib.util; import sys; sys.exit(not all(importlib.util.find_spec(m) for m in ' + repr(MODULES) + '))'
    try:
        return subprocess.run([str(python), '-c', code], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def setup_state():
    try:
        state = json.loads(PROGRESS.read_text())
        if state.get('busy') and not setup_pid(state.get('pid'), state.get('start')):
            return dict(busy=False, message='Setup was interrupted. Retry setup.', phase='error')
        return state
    except (OSError, ValueError, TypeError):
        return dict(busy=False, message='', phase='idle')


def process_start(pid, proc='/proc'):
    """Start time of a process in clock ticks since boot (/proc/<pid>/stat field 22), or None."""
    try:
        stat = (Path(proc) / str(pid) / 'stat').read_text()
        return int(stat[stat.rindex(')') + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def setup_pid(pid, start=None, proc='/proc'):
    """Whether pid is still the setup run that wrote the progress file: this user's Python
    running this setup_backend.py, started at the recorded time (a reused pid fails)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or not isinstance(start, int):
        return False
    try:
        process = Path(proc) / str(pid)
        argv = (process / 'cmdline').read_bytes().split(b'\0')
        return (process.stat().st_uid == os.getuid() and str(ROOT / 'setup_backend.py').encode() in argv
                and Path(os.readlink(process / 'exe')).name.startswith('python')
                and process_start(pid, proc) == start)
    except OSError:
        return False


def report(message, stage=None, busy=True):
    global phase
    if stage:
        phase = stage
    DATA.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.setup-', dir=DATA)
    with os.fdopen(fd, 'w') as output:
        json.dump(dict(message=message, phase=phase, busy=busy, pid=os.getpid(),
                       start=process_start(os.getpid())), output)
    os.replace(name, PROGRESS)
    print(message, flush=True)


def scope_gone(scope, launcher):
    """Ends a helper: its scope is stopped (TERM to every process in it, KILL after 10 s),
    the launcher (systemd-run, then the helper itself; still our unreaped child) is killed
    and reaped, so a scope registered late can no longer start anything, and only then is
    systemd asked. Retries until systemd reports the scope inactive or failed, so setup
    keeps its ownership (busy state, lock) for as long as that takes."""
    pause = 1
    while True:
        try:
            subprocess.run(['systemctl', '--user', 'stop', '--', scope], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
        if launcher.poll() is None:
            launcher.kill()
        launcher.wait()
        try:
            subprocess.run(['systemctl', '--user', 'stop', '--', scope], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            state = subprocess.run(['systemctl', '--user', 'is-active', '--', scope], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            state = ''
        if state in ('inactive', 'failed'):
            return
        try:
            report('Waiting for setup helper ' + scope + ' to stop…')
        except Exception:
            pass
        time.sleep(pause)
        pause = min(pause * 2, 30)


def run(args, stream=False, contained=True):
    """Runs one helper. contained: in its own transient systemd scope, stopped (and
    confirmed stopped) when the helper exits, fails or setup is cancelled. Only the
    root package transaction runs uncontained: this user cannot stop it anyway."""
    global current
    scope = 'screen-narrator-setup-' + os.urandom(8).hex() + '.scope' if contained else None
    argv = (['systemd-run', '--user', '--scope', '--quiet', '--collect', '--unit=' + scope,
             '-p', 'TimeoutStopSec=10s', '--'] if scope else []) + [str(a) for a in args]
    # A Cancel arriving now must find the helper it has to stop.
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGINT})
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        current = (proc, scope)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)
    tail, pending, code = [], b'', None
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                ready = selector.select(1.0)
                if proc.poll() is not None:
                    break  # exited; whatever still holds or fills the pipe is ended with the scope
                if not ready:
                    continue
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                pending += chunk
                *lines, pending = pending.split(b'\n')
                if len(pending) > 65536:
                    lines, pending = lines + [pending], b''
                for raw in lines:
                    line = raw.decode('utf-8', 'replace').strip()
                    tail = (tail + [line])[-8:]
                    if stream and line:
                        report(line)
        code = proc.wait()
    finally:
        if scope is not None:
            scope_gone(scope, proc)
        elif proc.poll() is None:
            proc.wait()  # the root transaction; it cannot be stopped by this user
        proc.stdout.close()
        proc.wait()
        current = None
    if code:
        raise RuntimeError('\n'.join(tail)[-1200:] or 'Command failed: ' + str(args[0]))


def interrupted(*_):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        report('Cancelling setup…', 'cancelling')
    except Exception:
        pass  # a failed status write (full disk) must not skip the cleanup
    try:
        if current is not None:
            proc, scope = current
            if scope is not None:
                scope_gone(scope, proc)  # returns only once systemd confirms it
            else:
                proc.wait()  # a root package transaction finishes on its own
    finally:
        # Setup ownership (busy state, lock) ends only once no helper is left.
        try:
            report('Setup cancelled. Installed files are kept; you can retry.', 'cancelled', False)
        except Exception:
            pass
        os._exit(130)


def managed_service(text):
    return ('Managed by ubruckhaus.simple-reader' in text or
            ('Description=Simple Reader' in text and
             any(path in text for path in ('.local/bin/ocrvox', 'kindle-reader/app/reader.py'))))


def install_launcher(backup):
    """Preserve the desktop ID and command used by existing shortcut bindings, delegating
    directly into this plugin's launcher.py so updates take effect without migration."""
    folder = locks()
    launcher = Path.home() / '.local/bin/simple-reader'
    desktop = Path.home() / '.local/share/applications/simple-reader.desktop'
    for path in (launcher, desktop):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not path.is_symlink():
            shutil.copy2(path, backup / path.name)
    # The runtime starts only with a receipt for the plugin's current lock; otherwise setup
    # has to repair it. The reader checks its other runtimes against the same locks.
    write_file(launcher, launcher_text(folder), 0o755)
    write_file(desktop, desktop_text(folder), 0o644)
    # Earlier releases wrote ~/.local/bin/kindle-kokoro-tts, which started the runtime's Python
    # unchecked. The reader speaks through its own worker; the launcher is removed (backed up).
    old = Path.home() / '.local/bin/kindle-kokoro-tts'
    try:
        text = old.read_text() if old.is_file() and not old.is_symlink() else ''
    except (OSError, UnicodeError):
        text = ''
    if any(marker in text for marker in KOKORO_LAUNCHER_MARKERS):
        shutil.copy2(old, backup / old.name)
        old.unlink()


def own_text(path, markers):
    """The text of this user's plain file (not a link) carrying one of `markers`, else None."""
    try:
        text = read_own(path)
    except (OSError, RuntimeError, UnicodeError):
        return None
    return text if text is not None and any(marker in text for marker in markers) else None


def migrate():
    """Puts the entry points earlier releases wrote under the receipt check, before anything
    can start the runtime with them: run by the plugin's service (Service.qml → Migration.qml,
    setup_backend.py --migrate) when the shell loads the plugin, before the bar widget offers
    any action, and inside the bridge before every request. Only files
    carrying this plugin's marker change (the old ones backed up, 0600): the
    ~/.local/bin/simple-reader launcher (target of the desktop entry, its actions and shortcut
    bindings) is rewritten with the check, the unchecked ~/.local/bin/kindle-kokoro-tts is
    removed, and a managed ocrvox.service (any release, even enabled) gets the current drop-in,
    whose ExecCondition= and ExecStart= replace the unit's, then systemd is reloaded. A reader
    that runs while its runtime has no current receipt (started by an old definition, or before
    a lock changed) is stopped. Nothing is started. Everything is read and changed while holding
    setup.lock; when setup or another migration holds it, Busy is raised. Returns the names of
    the files changed."""
    home = Path.home()
    launcher = home / '.local/bin/simple-reader'
    desktop = home / '.local/share/applications/simple-reader.desktop'
    kokoro = home / '.local/bin/kindle-kokoro-tts'
    if not any(os.path.lexists(path) for path in (UNIT, launcher, desktop, kokoro)):
        return []  # nothing of this plugin installed
    try:
        folder = locks()
    except RuntimeError:
        folder = None  # entry points that never start the runtime (setup asks to move the plugin)
    DATA.mkdir(parents=True, exist_ok=True)
    lock = os.open(DATA / 'setup.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy('Screen Narrator setup or an update of its launchers is running; try again in a moment.')
        # Read only now: what another setup or migration left is what counts.
        try:
            managed_unit = managed_service(read_own(UNIT) or '')
        except (OSError, RuntimeError, UnicodeError):
            managed_unit = False  # not a plain file this plugin wrote: left alone, like setup does
        old_launcher = own_text(launcher, (MANAGED,))
        old_desktop = own_text(desktop, ('X-Read-Aloud-Managed=true',))
        old_kokoro = own_text(kokoro, KOKORO_LAUNCHER_MARKERS)
        changed, backup = [], DATA / 'backups' / (datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '-migrate')

        def keep(name, text):  # the text just read; a backed-up launcher is not runnable (0600)
            backup.mkdir(parents=True, exist_ok=True)
            write_file(backup / name, text, 0o600)

        wanted = launcher_text(folder)
        if old_launcher is not None and old_launcher != wanted:
            keep(launcher.name, old_launcher)
            write_file(launcher, wanted, 0o755)
            changed.append(launcher.name)
        if old_desktop is not None and (ROOT / 'screen-narrator.desktop').is_file():
            wanted_desktop = desktop_text(folder)
            if old_desktop != wanted_desktop:
                keep(desktop.name, old_desktop)
                write_file(desktop, wanted_desktop, 0o644)
                changed.append(desktop.name)
        if old_kokoro is not None:
            keep(kokoro.name, old_kokoro)
            kokoro.unlink(missing_ok=True)
            changed.append(kokoro.name)
        if managed_unit:
            override, old, text = service_override(folder)
            if old != text:
                if old is not None:
                    keep(override.name, old)
                override.parent.mkdir(parents=True, exist_ok=True)
                write_file(override, text, 0o600)
                try:
                    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, timeout=60,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (OSError, subprocess.SubprocessError):
                    # systemd still has the old definition: put the old file back so the next run retries.
                    if old is None:
                        override.unlink(missing_ok=True)
                    else:
                        write_file(override, old, 0o600)
                    raise
                changed.append(override.name)
            # Whether or not the drop-in changed: a reader whose runtime has no current receipt
            # or whose installed app files differ from this plugin does not keep running.
            if not runtime_verified() or not app_current():
                subprocess.run(['systemctl', '--user', 'stop', 'ocrvox.service'], check=True, timeout=60,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return changed
    finally:
        os.close(lock)


def install(language, backend_only=False, engine=None, ocr_language=None, translator=None):
    """Set up the reader: OCR data for `ocr_language` (default: `language`) and a voice for `language`."""
    if not languages.valid(language) or not languages.valid(ocr_language or language):
        raise ValueError('Choose a supported language')
    if engine is None and language not in languages.KOKORO:
        engine = 'piper'  # Kokoro has no voice for this language; Piper does.
        backend_only = True
    if engine == 'piper' and language not in languages.PIPER:
        raise ValueError('Piper has no voice for this language; use Kokoro')
    locks()  # the unit and launcher name this folder: refuse before anything changes
    DATA.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    lock = os.open(DATA / 'setup.lock', flags, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock)
        raise RuntimeError('Setup is already running')
    try:
        existing = UNIT.read_text() if UNIT.exists() else ''
        if existing and not managed_service(existing):
            raise RuntimeError('An unmanaged ocrvox.service exists. Its configuration was preserved; choose a different service before setup.')
        packages = missing_packages(ocr_language or language)
        if packages:
            report('Authorize installation of: ' + ', '.join(packages), 'packages')
            run(['pkexec', 'pacman', '-S', '--needed', '--noconfirm', *packages], contained=False)
        report('Preparing reader Python runtime…', 'runtime')
        python = DATA / 'venv/bin/python'
        # Receipts of earlier releases (lock hash only) get this runtime's identity added.
        for name in ('base', 'build', 'nllb', 'japanese'):
            lock_install.adopt(DATA / 'venv', name)
        lock_install.adopt(DATA / 'piper-runtime', 'piper')
        rt_lock = os.open(DATA / 'runtime.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(rt_lock, fcntl.LOCK_EX)
            if not runtime_ready():
                # The reader runs from this runtime: stop it before the runtime is replaced.
                run(['systemctl', '--user', 'stop', 'ocrvox.service']) if existing else None
                lock_install.rebuild(DATA / 'venv', 'base', lambda argv: run(argv, stream=True), getattr(sys, '_base_executable', sys.executable), DATA / 'backups')
            backup = DATA / 'backups' / datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            backup.mkdir(parents=True)
            report('Updating reader runtime (existing files backed up)…', 'runtime')
            # Stop the known reader before replacing code, preserving service enablement.
            run(['systemctl', '--user', 'stop', 'ocrvox.service']) if existing else None
            app = DATA / 'app'
            app.mkdir(exist_ok=True)
            for source in app_sources(ROOT / 'reader'):
                target = app / source.name
                if target.exists():
                    shutil.copy2(target, backup / source.name)
                fd, temporary = tempfile.mkstemp(prefix='.app-', dir=app)
                os.close(fd)
                shutil.copy2(source, temporary)
                os.replace(temporary, target)
        finally:
            os.close(rt_lock)
        UNIT.parent.mkdir(parents=True, exist_ok=True)
        entry = plugin_launcher(locks())
        if existing:
            shutil.copy2(UNIT, backup / 'ocrvox.service')
        else:
            UNIT.write_text(MANAGED + '''
[Unit]
Description=Screen Narrator OCR and speech
PartOf=graphical-session.target
After=graphical-session.target
[Service]
Type=simple
ExecCondition=''' + check_command() + '''
ExecStart=''' + lock_install.SYSTEM_PYTHON + ' -I -B ' + entry + ''' --service
Restart=on-failure
RestartSec=3
KillMode=control-group
TimeoutStopSec=30
UMask=0077
''')
        # A managed override updates legacy launchers without replacing their unit.
        override, old, text = service_override(locks())
        override.parent.mkdir(exist_ok=True)
        if old is not None:
            write_file(backup / override.name, old, 0o600)
        write_file(override, text, 0o600)
        install_launcher(backup)
        if not backend_only:
            report('Installing selected Kokoro voice…', 'voice')
            run([python, app / 'install_kokoro.py', '--language', language], stream=True)
        run(['systemctl', '--user', 'daemon-reload'])
        run(['systemctl', '--user', 'start', 'ocrvox.service'])
        if engine == 'piper':
            from install_piper import install as install_voice
            install_voice(DATA, language, run, report)
        if translator == 'nllb':
            report('Installing NLLB-200 translator (about 1.4 GB)…', 'translator')
            run([python, app / 'install_nllb.py'], stream=True)
        report('Ready. Test provider voice, then choose Use provider.', 'ready', False)
    except Exception as error:
        report('Setup failed: ' + str(error), 'error', False)
        raise
    finally:
        os.close(lock)


if __name__ == '__main__':
    os.umask(0o077)
    if sys.argv[1:] == ['--migrate']:  # Migration.qml, when the shell loads the plugin
        try:
            changed = migrate()
        except Exception as error:
            print('Screen Narrator: ' + str(error), file=sys.stderr)
            sys.exit(1)
        if changed:
            print('Screen Narrator: put under the runtime receipt check: ' + ', '.join(changed))
        sys.exit(0)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    parser = argparse.ArgumentParser()
    parser.add_argument('--language', choices=sorted(languages.LANGUAGES), default='de')
    parser.add_argument('--backend-only', action='store_true')
    parser.add_argument('--engine', choices=('piper',))
    parser.add_argument('--ocr-language', choices=sorted(languages.LANGUAGES))
    parser.add_argument('--translator', choices=('nllb',))
    options = parser.parse_args()
    try:
        install(options.language, options.backend_only or options.engine is not None, options.engine, options.ocr_language, options.translator)
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
