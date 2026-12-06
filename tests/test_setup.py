import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import setup_backend as setup
import bridge


def setUpModule():
    # Bridge requests in these tests never touch the real launchers or service unit;
    # MigrationTests checks migrate() itself, in a temp HOME.
    global _migrate
    _migrate = patch.object(bridge, 'migrate', return_value=[])
    _migrate.start()


def tearDownModule():
    _migrate.stop()


class SetupTests(unittest.TestCase):
    def test_selected_language_only_requires_its_ocr_data(self):
        with patch.object(setup, 'DATA', Path('/nonexistent-screen-narrator-test')), patch('setup_backend.shutil.which', return_value='/usr/bin/tool'), patch('setup_backend.subprocess.run') as run:
            run.return_value.stdout = 'eng'
            self.assertEqual(setup.missing_packages('en'), [])
            self.assertEqual(setup.missing_packages('de'), ['tesseract-data-deu'])
            self.assertEqual(setup.missing_packages('fr'), ['tesseract-data-fra'])
            self.assertEqual(setup.missing_packages('zh'), ['tesseract-data-chi_sim'])

    def test_language_without_kokoro_installs_piper(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); data = base / 'data'; source = base / 'source'
            (source / 'reader').mkdir(parents=True)
            with patch.object(setup, 'DATA', data), patch.object(setup, 'UNIT', base / 'ocrvox.service'), patch.object(setup, 'ROOT', source), patch.object(setup, 'missing_packages', return_value=[]), patch.object(setup, 'runtime_ready', return_value=True), patch.object(setup, 'report'), patch.object(setup, 'install_launcher'), patch.object(setup, 'run') as run, patch('install_piper.install') as piper:
                setup.install('nl')
            piper.assert_called_once()
            self.assertEqual(piper.call_args.args[1], 'nl')
            self.assertFalse(any('install_kokoro.py' in str(c.args[0]) for c in run.call_args_list))

    def test_ocr_language_can_differ_from_voice_language(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / 'source/reader').mkdir(parents=True)
            with patch.object(setup, 'DATA', base / 'data'), patch.object(setup, 'UNIT', base / 'ocrvox.service'), patch.object(setup, 'ROOT', base / 'source'), patch.object(setup, 'missing_packages', return_value=[]) as missing, patch.object(setup, 'runtime_ready', return_value=True), patch.object(setup, 'report'), patch.object(setup, 'install_launcher'), patch.object(setup, 'run'):
                setup.install('en', backend_only=True, ocr_language='de')
            missing.assert_called_once_with('de')
        with self.assertRaises(ValueError):
            setup.install('en', ocr_language='xx')
        with self.assertRaises(ValueError):
            bridge.request({'command': 'setup', 'language': 'en', 'ocr_language': '../de'})

    def test_unknown_language_is_rejected(self):
        for value in ('xx', '../de', 'de\n', None):
            with self.assertRaises(ValueError):
                setup.install(value)
            with self.assertRaises(ValueError):
                bridge.request({'command': 'setup', 'language': value})

    def test_interrupted_setup_is_retryable(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / 'progress.json'
            state.write_text(json.dumps(dict(busy=True, pid=12345)))
            with patch.object(setup, 'PROGRESS', state), patch.object(setup, 'setup_pid', return_value=False):
                self.assertFalse(setup.setup_state()['busy'])
                self.assertEqual(setup.setup_state()['phase'], 'error')

    def test_cancel_ends_every_helper_process_before_releasing_setup(self):
        # A helper that ignores TERM starts a grandchild that leaves the process group
        # (setsid) and ignores TERM too; Cancel (TERM or Ctrl-C) must end both first.
        import os, signal, subprocess, sys, textwrap, time
        root = Path(setup.__file__).resolve().parent
        for signum in (signal.SIGTERM, signal.SIGINT):
            with tempfile.TemporaryDirectory() as folder:
                pids = Path(folder) / 'pids'
                helper = textwrap.dedent(f"""
                    import os, signal, subprocess, sys, time
                    signal.signal(signal.SIGTERM, signal.SIG_IGN)
                    g = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],
                                         start_new_session=True)
                    open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}')
                    print('started', flush=True)
                    time.sleep(60)
                """)
                harness = textwrap.dedent(f"""
                    import signal, sys
                    from pathlib import Path
                    sys.path.insert(0, {str(root)!r})
                    import setup_backend as s
                    s.DATA = Path({folder!r}); s.PROGRESS = s.DATA / 'progress.json'
                    signal.signal(signal.SIGTERM, s.interrupted)
                    signal.signal(signal.SIGINT, s.interrupted)
                    s.run([sys.executable, '-c', {helper!r}], stream=True)
                """)
                proc = subprocess.Popen([sys.executable, '-c', harness], stdout=subprocess.DEVNULL)
                deadline = time.monotonic() + 15
                while not (pids.exists() and len(pids.read_text().split()) == 2) and time.monotonic() < deadline:
                    time.sleep(0.05)
                helper_pid, grandchild = map(int, pids.read_text().split())
                proc.send_signal(signum)
                self.assertEqual(proc.wait(timeout=60), 130)
                for pid in (helper_pid, grandchild):
                    self.assertFalse(Path(f'/proc/{pid}').exists(), pid)
                state = json.loads((Path(folder) / 'progress.json').read_text())
                self.assertEqual((state['phase'], state['busy']), ('cancelled', False))

    def test_unknown_service_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / 'data'
            unit = Path(folder) / 'ocrvox.service'
            unit.write_text('[Service]\nExecStart=/unrelated/program\n')
            with patch.object(setup, 'DATA', data), patch.object(setup, 'UNIT', unit), patch.object(setup, 'report'), patch.object(setup, 'run') as run:
                with self.assertRaisesRegex(RuntimeError, 'unmanaged'):
                    setup.install('en')
                run.assert_not_called()
            self.assertIn('/unrelated/program', unit.read_text())

    def test_legacy_service_gets_runtime_update_and_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); data = base / 'data'; source = base / 'source'
            (data / 'app').mkdir(parents=True); (source / 'reader').mkdir(parents=True)
            (data / 'app/reader.py').write_text('old runtime')
            (source / 'reader/reader.py').write_text('new runtime')
            (source / 'reader/lock-base.txt').write_text('locked')
            (source / 'reader/notes.txt').write_text('not copied')
            unit = base / 'ocrvox.service'
            original = 'Description=Simple Reader local OCR and speech\nExecStart=%h/.local/bin/ocrvox\n'
            unit.write_text(original)
            with patch.object(setup, 'DATA', data), patch.object(setup, 'UNIT', unit), patch.object(setup, 'ROOT', source), patch.object(setup, 'missing_packages', return_value=[]), patch.object(setup, 'runtime_ready', return_value=True), patch.object(setup, 'report'), patch.object(setup, 'install_launcher'), patch.object(setup, 'run') as run:
                setup.install('de', backend_only=True)
            self.assertEqual((data / 'app/reader.py').read_text(), 'new runtime')
            # The installers in app/ find their hash locks next to them.
            self.assertEqual((data / 'app/lock-base.txt').read_text(), 'locked')
            self.assertFalse((data / 'app/notes.txt').exists())
            backups = list((data / 'backups').iterdir())
            self.assertEqual((backups[0] / 'reader.py').read_text(), 'old runtime')
            self.assertEqual(unit.read_text(), original)
            self.assertIn('launcher.py --service', (base / 'ocrvox.service.d/read-aloud-runtime.conf').read_text())
            calls = [c.args[0] for c in run.call_args_list]
            self.assertIn(['systemctl', '--user', 'daemon-reload'], calls)
            self.assertIn(['systemctl', '--user', 'start', 'ocrvox.service'], calls)

    def test_upgrade_keeps_custom_qwen_model_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); data = base / 'data'; source = base / 'source'
            (data / 'app').mkdir(parents=True); (source / 'reader').mkdir(parents=True)
            unit = base / 'ocrvox.service'
            unit.write_text('# Managed by ubruckhaus.simple-reader\n')
            (base / 'ocrvox.service.d').mkdir()
            override = base / 'ocrvox.service.d/read-aloud-runtime.conf'
            override.write_text('[Service]\nEnvironment=QWEN_TTS_MODEL_DIR=/models/qwen\nEnvironment=OTHER=1\n')
            with patch.object(setup, 'DATA', data), patch.object(setup, 'UNIT', unit), patch.object(setup, 'ROOT', source), patch.object(setup, 'missing_packages', return_value=[]), patch.object(setup, 'runtime_ready', return_value=True), patch.object(setup, 'report'), patch.object(setup, 'install_launcher'), patch.object(setup, 'run'):
                setup.install('de', backend_only=True)
            text = override.read_text()
            self.assertIn('Environment=QWEN_TTS_MODEL_DIR=/models/qwen\n', text)
            self.assertNotIn('OTHER=1', text)
            self.assertNotIn('/mnt/', text)

    def test_first_use_status_works_without_backend(self):
        with patch.object(bridge, 'setup_state', return_value={'busy': False}), patch.object(bridge, 'runtime_ready', return_value=False), patch.object(bridge, 'readiness', return_value={'backend_ready': False, 'missing_packages': ['mpv']}), patch('bridge.Path.exists', return_value=False), patch('bridge.Path.read_text', side_effect=OSError):
            state = bridge.request({'command': 'status'})
            self.assertFalse(state['backend_ready'])
            self.assertFalse(state['enabled'])
            self.assertEqual(state['missing_packages'], ['mpv'])

    def test_invalid_setup_language_does_not_spawn(self):
        with patch.object(bridge, 'setup_state', return_value={'busy': False}), patch('bridge.subprocess.Popen') as spawn:
            with self.assertRaises(ValueError):
                bridge.request({'command': 'setup', 'language': '--bad-option'})
            spawn.assert_not_called()

    def test_setup_pid_needs_recorded_start_time(self):
        with tempfile.TemporaryDirectory() as folder:
            process = Path(folder) / '4242'
            process.mkdir()
            (process / 'cmdline').write_bytes(b'/usr/bin/python3\0' + str(setup.ROOT / 'setup_backend.py').encode() + b'\0--language\0en\0')
            (process / 'stat').write_text('4242 (python3 a) S ' + ' '.join(['0'] * 18) + ' 777 0 0\n')
            (process / 'exe').symlink_to('/usr/bin/python3.14')
            self.assertEqual(setup.process_start(4242, folder), 777)
            self.assertTrue(setup.setup_pid(4242, 777, folder))
            self.assertFalse(setup.setup_pid(4242, 778, folder))  # pid reused by a later process
            self.assertFalse(setup.setup_pid(4242, None, folder))  # no recorded start time
            (process / 'exe').unlink()
            (process / 'exe').symlink_to('/usr/bin/nvim')
            self.assertFalse(setup.setup_pid(4242, 777, folder))  # an editor with the script open

    def test_non_object_requests_are_errors(self):
        for payload in ([], None, {'command': []}, {'command': 7}):
            with self.assertRaises(ValueError):
                bridge.request(payload)

    def test_package_transaction_cannot_be_cancelled(self):
        with patch.object(bridge, 'setup_state', return_value={'busy': True, 'phase': 'packages'}), patch('bridge.os.kill') as kill:
            with self.assertRaisesRegex(ValueError, 'transaction'):
                bridge.request({'command': 'cancel-setup'})
            kill.assert_not_called()

    def test_startup_waits_for_connect_not_stale_socket_file(self):
        with patch('bridge.socket.socket') as socket, patch('bridge.subprocess.run') as start, patch('bridge.time.sleep'), \
             patch.object(bridge, 'runtime_verified', return_value=True), \
             patch.object(bridge, 'app_current', return_value=True):
            client = socket.return_value.__enter__.return_value
            client.connect.side_effect = [ConnectionRefusedError(), None]
            client.recv.return_value = b'{"enabled":false}\n'
            self.assertFalse(bridge.socket_request({'command': 'status'})['enabled'])
            self.assertEqual(client.connect.call_count, 2)
            start.assert_called_once()

    def test_launcher_actions_use_updated_runtime_and_preserve_existing_files(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            backup = home / 'backup'; backup.mkdir()
            desktop = home / '.local/share/applications/simple-reader.desktop'
            desktop.parent.mkdir(parents=True)
            desktop.write_text('old entry')
            launcher = home / '.local/bin/simple-reader'
            launcher.parent.mkdir(parents=True)
            launcher.write_text('old launcher')
            with patch('setup_backend.Path.home', return_value=home), patch.object(setup, 'DATA', home / 'data'):
                setup.install_launcher(backup)
            self.assertEqual((backup / 'simple-reader.desktop').read_text(), 'old entry')
            self.assertEqual((backup / 'simple-reader').read_text(), 'old launcher')
            self.assertIn('launcher.py "$@"', launcher.read_text())
            self.assertNotIn('Work/KindleReader', launcher.read_text())
            self.assertTrue(launcher.stat().st_mode & 0o100)
            text = desktop.read_text()
            for command in ('settings', 'toggle', 'on', 'off'):
                self.assertIn('launcher.py ' + command, text)
            self.assertNotIn('Exec=simple-reader', text)
            self.assertIn('Name=Screen Narrator', text)


def fake_runtime(base):
    """A temp HOME layout: source/ (the plugin checkout: launcher.py, setup_backend.py,
    screen-narrator.desktop, reader/lock_install.py, lock-base.txt, languages.py),
    .local/share/kindle-reader/app with copies as setup leaves them, and venv with a fake python
    that records each start in ran.txt. Returns (data, source)."""
    import shutil
    repo = Path(setup.__file__).resolve().parent
    reader = repo / 'reader'
    source = base / 'source'; (source / 'reader').mkdir(parents=True)
    data = base / '.local/share/kindle-reader'; (data / 'venv/bin').mkdir(parents=True); (data / 'app').mkdir(parents=True)
    for name in ('launcher.py', 'setup_backend.py', 'screen-narrator.desktop'):
        shutil.copy2(repo / name, source / name)
    for name in ('lock_install.py', 'lock-base.txt', 'languages.py'):
        shutil.copy2(reader / name, source / 'reader' / name)
        shutil.copy2(reader / name, data / 'app' / name)
    (source / 'reader/reader.py').write_text('# reader\n')
    (data / 'app/reader.py').write_text('# reader\n')
    python = data / 'venv/bin/python'
    python.write_text('#!/bin/sh\necho "$@" >> ' + str(base / 'ran.txt') + '\n')
    python.chmod(0o700)
    return data, source


def complete_with(locks, prefix, name='base'):
    """Writes a receipt with the lock_install (and locks) in `locks`, as setup does."""
    import subprocess, sys
    subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import lock_install; '
                    'lock_install.complete(sys.argv[2], sys.argv[3])', str(locks), str(prefix), name], check=True)


def change_lock(source):
    """A plugin update with a new base lock (the copy in data/app stays the old one)."""
    with (source / 'reader/lock-base.txt').open('a') as lock:
        lock.write('# changed\n')


class ReceiptTests(unittest.TestCase):
    """The private runtime's Python runs only after its lock receipt is checked against the
    plugin's current lock."""

    def test_receipt_matches_lock_and_runtime_and_is_read_without_links(self):
        import lock_install, os, shutil
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); prefix = base / 'venv'; prefix.mkdir()
            self.assertFalse(lock_install.verified(prefix, 'base'))                 # missing
            lock_install.complete(prefix, 'base')
            self.assertTrue(lock_install.verified(prefix, 'base'))                  # valid
            self.assertEqual(lock_install.marker(prefix, 'base').stat().st_mode & 0o777, 0o600)
            with patch.object(lock_install, 'digest', return_value='0' * 64):
                self.assertFalse(lock_install.verified(prefix, 'base'))             # stale: lock changed
            # Another runtime folder (a copy, or one made again) does not inherit the receipt.
            other = base / 'other'; shutil.copytree(prefix, other)
            self.assertFalse(lock_install.verified(other, 'base'))
            # A link (receipt or runtime folder), a foreign-writable receipt or an old one does not count.
            moved = base / 'receipt'; os.rename(lock_install.marker(prefix, 'base'), moved)
            lock_install.marker(prefix, 'base').symlink_to(moved)
            self.assertFalse(lock_install.verified(prefix, 'base'))
            lock_install.marker(prefix, 'base').unlink(); os.rename(moved, lock_install.marker(prefix, 'base'))
            (base / 'link').symlink_to(prefix)
            self.assertFalse(lock_install.verified(base / 'link', 'base'))
            lock_install.marker(prefix, 'base').chmod(0o622)
            self.assertFalse(lock_install.verified(prefix, 'base'))
            lock_install.marker(prefix, 'base').chmod(0o600)
            self.assertTrue(lock_install.verified(prefix, 'base'))
            lock_install.marker(prefix, 'base').write_text(lock_install.digest('base') + '\n')
            self.assertFalse(lock_install.verified(prefix, 'base'))                 # 0.8.6 format

    def test_installed_reader_checks_against_the_plugin_locks_it_is_given(self):
        import subprocess, sys
        with tempfile.TemporaryDirectory() as folder:
            data, source = fake_runtime(Path(folder))
            complete_with(source / 'reader', data / 'venv')
            code = ('import sys; sys.path.insert(0, sys.argv[1]); import lock_install; '
                    'sys.exit(0 if lock_install.verified(sys.argv[2], "base") else 1)')
            def check(env):
                return subprocess.run([sys.executable, '-I', '-c', code, str(data / 'app'), str(data / 'venv')],
                                      env=env).returncode
            self.assertEqual(check({'SCREEN_NARRATOR_LOCKS': str(source / 'reader')}), 0)
            change_lock(source)
            self.assertEqual(check({'SCREEN_NARRATOR_LOCKS': str(source / 'reader')}), 1)   # plugin lock is new
            self.assertEqual(check({}), 0)        # only the stale app copy would still match

    def test_setup_adopts_only_an_old_receipt_of_the_current_lock(self):
        import lock_install
        with tempfile.TemporaryDirectory() as folder:
            prefix = Path(folder)
            lock_install.marker(prefix, 'base').write_text('0' * 64 + '\n')       # older lock
            self.assertFalse(lock_install.adopt(prefix, 'base'))
            self.assertFalse(lock_install.verified(prefix, 'base'))
            lock_install.marker(prefix, 'base').write_text(lock_install.digest('base') + '\n')
            self.assertTrue(lock_install.adopt(prefix, 'base'))
            self.assertTrue(lock_install.verified(prefix, 'base'))
            self.assertFalse(lock_install.adopt(prefix, 'nllb'))                    # none there

    def test_check_command_exit_codes(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            data, source = fake_runtime(Path(folder))
            check = ['/usr/bin/python3', '-I', str(source / 'reader/lock_install.py'), 'check', str(data / 'venv'), 'base']
            self.assertEqual(subprocess.run(check, capture_output=True).returncode, 1)          # missing
            complete_with(source / 'reader', data / 'venv')
            self.assertEqual(subprocess.run(check, capture_output=True).returncode, 0)          # valid
            change_lock(source)
            result = subprocess.run(check, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)                                               # stale
            self.assertIn('Set up reader runtime', result.stderr)
            self.assertEqual(subprocess.run(check[:-1] + ['../base'], capture_output=True).returncode, 2)

    def test_desktop_launcher_runs_the_runtime_only_with_a_receipt_for_the_plugin_lock(self):
        import fcntl, os, socket, subprocess, threading
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source = fake_runtime(home)
            tools = home / 'tools'; tools.mkdir()
            notify = tools / 'notify-send'   # records the notification instead of showing one
            notify.write_text('#!/bin/sh\necho "$@" >> ' + str(home / 'notified.txt') + '\n'); notify.chmod(0o700)
            backup = home / 'backup'; backup.mkdir()
            with patch('setup_backend.Path.home', return_value=home), patch.object(setup, 'DATA', data), \
                 patch.object(setup, 'ROOT', source):
                setup.install_launcher(backup)
            launcher = home / '.local/bin/simple-reader'
            self.assertIn(str(source / 'launcher.py'), launcher.read_text())
            desktop = home / '.local/share/applications/simple-reader.desktop'
            self.assertIn(str(source / 'launcher.py') + ' toggle', desktop.read_text())
            runtime_dir = home / 'rt'; (runtime_dir / 'kindle-reader').mkdir(parents=True)
            env = {'PATH': str(tools), 'HOME': str(home), 'XDG_RUNTIME_DIR': str(runtime_dir)}

            def start_service():
                return subprocess.run(['/usr/bin/python3', '-I', str(source / 'launcher.py'), '--service'],
                                      env=env, capture_output=True).returncode

            def start_cli():
                return subprocess.run(['/usr/bin/bash', str(launcher), 'toggle'], env=env,
                                      capture_output=True).returncode

            # Missing receipt: neither CLI nor --service runs the venv.
            self.assertEqual(start_cli(), 1)
            self.assertEqual(start_service(), 1)
            self.assertFalse((home / 'ran.txt').exists())
            self.assertIn('Set up reader runtime', (home / 'notified.txt').read_text())

            # Valid receipt: --service execs the venv, and CLI talks over control.sock without execing venv.
            complete_with(source / 'reader', data / 'venv')
            self.assertEqual(start_service(), 0)
            self.assertIn('reader.py', (home / 'ran.txt').read_text())
            (home / 'ran.txt').unlink()

            # Held exclusive runtime.lock (setup rebuilding): --service and CLI both fail closed.
            lock_fd = os.open(data / 'runtime.lock', os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(start_service(), 1)
                self.assertEqual(start_cli(), 1)
                self.assertFalse((home / 'ran.txt').exists())
            finally:
                os.close(lock_fd)

            # CLI talks to control.sock (stdlib only, never runs venv directly).
            received = []
            sock_path = runtime_dir / 'kindle-reader/control.sock'
            srv = socket.socket(socket.AF_UNIX)
            srv.bind(str(sock_path))
            srv.listen(1)
            def serve_one():
                conn, _ = srv.accept()
                with conn:
                    received.append(conn.recv(4096))
                    conn.sendall(b'{"enabled":true}\n')
            t = threading.Thread(target=serve_one, daemon=True); t.start()
            try:
                self.assertEqual(start_cli(), 0)
            finally:
                t.join(timeout=3); srv.close()
            self.assertIn(b'"toggle"', received[0])
            self.assertFalse((home / 'ran.txt').exists())

            # Stale reader code in DATA/app (same lock, updated plugin code): immediately refused!
            (source / 'reader/reader.py').write_text('# updated security fix\n')
            self.assertEqual(start_cli(), 1)
            self.assertEqual(start_service(), 1)
            self.assertFalse((home / 'ran.txt').exists())
            (source / 'reader/reader.py').write_text('# reader\n')

            # Inherited SCREEN_NARRATOR_LOCKS cannot redirect lock verification to another folder.
            fake_locks = home / 'evil-locks'; fake_locks.mkdir()
            (fake_locks / 'lock-base.txt').write_text((source / 'reader/lock-base.txt').read_text())
            change_lock(source)
            spoof_env = dict(env, SCREEN_NARRATOR_LOCKS=str(fake_locks))
            self.assertEqual(subprocess.run(['/usr/bin/python3', '-I', '-B', str(source / 'launcher.py'), '--service'],
                                            env=spoof_env, capture_output=True).returncode, 1)
            self.assertEqual(start_cli(), 1)
            self.assertEqual(start_service(), 1)
            self.assertFalse((home / 'ran.txt').exists())

    def test_setup_removes_the_old_unchecked_kokoro_launcher(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source = fake_runtime(home)
            (source / 'screen-narrator.desktop').write_text('[Desktop Entry]\n')
            old = home / '.local/bin/kindle-kokoro-tts'; old.parent.mkdir(parents=True)
            old.write_text('#!' + str(data / 'venv/bin/python') + '\n# Managed by ubruckhaus.simple-reader\nimport runpy\n')
            backup = home / 'backup'; backup.mkdir()
            with patch('setup_backend.Path.home', return_value=home), patch.object(setup, 'DATA', data), \
                 patch.object(setup, 'ROOT', source):
                setup.install_launcher(backup)                   # also on a backend-only setup
                self.assertFalse(old.exists())
                self.assertIn('Managed by ubruckhaus', (backup / 'kindle-kokoro-tts').read_text())
                old.write_text('#!/bin/sh\necho my own tool\n')  # not ours: kept
                setup.install_launcher(backup)
                self.assertTrue(old.exists())

    def test_setup_refuses_a_plugin_path_that_would_need_quoting(self):
        with patch.object(setup, 'ROOT', Path('/home/u/my plugins/simple-reader')), patch.object(setup, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'Move the plugin'):
                setup.install('en')
            run.assert_not_called()

    def test_service_condition_checks_the_receipt_against_the_plugin_lock(self):
        import shlex, subprocess
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); home = base / 'home'; data, source = fake_runtime(home)
            (source / 'reader/reader.py').write_text('x')
            unit = base / 'ocrvox.service'
            with patch.object(setup, 'DATA', base / 'data2'), patch.object(setup, 'UNIT', unit), patch.object(setup, 'ROOT', source), \
                 patch.object(setup, 'missing_packages', return_value=[]), patch.object(setup, 'runtime_ready', return_value=True), \
                 patch.object(setup, 'report'), patch.object(setup, 'install_launcher'), patch.object(setup, 'run'):
                setup.install('de', backend_only=True)
                command = setup.check_command()
            self.assertIn(str(source / 'reader/lock_install.py'), command)
            override = (base / 'ocrvox.service.d/read-aloud-runtime.conf').read_text()
            for text in (unit.read_text(), override):
                self.assertIn('ExecCondition=' + command + '\n', text)
                self.assertLess(text.index('ExecCondition=/'), text.index('ExecStart=/'))
                self.assertIn('launcher.py --service\n', text)
            self.assertIn('ExecCondition=\nExecCondition=/', override)        # replaces older conditions
            self.assertIn('Environment=SCREEN_NARRATOR_LOCKS=' + str(source / 'reader') + '\n', override)
            # The condition itself: skipped (exit 1) without a receipt for the plugin's lock, 0 with one.
            argv = shlex.split(command.replace('%h', str(home)))
            self.assertEqual(subprocess.run(argv, capture_output=True).returncode, 1)
            complete_with(source / 'reader', data / 'venv')
            self.assertEqual(subprocess.run(argv, capture_output=True).returncode, 0)
            change_lock(source)
            self.assertEqual(subprocess.run(argv, capture_output=True).returncode, 1)

    def test_a_changed_lock_alone_asks_for_setup(self):
        import shutil
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); source = base / 'source'; data = base / 'data'
            (source / 'reader').mkdir(parents=True); (data / 'app').mkdir(parents=True)
            for name, text in (('reader.py', 'code'), ('lock-piper.txt', 'old lock'), ('highlight.qml', 'qml')):
                (source / 'reader' / name).write_text(text); shutil.copy2(source / 'reader' / name, data / 'app' / name)
            with patch.object(bridge, 'DATA', data), patch.object(bridge, 'ROOT', source), \
                 patch.object(bridge, 'runtime_ready', return_value=True), patch.object(bridge, 'missing_packages', return_value=[]):
                self.assertTrue(bridge.readiness('en')['backend_ready'])
                (source / 'reader/lock-piper.txt').write_text('new lock')
                self.assertFalse(bridge.readiness('en')['backend_ready'])

    def test_bridge_starts_the_service_only_with_a_current_receipt(self):
        import lock_install
        with tempfile.TemporaryDirectory() as folder:
            data, source = fake_runtime(Path(folder))
            with patch.object(setup, 'DATA', data), patch.object(setup, 'ROOT', source), \
                 patch.object(bridge, 'DATA', data), patch.object(bridge, 'ROOT', source), \
                 patch('bridge.socket.socket') as socket, \
                 patch('bridge.subprocess.run') as start, patch('bridge.time.sleep'):
                client = socket.return_value.__enter__.return_value
                client.connect.side_effect = ConnectionRefusedError()
                with self.assertRaisesRegex(ValueError, 'Set up reader runtime'):    # missing
                    bridge.request({'command': 'on'})
                start.assert_not_called()
                # Status with a stale socket file shows the repair state instead of starting it.
                with patch.object(bridge, 'setup_state', return_value={'busy': False}), \
                     patch.object(bridge, 'readiness', return_value={'backend_ready': False, 'missing_packages': []}), \
                     patch('bridge.Path.exists', return_value=True):
                    state = bridge.request({'command': 'status'})
                self.assertIn('Set up reader runtime', state['status'])
                self.assertFalse(state['enabled'])
                start.assert_not_called()
                lock_install.complete(data / 'venv', 'base')                       # valid
                client.connect.side_effect = [ConnectionRefusedError(), None]
                client.recv.return_value = b'{"enabled":true}\n'
                self.assertTrue(bridge.socket_request({'command': 'on'})['enabled'])
                start.assert_called_once()
                start.reset_mock()
                with patch.object(lock_install, 'digest', return_value='0' * 64):  # stale
                    client.connect.side_effect = ConnectionRefusedError()
                    with self.assertRaises(ValueError):
                        bridge.socket_request({'command': 'on'})
                start.assert_not_called()


class ClipboardTests(unittest.TestCase):
    """Text fields never read the clipboard; explicit paste reads it bounded."""

    def test_bounded_runner_stops_endless_and_silent_helpers(self):
        import time
        self.assertEqual(bridge.run_bounded(['printf', 'ok'], 100, 3), (0, b'ok'))
        with self.assertRaises(ValueError):
            bridge.run_bounded(['yes'], 64 * 1024, 5)                 # streaming owner
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            bridge.run_bounded(['sleep', '30'], 1024, 1)             # owner that never answers
        self.assertLess(time.monotonic() - start, 4)

    def test_every_pip_install_goes_through_the_hash_locked_installer(self):
        import re
        root = Path(setup.__file__).resolve().parent
        for path in [root / 'setup_backend.py', *sorted((root / 'reader').glob('*.py'))]:
            if path.name.startswith('test_') or path.name == 'lock_install.py':
                continue
            self.assertNotRegex(path.read_text(), r"'pip'", path.name)
        import lock_install
        self.assertEqual(lock_install.PIP, ('--disable-pip-version-check', '--require-hashes', '--only-binary=:all:', '--no-deps'))

    def test_lock_install_marks_only_after_a_verified_install(self):
        import lock_install
        with tempfile.TemporaryDirectory() as folder:
            prefix = Path(folder)
            calls = []
            lock_install.install('py', prefix, 'japanese', calls.append)
            # The build tools come first; every call is hash-checked and replaces what was there.
            self.assertEqual([c[-1].rsplit('/', 1)[-1] for c in calls], ['lock-build.txt', 'lock-japanese.txt'])
            for call in calls:
                self.assertIn('--require-hashes', call); self.assertIn('--force-reinstall', call); self.assertIn('--no-deps', call)
            self.assertIn('--no-build-isolation', calls[1])
            self.assertTrue(lock_install.verified(prefix, 'japanese') and lock_install.verified(prefix, 'build'))
            # A failed install leaves no marker; a stale marker (older lock) does not count.
            def fail(argv):
                raise RuntimeError('pip failed')
            with self.assertRaises(RuntimeError):
                lock_install.install('py', prefix, 'nllb', fail)
            self.assertFalse(lock_install.verified(prefix, 'nllb'))
            lock_install.marker(prefix, 'base').write_text('0' * 64 + '\n')
            self.assertFalse(lock_install.verified(prefix, 'base'))

    def test_helper_scope_is_stopped_when_streaming_fails(self):
        import sys
        with patch.object(setup, 'report', side_effect=OSError('disk full')), \
             patch.object(setup, 'scope_gone', wraps=setup.scope_gone) as gone:
            with self.assertRaises(OSError):
                setup.run([sys.executable, '-c', 'print("line", flush=True); import time; time.sleep(30)'], stream=True)
        gone.assert_called_once()
        self.assertIsNone(setup.current)
        self.assertTrue(gone.call_args.args[0].startswith('screen-narrator-setup-'))

    def test_unverified_runtime_is_rebuilt_from_the_system_python_never_upgraded(self):
        import lock_install, sys
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); prefix = base / 'venv'; backups = base / 'backups'
            (prefix / 'lib').mkdir(parents=True); (prefix / 'lib/old-unverified.py').write_text('old')
            calls = []
            def run(argv):
                calls.append(argv)
                if argv[1:3] == ['-m', 'venv']:
                    Path(argv[3], 'bin').mkdir(parents=True)
            lock_install.rebuild(prefix, 'base', run, sys.executable, backups)
            self.assertEqual(calls[0], [str(Path(sys.executable).resolve()), '-m', 'venv', str(prefix)])
            self.assertEqual(calls[1][:3], [str(prefix / 'bin/python'), '-m', 'pip'])   # the new runtime's pip
            self.assertFalse((prefix / 'lib/old-unverified.py').exists())
            self.assertEqual(list(backups.iterdir()), [])                              # old one deleted
            self.assertTrue(lock_install.verified(prefix, 'base'))
            # A failed rebuild puts the previous runtime back and leaves it unverified.
            (prefix / 'keep.txt').write_text('previous')
            lock_install.marker(prefix, 'base').unlink()
            def fail(argv):
                run(argv)
                if argv[1:3] == ['-m', 'pip']:
                    raise RuntimeError('hash mismatch')
            with self.assertRaises(RuntimeError):
                lock_install.rebuild(prefix, 'base', fail, sys.executable, backups)
            self.assertEqual((prefix / 'keep.txt').read_text(), 'previous')
            self.assertFalse(lock_install.verified(prefix, 'base'))

    def test_rebuild_refuses_an_interpreter_inside_the_runtime(self):
        import lock_install
        with tempfile.TemporaryDirectory() as folder:
            prefix = Path(folder) / 'venv'; (prefix / 'bin').mkdir(parents=True)
            fake = prefix / 'bin/python'; fake.write_text('')
            with self.assertRaises(RuntimeError):
                lock_install.rebuild(prefix, 'base', lambda argv: None, fake, Path(folder) / 'backups')
            self.assertTrue(fake.exists())

    def test_service_drop_in_lets_installer_supervisors_finish(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); data = base / 'data'; source = base / 'source'
            (source / 'reader').mkdir(parents=True); (source / 'reader/reader.py').write_text('x')
            unit = base / 'ocrvox.service'
            with patch.object(setup, 'DATA', data), patch.object(setup, 'UNIT', unit), patch.object(setup, 'ROOT', source), \
                 patch.object(setup, 'missing_packages', return_value=[]), patch.object(setup, 'runtime_ready', return_value=True), \
                 patch.object(setup, 'report'), patch.object(setup, 'install_launcher'), patch.object(setup, 'run'):
                setup.install('de', backend_only=True)
            drop_in = (base / 'ocrvox.service.d/read-aloud-runtime.conf').read_text()
            self.assertIn('KillMode=control-group', drop_in)
            self.assertIn('TimeoutStopSec=30', drop_in)
            self.assertIn('TimeoutStopSec=30', unit.read_text())

    def test_optional_installers_never_run_pip_in_an_unverified_runtime(self):
        import importlib, sys
        sys.path.insert(0, str(Path(setup.__file__).resolve().parent / 'reader'))
        install_nllb = importlib.import_module('install_nllb')
        import lock_install
        with tempfile.TemporaryDirectory() as folder, patch.object(install_nllb.sys, 'prefix', folder), \
             patch.object(install_nllb.subprocess, 'run') as run:
            with self.assertRaises(RuntimeError):
                install_nllb.install()
            # Also when its own marker is current but the base runtime is not.
            lock_install.complete(folder, 'nllb')
            with self.assertRaises(RuntimeError):
                install_nllb.install()
            import translator
            with patch.object(translator.sys, 'prefix', folder):
                self.assertFalse(translator.nllb_ready())
        run.assert_not_called()

    def test_existing_runtime_without_marker_is_not_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder); (data / 'venv/bin').mkdir(parents=True); (data / 'venv/bin/python').write_text('')
            with patch.object(setup, 'DATA', data), patch('setup_backend.subprocess.run') as run:
                self.assertFalse(setup.runtime_ready())
            run.assert_not_called()

    def test_reaping_and_forgetting_the_helper_happen_with_sigterm_blocked(self):
        import signal, subprocess, sys
        from proc_tree import wait_reaped
        seen = []
        process = subprocess.Popen([sys.executable, '-c', 'pass'])
        wait_reaped(process, lambda: seen.append(signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK, set())))
        self.assertEqual(seen, [True])
        self.assertNotIn(signal.SIGTERM, signal.pthread_sigmask(signal.SIG_BLOCK, set()))

    def test_cancel_cleans_up_even_when_the_status_cannot_be_written(self):
        with patch.object(setup, 'report', side_effect=OSError('disk full')), \
             patch.object(setup, 'current', ('launcher', 'screen-narrator-setup-0123456789abcdef.scope')), \
             patch.object(setup, 'scope_gone', return_value=None) as gone, \
             patch('setup_backend.os._exit', side_effect=SystemExit(130)), patch('setup_backend.signal.signal'):
            with self.assertRaises(SystemExit):
                setup.interrupted()
        gone.assert_called_once_with('screen-narrator-setup-0123456789abcdef.scope', 'launcher')

    def test_tree_wrapper_reaps_leftovers_and_relays_the_exit_code(self):
        # The wrapped helper exits at once but leaves a grandchild that left its group
        # (setsid) and ignores TERM: the wrapper must not return before it is gone.
        import subprocess, sys, textwrap
        tree = Path(setup.__file__).resolve().parent / 'reader/proc_tree.py'
        with tempfile.TemporaryDirectory() as folder:
            pid_file = Path(folder) / 'pid'
            helper = textwrap.dedent(f"""
                import subprocess, sys
                g = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],
                                     start_new_session=True)
                open({str(pid_file)!r}, 'w').write(str(g.pid))
                sys.exit(3)
            """)
            code = subprocess.run([sys.executable, str(tree), sys.executable, '-c', helper], timeout=20).returncode
            self.assertEqual(code, 3)
            self.assertFalse(Path('/proc/' + pid_file.read_text()).exists())

    def test_setup_ends_what_a_finished_helper_left_behind(self):
        # The helper exits at once; its setsid grandchild ignores TERM and keeps the
        # output pipe open. run() must return promptly with the grandchild gone.
        import subprocess, sys, textwrap, time
        with tempfile.TemporaryDirectory() as folder:
            pid_file = Path(folder) / 'pid'
            helper = textwrap.dedent(f"""
                import subprocess, sys
                g = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],
                                     start_new_session=True)
                open({str(pid_file)!r}, 'w').write(str(g.pid))
            """)
            start = time.monotonic()
            setup.run([sys.executable, '-c', helper])
            self.assertLess(time.monotonic() - start, 30)
            self.assertFalse(Path('/proc/' + pid_file.read_text()).exists())

    def test_scope_stop_kills_the_launcher_first_and_waits_for_systemd(self):
        launcher = Mock(); launcher.poll.return_value = None
        states = iter(['', 'active', 'inactive'])
        def run(argv, **kwargs):
            return type('R', (), {'stdout': next(states) if 'is-active' in argv else ''})()
        with patch('setup_backend.subprocess.run', side_effect=run), patch('setup_backend.time.sleep'), \
             patch.object(setup, 'report'):
            setup.scope_gone('screen-narrator-setup-x.scope', launcher)   # returns only on "inactive"
        launcher.kill.assert_called()
        launcher.wait.assert_called()

    def test_a_helper_flooding_its_output_does_not_keep_setup_busy(self):
        import sys, time, textwrap
        helper = textwrap.dedent("""
            import subprocess, sys
            subprocess.Popen([sys.executable, '-c', 'import sys\\nwhile True: sys.stdout.write("x" * 4096 + "\\\\n")'], start_new_session=True)
        """)
        start = time.monotonic()
        setup.run([sys.executable, '-c', helper])
        self.assertLess(time.monotonic() - start, 30)

    def test_only_the_root_package_transaction_runs_outside_a_scope(self):
        import re
        source = Path(setup.__file__).read_text()
        self.assertEqual(re.findall(r"run\(\[[^\]]*\][^)]*contained=False\)", source),
                         ["run(['pkexec', 'pacman', '-S', '--needed', '--noconfirm', *packages], contained=False)"])

    def test_tree_wrapper_refuses_to_run_without_subreaper(self):
        import proc_tree
        with patch.object(proc_tree, 'become_subreaper', return_value=False), \
             patch.object(proc_tree.subprocess, 'Popen') as popen:
            self.assertEqual(proc_tree.main(['true']), 1)
        popen.assert_not_called()

    def test_tree_wrapper_cancel_reaps_everything(self):
        import signal, subprocess, sys, textwrap, time
        tree = Path(setup.__file__).resolve().parent / 'reader/proc_tree.py'
        with tempfile.TemporaryDirectory() as folder:
            pid_file = Path(folder) / 'pids'
            helper = textwrap.dedent(f"""
                import os, signal, subprocess, sys, time
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                g = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],
                                     start_new_session=True)
                open({str(pid_file)!r}, 'w').write(f'{{os.getpid()}} {{g.pid}}')
                time.sleep(60)
            """)
            proc = subprocess.Popen([sys.executable, str(tree), sys.executable, '-c', helper])
            deadline = time.monotonic() + 10
            while not (pid_file.exists() and len(pid_file.read_text().split()) == 2) and time.monotonic() < deadline:
                time.sleep(0.05)
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=20), 130)
            for pid in pid_file.read_text().split():
                self.assertFalse(Path('/proc/' + pid).exists(), pid)

    def test_lock_files_pin_every_package_with_hashes(self):
        import re
        locks = sorted((Path(setup.__file__).resolve().parent / 'reader').glob('lock-*.txt'))
        self.assertEqual([path.name for path in locks],
                         ['lock-base.txt', 'lock-build.txt', 'lock-japanese.txt', 'lock-nllb.txt', 'lock-piper.txt'])
        for path in locks:
            entries = re.split(r'\n(?=\S)', '\n'.join(line for line in path.read_text().splitlines()
                                                      if line.strip() and not line.startswith('#')))
            self.assertTrue(entries)
            for entry in entries:
                self.assertRegex(entry, r'^[a-z0-9][a-z0-9._-]*(\[[a-z0-9,]+\])?==[0-9][^ ;]* ', (path.name, entry))
                self.assertRegex(entry, r'--hash=sha256:[0-9a-f]{64}', (path.name, entry))
                self.assertNotRegex(entry, r'(https?:|git\+|file:|-e )', (path.name, entry))

    def test_paste_reads_plain_text_only_and_cleans_it(self):
        def fake(args, limit, timeout):
            if '--list-types' in args:
                return 0, b'image/png\ntext/plain;charset=utf-8\n'
            self.assertEqual(args[-1], 'text/plain;charset=utf-8')
            self.assertLessEqual(limit, 8 * 1024)
            self.assertLessEqual(timeout, 2)
            return 0, b'sk-token\r\n\x1b[31mred'
        with patch('bridge.run_bounded', side_effect=fake):
            self.assertEqual(bridge.request({'command': 'paste'}), {'clipboard': 'sk-token[31mred'})

    def test_paste_without_text_or_too_large(self):
        with patch('bridge.run_bounded', return_value=(0, b'image/png\n')):
            self.assertEqual(bridge.read_clipboard(), {'clipboard': ''})
        with patch('bridge.run_bounded', return_value=(1, b'')):
            self.assertEqual(bridge.read_clipboard(), {'clipboard': ''})   # empty clipboard
        calls = iter([(0, b'text/plain\n')])
        def too_large(args, limit, timeout):
            if '--list-types' in args:
                return next(calls)
            raise ValueError('too large')
        with patch('bridge.run_bounded', side_effect=too_large), self.assertRaisesRegex(ValueError, '8 KiB'):
            bridge.read_clipboard()

    def test_no_qt_text_inputs_in_the_shell_ui(self):
        import re
        root = Path(__file__).resolve().parent.parent
        for qml in list(root.glob('*.qml')) + list((root / 'native').rglob('*.qml')):
            code = re.sub(r'//[^\n]*', '', qml.read_text())
            for pattern in (r'\bTextInput\s*\{', r'\bTextEdit\s*\{', r'\bTextArea\s*\{', r'QQC\.TextField', r'editable:\s*true'):
                self.assertIsNone(re.search(pattern, code), f'{qml.name}: {pattern}')


OLD_LAUNCHER = '#!/usr/bin/env bash\n# Managed by ubruckhaus.simple-reader\nexec {python} {reader} "$@"\n'   # up to 0.8.6
OLD_UNIT = """[Unit]
Description=Simple Reader OCR and speech
[Service]
Type=simple
ExecStart=%h/.local/share/kindle-reader/venv/bin/python %h/.local/share/kindle-reader/app/reader.py
Restart=on-failure
[Install]
WantedBy=graphical-session.target
"""  # 0.1 setup.sh wrote it without the marker; enabled like a pre-plugin one
OLD_OVERRIDE = """# Managed by ubruckhaus.simple-reader
[Service]
ExecStart=
ExecStart=%h/.local/share/kindle-reader/venv/bin/python %h/.local/share/kindle-reader/app/reader.py
Environment=QWEN_TTS_MODEL_DIR=/models/qwen
"""  # 0.8.6 and earlier: no condition


class MigrationTests(unittest.TestCase):
    """After a plugin update without setup, no entry point of an earlier release starts the
    runtime's Python before the receipt check (migrate(), run on plugin load and per request)."""

    def old_install(self, home):
        data, source = fake_runtime(home)
        bin_dir = home / '.local/bin'; bin_dir.mkdir(parents=True)
        launcher = bin_dir / 'simple-reader'
        launcher.write_text(OLD_LAUNCHER.format(python=data / 'venv/bin/python', reader=data / 'app/reader.py'))
        launcher.chmod(0o755)
        kokoro = bin_dir / 'kindle-kokoro-tts'
        kokoro.write_text('#!' + str(data / 'venv/bin/python') + '\n"""Kindle Reader Kokoro-82M TTS Wrapper."""\n')
        kokoro.chmod(0o755)
        unit = home / '.config/systemd/user/ocrvox.service'; unit.parent.mkdir(parents=True)
        unit.write_text(OLD_UNIT)
        return data, source, launcher, kokoro, unit

    def migrate(self, home, data, source, unit, systemctl=None):
        with patch('setup_backend.Path.home', return_value=home), patch.object(setup, 'DATA', data), \
             patch.object(setup, 'ROOT', source), patch.object(setup, 'UNIT', unit), \
             patch('setup_backend.subprocess.run', side_effect=systemctl) as run:
            return setup.migrate(), [c.args[0] for c in run.call_args_list]

    def start(self, home, launcher):
        import subprocess
        tools = home / 'tools'; tools.mkdir(exist_ok=True)
        notify = tools / 'notify-send'
        notify.write_text('#!/bin/sh\necho "$@" >> ' + str(home / 'notified.txt') + '\n'); notify.chmod(0o700)
        return subprocess.run(['/usr/bin/bash', str(launcher), 'toggle'], env={'PATH': str(tools), 'HOME': str(home)},
                              capture_output=True).returncode

    def test_old_launchers_and_service_are_put_under_the_check_without_starting_anything(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            override = unit.with_name('ocrvox.service.d') / 'read-aloud-runtime.conf'
            changed, calls = self.migrate(home, data, source, unit)
            self.assertEqual(changed, ['simple-reader', 'kindle-kokoro-tts', 'read-aloud-runtime.conf'])
            # systemd reads the new definition; the old reader (no current receipt) is stopped, never started.
            self.assertEqual(calls, [['systemctl', '--user', 'daemon-reload'], ['systemctl', '--user', 'stop', 'ocrvox.service']])
            self.assertEqual(unit.read_text(), OLD_UNIT)                    # the unit stays, the drop-in overrides it
            text = override.read_text()
            self.assertIn('ExecCondition=\nExecCondition=/usr/bin/python3 -I ' + str(source / 'reader/lock_install.py') + ' check ', text)
            self.assertIn('ExecStart=\nExecStart=/usr/bin/python3 -I -B ' + str(source / 'launcher.py') + ' --service', text)
            self.assertFalse(kokoro.exists())
            backups = list((data / 'backups').iterdir())
            self.assertEqual(len(backups), 1)
            for name in ('simple-reader', 'kindle-kokoro-tts'):
                self.assertEqual((backups[0] / name).stat().st_mode & 0o777, 0o600)    # not runnable
            # The rewritten launcher delegates directly to this plugin's launcher.py.
            self.assertIn('exec /usr/bin/python3 -I -B ' + str(source / 'launcher.py') + ' "$@"',
                          launcher.read_text())
            self.assertEqual(self.start(home, launcher), 1)
            self.assertFalse((home / 'ran.txt').exists())
            # Also verify a legacy desktop entry is migrated to invoke launcher.py directly.
            desktop = home / '.local/share/applications/simple-reader.desktop'
            desktop.parent.mkdir(parents=True, exist_ok=True)
            desktop.write_text('[Desktop Entry]\nName=Screen Narrator\nExec=simple-reader settings\nX-Read-Aloud-Managed=true\n')
            changed2, _ = self.migrate(home, data, source, unit)
            self.assertEqual(changed2, ['simple-reader.desktop'])
            self.assertIn('Exec=/usr/bin/python3 -I -B ' + str(source / 'launcher.py') + ' settings', desktop.read_text())
            # Verified receipt allows --service to start the runtime.
            complete_with(source / 'reader', data / 'venv')
            import subprocess
            self.assertEqual(subprocess.run(['/usr/bin/python3', '-I', str(source / 'launcher.py'), '--service'],
                                            env={'HOME': str(home), 'PATH': '/usr/bin'}, capture_output=True).returncode, 0)
            self.assertIn('reader.py', (home / 'ran.txt').read_text())
            # Done once: the next run changes nothing and calls nothing.
            self.assertEqual(self.migrate(home, data, source, unit), ([], []))

    def test_an_old_drop_in_is_replaced_keeping_the_qwen_folder_and_a_verified_reader_keeps_running(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            unit.write_text('# Managed by ubruckhaus.simple-reader\n[Service]\nExecStart=/old\n')
            override = unit.with_name('ocrvox.service.d') / 'read-aloud-runtime.conf'
            override.parent.mkdir(); override.write_text(OLD_OVERRIDE)
            complete_with(source / 'reader', data / 'venv')
            changed, calls = self.migrate(home, data, source, unit)
            self.assertIn('read-aloud-runtime.conf', changed)
            self.assertEqual(calls, [['systemctl', '--user', 'daemon-reload']])     # receipt current: no stop
            self.assertIn('ExecCondition=/usr/bin/python3 -I ', override.read_text())
            self.assertIn('Environment=QWEN_TTS_MODEL_DIR=/models/qwen\n', override.read_text())
            self.assertEqual(override.stat().st_mode & 0o777, 0o600)

    def test_files_without_the_marker_are_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            launcher.write_text('#!/bin/sh\nexec my-own-reader\n')
            kokoro.write_text('#!/bin/sh\necho my own tool\n')
            unit.write_text('[Service]\nExecStart=/unrelated/program\n')
            self.assertEqual(self.migrate(home, data, source, unit), ([], []))
            self.assertIn('my-own-reader', launcher.read_text())
            self.assertTrue(kokoro.exists())
            self.assertFalse(unit.with_name('ocrvox.service.d').exists())
            # A link is not rewritten through.
            target = home / 'elsewhere'; target.write_text(OLD_LAUNCHER)
            launcher.unlink(); launcher.symlink_to(target)
            self.assertEqual(self.migrate(home, data, source, unit), ([], []))
            self.assertEqual(target.read_text(), OLD_LAUNCHER)

    def test_a_failed_reload_restores_the_old_drop_in_so_the_next_run_retries(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            override = unit.with_name('ocrvox.service.d') / 'read-aloud-runtime.conf'
            override.parent.mkdir(); override.write_text(OLD_OVERRIDE)
            def fail(argv, **kwargs):
                raise subprocess.CalledProcessError(1, argv)
            with self.assertRaises(subprocess.CalledProcessError):
                self.migrate(home, data, source, unit, systemctl=fail)
            self.assertEqual(override.read_text(), OLD_OVERRIDE)
            changed, calls = self.migrate(home, data, source, unit)
            self.assertIn('read-aloud-runtime.conf', changed)
            self.assertIn(['systemctl', '--user', 'daemon-reload'], calls)

    def test_running_setup_is_left_to_write_the_files_itself(self):
        import fcntl, os
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            lock = os.open(data / 'setup.lock', os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(setup.Busy):
                    self.migrate(home, data, source, unit)
            finally:
                os.close(lock)
            self.assertIn('exec ' + str(data / 'venv/bin/python'), launcher.read_text())

    def test_bridge_fails_closed_while_the_lock_is_held_unless_setup_runs(self):
        with patch.object(bridge, 'migrate', side_effect=setup.Busy('try again in a moment')), \
             patch.object(bridge, 'socket_request') as socket_request, patch('bridge.subprocess.Popen') as popen:
            with patch.object(bridge, 'setup_state', return_value={'busy': False}):
                for command in ('on', 'toggle', 'status', 'setup'):
                    with self.assertRaisesRegex(ValueError, 'try again'):
                        bridge.request({'command': command})
            # A running setup holds it itself: status answers from the settings file, starts nothing.
            with patch.object(bridge, 'setup_state', return_value={'busy': True, 'message': 'Installing'}), \
                 patch.object(bridge, 'readiness', return_value={'backend_ready': False, 'missing_packages': []}):
                self.assertFalse(bridge.request({'command': 'status'})['enabled'])
                with self.assertRaisesRegex(ValueError, 'Wait for setup'):
                    bridge.request({'command': 'on'})
            socket_request.assert_not_called()
            popen.assert_not_called()

    def test_a_running_reader_without_a_current_receipt_is_stopped_even_when_the_drop_in_is_current(self):
        import lock_install, subprocess
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            complete_with(source / 'reader', data / 'venv')
            self.migrate(home, data, source, unit)                                  # migrated, verified
            self.assertEqual(self.migrate(home, data, source, unit), ([], []))
            stop = ['systemctl', '--user', 'stop', 'ocrvox.service']
            def fail(argv, **kwargs):
                raise subprocess.CalledProcessError(1, argv)
            with patch.object(lock_install, 'digest', return_value='0' * 64):     # later lock-only update
                with self.assertRaises(subprocess.CalledProcessError):
                    self.migrate(home, data, source, unit, systemctl=fail)
                self.assertEqual(self.migrate(home, data, source, unit), ([], [stop]))  # retried, drop-in unchanged
                self.assertEqual(self.migrate(home, data, source, unit), ([], [stop]))  # every run until setup
            # Later code-only update (same lock, changed reader.py): migrate() also stops the old reader!
            (source / 'reader/reader.py').write_text('# newer reader code\n')
            self.assertEqual(self.migrate(home, data, source, unit), ([], [stop]))

    def test_the_bridge_talks_to_a_running_reader_only_with_a_current_receipt(self):
        import lock_install
        with tempfile.TemporaryDirectory() as folder:
            data, source = fake_runtime(Path(folder))
            with patch.object(setup, 'DATA', data), patch.object(setup, 'ROOT', source), \
                 patch.object(bridge, 'DATA', data), patch.object(bridge, 'ROOT', source), \
                 patch('bridge.socket.socket') as socket, patch('bridge.subprocess.run') as start:
                client = socket.return_value.__enter__.return_value
                client.recv.return_value = b'{"enabled":true}\n'                    # a reader is listening
                with self.assertRaisesRegex(ValueError, 'Set up reader runtime'):
                    bridge.socket_request({'command': 'on'})
                client.connect.assert_not_called()
                start.assert_not_called()
                with patch.object(lock_install, 'LOCKS', source / 'reader'):
                    lock_install.complete(data / 'venv', 'base')
                    self.assertTrue(bridge.socket_request({'command': 'on'})['enabled'])
                    client.connect.assert_called_once()
                    # Stale installed app code: bridge refuses to talk to the running reader too.
                    (source / 'reader/reader.py').write_text('# changed code\n')
                    with self.assertRaisesRegex(ValueError, 'Set up reader runtime'):
                        bridge.socket_request({'command': 'on'})
                    self.assertEqual(client.connect.call_count, 1)

    def test_a_linked_or_foreign_drop_in_is_refused_and_odd_launchers_are_not_read(self):
        import os
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            elsewhere = home / 'elsewhere.d'; elsewhere.mkdir()
            unit.with_name('ocrvox.service.d').symlink_to(elsewhere)
            with self.assertRaisesRegex(RuntimeError, 'not a plain folder'):
                self.migrate(home, data, source, unit)
            self.assertEqual(list(elsewhere.iterdir()), [])
            unit.with_name('ocrvox.service.d').unlink(); unit.with_name('ocrvox.service.d').mkdir()
            target = home / 'conf'; target.write_text(OLD_OVERRIDE)
            (unit.with_name('ocrvox.service.d') / 'read-aloud-runtime.conf').symlink_to(target)
            with self.assertRaisesRegex(RuntimeError, 'not a plain file'):
                self.migrate(home, data, source, unit)
            self.assertEqual(target.read_text(), OLD_OVERRIDE)
            # A FIFO where the launcher was is neither read (no blocking) nor replaced.
            (unit.with_name('ocrvox.service.d') / 'read-aloud-runtime.conf').unlink()
            launcher.unlink(); os.mkfifo(launcher)
            changed, _ = self.migrate(home, data, source, unit)
            self.assertNotIn('simple-reader', changed)
            self.assertTrue(launcher.is_fifo())

    def test_a_plugin_path_that_needs_quoting_gets_entry_points_that_never_start(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); data, source, launcher, kokoro, unit = self.old_install(home)
            moved = home / 'my plugins'; source.rename(moved)
            self.migrate(home, data, moved, unit)
            text = (unit.with_name('ocrvox.service.d') / 'read-aloud-runtime.conf').read_text()
            self.assertIn('ExecCondition=\nExecCondition=/usr/bin/false\n', text)
            self.assertNotIn('my plugins', text)
            complete_with(moved / 'reader', data / 'venv')
            self.assertEqual(self.start(home, launcher), 1)
            self.assertFalse((home / 'ran.txt').exists())

    def test_bridge_migrates_before_it_can_start_anything(self):
        with patch.object(bridge, 'migrate', side_effect=RuntimeError('read-only')), \
             patch.object(bridge, 'socket_request') as socket_request, patch('bridge.subprocess') as subprocess:
            subprocess.SubprocessError = Exception
            for command in ('on', 'toggle', 'status', 'setup'):
                with self.assertRaisesRegex(ValueError, 'runtime check: read-only'):
                    bridge.request({'command': command})
            socket_request.assert_not_called()
            subprocess.Popen.assert_not_called()
            subprocess.run.assert_not_called()

    def test_the_migration_runs_first_from_the_plugin_service_and_gates_the_widget(self):
        root = Path(setup.__file__).resolve().parent
        manifest = json.loads((root / 'manifest.json').read_text())
        # A `service` entry point: the shell builds it as soon as the plugin is enabled, before
        # any bar widget, also when the widget is not drawn.
        self.assertEqual(manifest['entryPoints'].get('service'), 'Service.qml')
        self.assertIn('service', manifest['kinds'])
        service = (root / 'Service.qml').read_text()
        self.assertIn('Component.onCompleted: migration.start()', service)
        widget = (root / 'BarWidget.qml').read_text()
        panel = (root / 'SimpleReaderPanel.qml').read_text()
        self.assertNotIn('"--migrate"', widget)  # only Migration.qml starts it
        # No action and no reader polling before the run has ended (polling only after success).
        self.assertIn('if (!root.migrationDone) return', widget)
        self.assertIn('function open() { if (root.migrationDone) panel.open() }', widget)
        self.assertIn('running: root.migrationOk', widget)
        self.assertIn('readonly property bool migrationDone: !!hostWidget && hostWidget.migrationDone === true', panel)
        self.assertIn('if (bridge.running || !pending.length || !migrationDone) return', panel)

    def test_plugin_load_runs_the_migration_with_the_system_python(self):
        import subprocess
        root = Path(setup.__file__).resolve().parent
        self.assertIn('["/usr/bin/python3", "-I", "-B", decodeURIComponent(Qt.resolvedUrl("setup_backend.py")', (root / 'Migration.qml').read_text())
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder); launcher = home / '.local/bin/simple-reader'; launcher.parent.mkdir(parents=True)
            launcher.write_text(OLD_LAUNCHER.format(python='/x/python', reader='/x/reader.py'))
            result = subprocess.run(['/usr/bin/python3', '-I', '-B', str(root / 'setup_backend.py'), '--migrate'],
                                    env={'HOME': str(home), 'PATH': '/nonexistent'}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('launcher.py "$@"', launcher.read_text())
            self.assertFalse((home / '.local/share/kindle-reader/setup-progress.json').exists())

    def test_bar_widget_and_docs_do_not_bypass_send_disclosure_or_use_locality_wording(self):
        import re, urllib.parse
        root = Path(setup.__file__).resolve().parent
        widget = (root / 'BarWidget.qml').read_text()
        panel = (root / 'SimpleReaderPanel.qml').read_text()
        setup_src = (root / 'setup_backend.py').read_text()
        readme = (root / 'README.md').read_text()
        manual = (root / 'MANUAL.md').read_text()
        settings_ui = (root / 'reader/settings_ui.py').read_text()
        reader_src = (root / 'reader/reader.py').read_text()
        # Right-click only toggles reading once the live reader service is connected and has
        # reported send state over watch (not via panel.loaded, so an un-upgraded backend without
        # watch sends still opens the popup first).
        self.assertIn('readonly property bool canQuickToggle: root.migrationDone && service.connected && root.watched\n', widget)
        self.assertNotIn('root.watched || panel.loaded', widget)
        self.assertIn('if (root.canQuickToggle) panel.request({command: "toggle"})', widget)
        self.assertIn('else panel.open()', widget)
        # Never show empty-config "Active: Kokoro voice" before the popup has loaded.
        self.assertIn('panel.loaded ? "\\n" + panel.providerSummary', widget)
        # Send notice lines get a 400-char cap and serverAddress() is capped at 100 chars.
        self.assertIn('root.plain(line, 400)', widget)
        self.assertIn('addr.length > 100 ? addr.slice(0, 99) + "…" : addr', panel)
        # serverAddress() strips multi-@ userinfo identically to Python's netloc.rpartition('@')[2].
        regex_match = re.search(r'text\.match\(/(.+)/\)', panel)
        self.assertIsNotNone(regex_match)
        js_pattern = regex_match.group(1).replace(r'\/', '/')
        self.assertIn('(?:[^/?#]*@)?', js_pattern)
        for url in (
            'https://user@domain:p@ss@api.example.com:8443/v1',
            'https://user:pass@api.example.com/v1?x=a@b',
            'http://127.0.0.1:8080/v1?x=a@b#frag@c',
            'https://api.example.com/v1',
        ):
            expected = urllib.parse.urlsplit(url).netloc.rpartition('@')[2]
            m = re.match(js_pattern, url)
            self.assertIsNotNone(m, url)
            self.assertEqual(m.group(1), expected, url)
        # Standalone settings manual bullet matches README, MANUAL, and popup manual wording.
        self.assertIn('or right-click the bar icon once the reader service is running.', settings_ui)
        self.assertNotIn('or right-click the bar icon.', settings_ui)
        self.assertIn('once the reader service is running', readme)
        self.assertIn('once the reader service is running', manual)
        self.assertIn('Once the reader service is running, right-click the bar icon', panel)
        # Non-'nllb' translator values are treated as LLM everywhere.
        self.assertIn('translating && config.translator !== "nllb"', panel)
        self.assertIn("if self.settings.get('translator') not in ('llm', 'nllb'):", reader_src)
        # Remaining setup progress and manual wording matches the no-locality-promise rules.
        self.assertNotIn('Preparing private Python runtime', setup_src)
        self.assertNotIn('Installing offline translator', setup_src)
        self.assertIn('Preparing reader Python runtime…', setup_src)
        self.assertIn('Installing NLLB-200 translator (about 1.4 GB)…', setup_src)
        self.assertNotIn('Nothing is sent anywhere.', manual)
        self.assertIn('Screen Narrator does not send it anywhere.', manual)
