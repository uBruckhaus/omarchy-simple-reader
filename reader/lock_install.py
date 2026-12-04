"""Hash-locked pip installs into the reader's private Python runtimes.

Each runtime records which lock it was verified against: the receipt
`<prefix>/.verified-<name>` holds the SHA256 of `lock-<name>.txt` and the identity of the
runtime folder it was written in (its inode). A runtime counts as ready for a lock only
with a current receipt: read without following links, owned by this user and writable
by no one else, matching the current lock and this very runtime folder. A runtime from
an older release (or one replaced by hand) is made again from the system Python by
rebuild(), never trusted because its modules import.

The current locks are the plugin checkout's (`<plugin>/reader/lock-*.txt`), never the
copies setup leaves in the installed app: the launcher and the ocrvox.service condition
run `/usr/bin/python3 -I <plugin>/reader/lock_install.py check <prefix> <name>` before a
runtime's Python, the bridge calls verified() before it starts the service, and the
installed reader gets the plugin's lock folder as SCREEN_NARRATOR_LOCKS (from the service
and the launcher), so a plugin update with a new lock makes every check fail until setup.
Stdlib only: setup runs it with the system Python, the installers with the runtime's.
"""
import hashlib
import os
import stat
import sys
from pathlib import Path
import shutil
import time

HERE = Path(__file__).resolve().parent
PIP = ('--disable-pip-version-check', '--require-hashes', '--only-binary=:all:', '--no-deps')
# Source packages without a CPython 3.14 wheel, built against lock-build.txt only.
EXTRA = {'japanese': ('--no-binary=mojimoji', '--no-binary=unidic-lite', '--no-build-isolation')}
NEEDS = {'japanese': ('build',)}
NEEDS_SETUP = 'The reader runtime needs repair: choose Set up reader runtime first.'
NOFOLLOW = os.O_NOFOLLOW | os.O_CLOEXEC
SYSTEM_PYTHON = '/usr/bin/python3'  # runs the receipt check, never a runtime's Python


# The plugin's reader/ folder (see the module docstring); this folder when run from there.
LOCKS = Path(os.environ.get('SCREEN_NARRATOR_LOCKS') or HERE)


def lock_file(name):
    return LOCKS / f'lock-{name}.txt'


def digest(name):
    return hashlib.sha256(lock_file(name).read_bytes()).hexdigest()


def marker(prefix, name):
    return Path(prefix) / f'.verified-{name}'


def _private(info):
    """Owned by this user and writable by no one else."""
    return info.st_uid == os.getuid() and not info.st_mode & 0o022


def _receipt(prefix, name):
    """(runtime identity, receipt bytes) without following links: the runtime folder must
    be a real directory of this user, the receipt a small regular file of this user.
    None when either is missing, a link, someone else's or otherwise unreadable."""
    try:
        folder = os.open(prefix, os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW)
    except OSError:
        return None
    try:
        info = os.fstat(folder)
        if not _private(info):
            return None
        fd = os.open(marker(prefix, name).name, os.O_RDONLY | os.O_NONBLOCK | NOFOLLOW, dir_fd=folder)
        try:
            receipt = os.fstat(fd)
            if not stat.S_ISREG(receipt.st_mode) or not _private(receipt) or receipt.st_size > 4096:
                return None
            return f'runtime {info.st_ino}', os.read(fd, 4097)
        finally:
            os.close(fd)
    except OSError:
        return None
    finally:
        os.close(folder)


def verified(prefix, name):
    """Whether `prefix` has a current receipt for lock `name` (see the module docstring).
    Runs nothing from the runtime; callers check this before they start its Python."""
    found = _receipt(prefix, name)
    try:
        return found is not None and found[1] == f'{digest(name)}\n{found[0]}\n'.encode()
    except OSError:
        return False


def adopt(prefix, name):
    """Setup only: a receipt of an earlier release (just the lock's SHA256, written after the
    same hashed install) for the current lock is rewritten with this runtime's identity."""
    found = _receipt(prefix, name)
    try:
        if found is not None and found[1] == f'{digest(name)}\n'.encode():
            complete(prefix, name)
            return True
    except OSError:
        pass
    return False


def install(python, prefix, name, run):
    """Installs every file of lock `name` (and the locks it needs) with its hash checked
    into a runtime made by rebuild(), then records the marker. `run(argv)` raises on failure."""
    for needed in NEEDS.get(name, ()):
        if not verified(prefix, needed):
            install(python, prefix, needed, run)
    marker(prefix, name).unlink(missing_ok=True)
    run([str(python), '-m', 'pip', 'install', *PIP, *EXTRA.get(name, ()), '--force-reinstall',
         '-r', str(lock_file(name))])
    complete(prefix, name)


def complete(prefix, name):
    """Writes the receipt (atomically, 0600) after lock `name` was installed with its hashes."""
    identity = os.lstat(prefix)
    if not stat.S_ISDIR(identity.st_mode):
        raise RuntimeError('The runtime folder is not a directory: ' + str(prefix))
    target = marker(prefix, name)
    temporary = target.with_name(f'.receipt-{os.getpid()}-{os.urandom(4).hex()}')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'w') as output:
            output.write(f'{digest(name)}\nruntime {identity.st_ino}\n')
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def rebuild(prefix, name, run, base_python, backups):
    """A runtime without a current marker is never upgraded in place: it is moved aside
    and made again from `base_python` (the system Python, whose venv module also supplies
    pip), then lock `name` is installed into it. Nothing of the old runtime runs or stays
    importable. On failure the old runtime is put back; after success it is deleted."""
    prefix, old = Path(prefix), None
    base_python = Path(base_python).resolve()  # never an interpreter inside `prefix`
    if prefix.resolve() in base_python.parents:
        raise RuntimeError('Run setup with the system Python')
    if prefix.exists() or prefix.is_symlink():
        Path(backups).mkdir(parents=True, exist_ok=True)
        old = Path(backups) / f'{prefix.name}-{time.strftime("%Y%m%d-%H%M%S")}-{os.getpid()}'
        os.rename(prefix, old)
    try:
        run([str(base_python), '-m', 'venv', str(prefix)])
        install(prefix / 'bin/python', prefix, name, run)
    except Exception:
        shutil.rmtree(prefix, ignore_errors=True)
        if old is not None:
            os.rename(old, prefix)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


if __name__ == '__main__':
    # check PREFIX NAME: exit 0 only with a current receipt. The launchers and the
    # ocrvox.service ExecCondition run this with the system Python before the runtime's.
    if len(sys.argv) != 4 or sys.argv[1] != 'check' or not sys.argv[3].isalpha():
        print('usage: lock_install.py check PREFIX NAME', file=sys.stderr)
        sys.exit(2)
    if not verified(sys.argv[2], sys.argv[3]):
        print(NEEDS_SETUP, file=sys.stderr)
        sys.exit(1)
