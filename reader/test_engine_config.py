import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from engine_config import normalize_path, engine_ready
from reader import Reader, DEFAULTS, voice_is_available


class EngineTests(unittest.TestCase):
    def test_paths_are_files_not_shell_expressions(self):
        self.assertEqual(normalize_path('~/voice model.onnx'), str(Path.home() / 'voice model.onnx'))
        self.assertEqual(normalize_path('/tmp/$(touch nope).onnx'), '/tmp/$(touch nope).onnx')
        for value in ('relative/path', '/tmp/x\ncommand', '\x00', 42):
            with self.assertRaises(ValueError):
                normalize_path(value)

    def test_optional_voice_requires_executable_and_all_files(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            paths = [base / name for name in ('piper', 'model.onnx', 'model.json')]
            for path in paths:
                path.write_text('file')
            settings = dict(zip(('piper_runner', 'piper_model', 'piper_config'), map(str, paths)))
            self.assertFalse(engine_ready(settings, 'piper'))
            paths[0].chmod(0o700)
            self.assertTrue(voice_is_available('piper-custom', settings))
            paths[2].unlink()
            self.assertFalse(voice_is_available('piper-custom', settings))

    def test_piper_from_the_data_folder_needs_its_runtime_receipt(self):
        import lock_install, reader
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder); runtime = data / 'piper-runtime'; (runtime / 'bin').mkdir(parents=True)
            runner = runtime / 'bin/piper'
            code = next(key for key, value in reader.VOICES.items() if value[2].startswith('managed:'))
            custom = dict(piper_runner=str(runner), piper_model='/m.onnx', piper_config='/m.onnx.json')
            with patch.object(reader, 'DATA', data), patch('reader.engine_ready', return_value=True):
                self.assertFalse(voice_is_available(code, {}))                       # managed, missing
                self.assertFalse(voice_is_available('piper-custom', custom))         # same runtime as custom Piper
                lock_install.complete(runtime, 'piper')
                self.assertTrue(voice_is_available(code, {}))                        # valid
                self.assertTrue(voice_is_available('piper-custom', custom))
                with patch.object(lock_install, 'digest', return_value='0' * 64):
                    self.assertFalse(voice_is_available(code, {}))                   # stale
                    self.assertFalse(voice_is_available('piper-custom', custom))
                    # A chunk is not handed to an unverified Piper runtime either, custom or managed.
                    for voice, settings in ((code, {}), ('piper-custom', custom)):
                        subject = SimpleNamespace(settings=dict(DEFAULTS, voice=voice, **settings), queue=['next'],
                                                  fail=Mock(), speech_task=Mock())
                        Reader.synthesize_chunk(subject, 'text', data / 'a.wav', data / 'a.txt')
                        subject.fail.assert_called_once()
                        self.assertIn('Set up reader runtime', subject.fail.call_args.args[0])
                        subject.speech_task.assert_not_called()
                        self.assertEqual(subject.queue, [])
                # Links and .. are resolved; other folders in the data folder (backups) never run.
                (data / 'app').mkdir(); (data / 'backups/old/bin').mkdir(parents=True)
                (data / 'link').symlink_to(runtime / 'bin')
                with patch.object(lock_install, 'digest', return_value='0' * 64):
                    self.assertFalse(reader.piper_runner_allowed(data / 'app/../piper-runtime/bin/piper'))
                    self.assertFalse(reader.piper_runner_allowed(data / 'link/piper'))
                self.assertTrue(reader.piper_runner_allowed(data / 'app/../piper-runtime/bin/piper'))
                self.assertFalse(reader.piper_runner_allowed(data / 'backups/old/bin/piper'))
                self.assertTrue(reader.piper_runner_allowed('/usr/bin/piper'))      # your own Piper elsewhere
                # A symlink inside the data folder pointing outside it never bypasses the receipt check.
                with tempfile.TemporaryDirectory() as outside:
                    ext = Path(outside) / 'piper'
                    ext.write_text('#!/bin/sh\n')
                    (runtime / 'bin/piper').symlink_to(ext)
                    self.assertFalse(reader.piper_runner_allowed(runner))
                    self.assertFalse(voice_is_available(code, {}))
                    self.assertFalse(voice_is_available('piper-custom', custom))
                    subject = SimpleNamespace(settings=dict(DEFAULTS, voice='piper-custom', **custom), queue=['next'],
                                              fail=Mock(), speech_task=Mock())
                    Reader.synthesize_chunk(subject, 'text', data / 'a.wav', data / 'a.txt')
                    subject.fail.assert_called_once()
                    subject.speech_task.assert_not_called()
                    (runtime / 'bin/piper').unlink()
                    # Symlinked piper-runtime folder pointing outside DATA is also refused.
                    ext_rt = Path(outside) / 'ext-rt'
                    (ext_rt / 'bin').mkdir(parents=True)
                    (ext_rt / 'bin/piper').write_text('#!/bin/sh\n')
                    import shutil
                    shutil.rmtree(runtime)
                    runtime.symlink_to(ext_rt)
                    self.assertFalse(reader.piper_runner_allowed(runner))
                    self.assertFalse(voice_is_available(code, {}))
                    self.assertFalse(voice_is_available('piper-custom', custom))

    def test_japanese_voice_needs_its_dictionary_receipt(self):
        import lock_install, reader, kokoro_compat
        code = next(key for key, value in reader.VOICES.items()
                    if value[1] == 'kokoro' and reader.kokoro_voice_language(value[2]) == 'ja')
        with patch('reader.importlib.util.find_spec', return_value=object()), patch('reader.model_paths', return_value=[]):
            with patch.object(lock_install, 'verified', return_value=False):
                self.assertFalse(voice_is_available(code))
                kokoro_compat._JAPANESE.clear()
                with self.assertRaisesRegex(RuntimeError, 'Japanese dictionary needs repair'):
                    kokoro_compat.japanese_phonemes('日本')
            with patch.object(lock_install, 'verified', return_value=True):
                self.assertTrue(voice_is_available(code))

    def test_voice_preview_does_not_scan_or_turn_page(self):
        subject = SimpleNamespace(enabled=False, settings=DEFAULTS.copy(), stop_speech=Mock(), pump_pipeline=Mock())
        with patch('reader.voice_is_available', return_value=True):
            Reader.test_voice(subject)
        self.assertTrue(subject.testing_voice)
        self.assertEqual(len(subject.queue), 1)
        subject.pump_pipeline.assert_called_once()
        subject.set_enabled = Mock(); subject.update = Mock()
        subject.do_page_turn = Mock()
        Reader.on_page_finished(subject)
        subject.set_enabled.assert_called_once_with(False)
        subject.do_page_turn.assert_not_called()

    def test_failed_optional_config_does_not_replace_active_settings(self):
        subject = SimpleNamespace(settings=DEFAULTS.copy())
        with self.assertRaises(ValueError):
            Reader.configure_settings(subject, {'voice': 'piper-custom', 'piper_runner': '/missing'})
        self.assertEqual(subject.settings['voice'], 'kokoro-martin')
