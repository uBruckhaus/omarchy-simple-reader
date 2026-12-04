import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import translator
from reader import DEFAULTS, Reader, speech_language

LLM = dict(language='de', translate_to='ja', translator='llm',
           translator_endpoint='http://127.0.0.1:8080/v1', translator_model='local-model')


def reply(content):
    return json.dumps({'choices': [{'message': {'content': content}}]}).encode()


class TranslatorTests(unittest.TestCase):
    def test_llm_request_is_plain_chat_without_extra_text(self):
        with patch('translator.api_request', return_value=reply('ベルリン行きの電車です。')) as api:
            text = translator.translate({'text': 'Der Zug nach Berlin.', 'settings': LLM, 'token': ''})
        self.assertEqual(text, 'ベルリン行きの電車です。')
        endpoint, path, token, payload = api.call_args.args
        self.assertEqual((endpoint, path, token), ('http://127.0.0.1:8080/v1', '/chat/completions', ''))
        self.assertEqual(payload['model'], 'local-model')
        self.assertEqual(payload['temperature'], 0)
        self.assertIn('German', payload['messages'][0]['content'])
        self.assertIn('Japanese', payload['messages'][0]['content'])
        self.assertEqual(payload['messages'][1]['content'], 'Der Zug nach Berlin.')

    def test_reasoning_block_is_removed(self):
        with patch('translator.api_request', return_value=reply('<think>\nplan\n</think>\nHello.')):
            self.assertEqual(translator.translate({'text': 'Hallo.', 'settings': dict(LLM, translate_to='en')}), 'Hello.')

    def test_bad_replies_and_inputs_are_errors(self):
        for raw in (b'{}', json.dumps({'choices': [{'message': {'content': '  '}}]}).encode(),
                    json.dumps({'choices': [{'message': {'content': None}}]}).encode()):
            with patch('translator.api_request', return_value=raw), self.assertRaises(ValueError):
                translator.translate({'text': 'Hallo.', 'settings': LLM})
        for text in ('', '   ', 'x' * 4001, None, 7):
            with self.assertRaises(ValueError):
                translator.translate({'text': text, 'settings': LLM})
        for settings in (dict(LLM, translate_to='de'), dict(LLM, translate_to='xx'), dict(LLM, language=None),
                         dict(LLM, translator_model=''), dict(LLM, translator_model='m' * 300)):
            with patch('translator.api_request', return_value=reply('ok')), self.assertRaises(ValueError):
                translator.translate({'text': 'Hallo.', 'settings': settings})

    def test_remote_http_and_credentials_in_url_are_refused(self):
        for endpoint in ('http://example.org/v1', 'https://user:pw@example.org/v1', 'file:///etc/passwd', 'https://example.org/v1?x=1'):
            with self.assertRaises(ValueError):
                translator.translate({'text': 'Hallo.', 'settings': dict(LLM, translator_endpoint=endpoint)})

    def test_offline_translator_requires_installed_model(self):
        with patch('translator.MODEL_DIR', Path('/nonexistent-screen-narrator-nllb')):
            with self.assertRaisesRegex(ValueError, 'Install'):
                translator.translate_nllb('de', 'ja', 'Hallo.', folder=Path('/nonexistent-screen-narrator-nllb'))


class ReaderTranslationTests(unittest.TestCase):
    def test_speech_language_follows_translation_target(self):
        self.assertEqual(speech_language(dict(language='de', translate_to='')), 'de')
        self.assertEqual(speech_language(dict(language='de', translate_to='ja')), 'ja')

    def test_translation_is_off_by_default(self):
        self.assertEqual(DEFAULTS['translate_to'], '')

    def subject(self, **settings):
        values = DEFAULTS.copy()
        values.update(language='de', **settings)
        return SimpleNamespace(settings=values)

    def test_settings_validation(self):
        subject = self.subject()
        with patch('reader.available_voices', return_value={}), patch('reader.voice_is_available', return_value=True):
            accepted = Reader.validated_settings(subject, dict(translate_to='ja', translator='nllb'))
            self.assertEqual((accepted['translate_to'], accepted['translator']), ('ja', 'nllb'))
            # Translating into the text language means no translation.
            self.assertEqual(Reader.validated_settings(subject, dict(translate_to='de'))['translate_to'], '')
            for bad in (dict(translate_to='xx'), dict(translator='shell'), dict(translator_endpoint='http://example.org/v1'),
                        dict(translator_model='a\nb'), dict(translator_model=5)):
                with self.assertRaises(ValueError):
                    Reader.validated_settings(subject, bad)

    def test_chunks_are_translated_before_speech_but_not_voice_tests(self):
        subject = SimpleNamespace(queue=['Hallo Welt.'], enabled=True, paused=False, playing_file=None,
                                  highlight_queue=[[]], audio_highlights={}, testing_voice=False,
                                  settings=dict(DEFAULTS, language='de', translate_to='en'),
                                  translate_chunk=Mock(), synthesize_chunk=Mock())
        Reader.start_tts(subject)
        subject.translate_chunk.assert_called_once()
        subject.synthesize_chunk.assert_not_called()
        subject.queue, subject.testing_voice = ['Hello! This voice will read your text aloud.'], True
        Reader.start_tts(subject)
        subject.synthesize_chunk.assert_called_once()


class TranslationReadinessTests(unittest.TestCase):
    def checks(self, **settings):
        values = dict(DEFAULTS, language='de', translate_to='en', translator='llm',
                      translator_endpoint='http://127.0.0.1:8080/v1', translator_model='m')
        values.update(settings)
        return Reader.extra_checks(SimpleNamespace(settings=values))

    def test_off_means_no_check(self):
        self.assertEqual(self.checks(translate_to=''), [])

    def test_missing_model_and_stopped_server_are_reported(self):
        with patch('reader.nllb_ready', return_value=True):
            check = self.checks(translator_model='')[0]
        self.assertIn('no translator is set up', check['problem'])
        self.assertEqual([f['label'] for f in check['fixes']], ['Use the NLLB-200 translator', 'Turn translation off', 'Use a translation server instead…'])
        with patch('reader.nllb_ready', return_value=False):
            first = self.checks(translator_model='')[0]['fixes'][0]
        self.assertEqual(first['command'], 'install-translator')
        with patch('reader.translator_reachable', return_value=False):
            self.assertIn('not running', self.checks()[0]['problem'])
        with patch('reader.translator_reachable', return_value=True):
            self.assertTrue(self.checks()[0]['ok'])

    def test_offline_translator_must_be_installed(self):
        with patch('reader.nllb_ready', return_value=False):
            self.assertIn('not installed', self.checks(translator='nllb')[0]['problem'])

    def test_offline_translator_is_chosen_automatically(self):
        subject = SimpleNamespace(settings=dict(DEFAULTS, language='de', translate_to='en', translator='llm', translator_model='', provider='Online'),
                                  save=Mock(), translator_models_loading=False, refresh_translator_models=Mock())
        with patch('reader.nllb_ready', return_value=True):
            Reader.auto_configure(subject)
        self.assertEqual(subject.settings['translator'], 'nllb')
        subject.save.assert_called()

    def test_probe_only_local_servers(self):
        import reader
        self.assertTrue(reader.translator_reachable('https://api.example.org/v1'))
        reader._REACHABLE.clear()
        self.assertFalse(reader.translator_reachable('http://127.0.0.1:9/v1'))
        self.assertFalse(reader.translator_reachable('http://127.0.0.1:abc/v1'))
        self.assertFalse(reader.translator_reachable('http://127.0.0.1:99999/v1'))
        # A listener of another user is neither contacted nor reported ready.
        reader._REACHABLE.clear()
        with patch('reader.loopback_owned_by_user', return_value=False) as owned, \
             patch('socket.create_connection') as connect:
            self.assertFalse(reader.translator_reachable('http://localhost:8080/v1'))
        owned.assert_called_once_with('localhost', 8080)
        connect.assert_not_called()
        reader._REACHABLE.clear()
        with patch('reader.loopback_owned_by_user', return_value=True):
            self.assertTrue(reader.translator_reachable('http://localhost:8080/v1'))
        reader._REACHABLE.clear()
        # Hand-edited settings: no crash and nothing reported ready.
        for value in [None, 42, '', 'not a url', 'http://example.org/v1']:
            self.assertFalse(reader.translator_reachable(value), value)

    def test_translation_server_models_only_on_click_whatever_the_address(self):
        # No server is contacted because its address is a loopback one: model lists only on a click.
        subject = SimpleNamespace(settings=dict(DEFAULTS, language='de', translate_to='en', translator='llm', translator_model='',
                                                translator_endpoint='https://api.example.org/v1', provider='Online'),
                                  save=Mock(), translator_models_loading=False, refresh_translator_models=Mock())
        with patch('reader.nllb_ready', return_value=False), patch('reader.translator_reachable', return_value=True):
            for endpoint in ('https://api.example.org/v1', 'http://127.0.0.1:8080/v1', 'http://localhost:11434/v1'):
                subject.settings['translator_endpoint'] = endpoint
                Reader.auto_configure(subject)
            subject.refresh_translator_models.assert_not_called()

    def test_send_notice_names_each_server_with_its_address_and_the_forwarding_warning(self):
        import reader
        self.assertEqual(reader.send_notice(dict(DEFAULTS, provider='Local', translate_to='')), '')
        self.assertEqual(reader.send_notice(dict(DEFAULTS, provider='Local', translate_to='en', translator='nllb')), '')
        llama = reader.send_notice(dict(DEFAULTS, provider='Local', translate_to='en', translator='llm',
                                        translator_endpoint='http://127.0.0.1:8080/v1'))
        self.assertEqual(llama, 'For translation the recognized text goes to llama-server at 127.0.0.1:8080. llama-server may '
                                'pass the text on to other services (for example a cloud model); Screen Narrator cannot check this.')
        both = reader.send_notice(dict(DEFAULTS, provider='Online', online_endpoint='https://user@speech.example.org/v1',
                                       translate_to='en', translator='llm', translator_endpoint='http://localhost:9999/v1')).split('\n')
        self.assertEqual(len(both), 2)
        self.assertTrue(both[0].startswith('The text being read goes to the speech server at speech.example.org. That server may pass'))
        self.assertTrue(both[1].startswith('For translation the recognized text goes to the translation server at localhost:9999. '
                                           'The translation server may pass the text on'))
        for line in both + [llama]:
            self.assertIn('Screen Narrator cannot check this.', line)
            for promise in (r'\blocal\b', 'offline', 'this computer', 'stays', 'private'):
                self.assertNotRegex(line.lower(), promise)

    def test_send_notice_handles_corrupted_translator_and_caps_long_addresses(self):
        import reader
        # Any value other than 'nllb' routes to translate_llm() in translator.py and must still warn.
        for bad in ('', None, 'invalid', 42):
            notice = reader.send_notice(dict(DEFAULTS, provider='Local', translate_to='en', translator=bad,
                                             translator_endpoint='http://127.0.0.1:8080/v1'))
            self.assertIn('llama-server at 127.0.0.1:8080', notice)
            self.assertIn('Screen Narrator cannot check this.', notice)
        # Missing translator key also warns.
        missing = dict(DEFAULTS, provider='Local', translate_to='en', translator_endpoint='http://127.0.0.1:8080/v1')
        missing.pop('translator', None)
        self.assertIn('Screen Narrator cannot check this.', reader.send_notice(missing))
        # A very long hostname is capped so the trailing forwarding warning is never truncated.
        long_host = 'a' * 180 + '.example.org:8443'
        addr = reader.server_address('https://' + long_host + '/v1')
        self.assertLessEqual(len(addr), 100)
        self.assertTrue(addr.endswith('…'))
        long_notice = reader.send_notice(dict(DEFAULTS, provider='Online', online_endpoint='https://' + long_host + '/v1',
                                              translate_to='en', translator='llm',
                                              translator_endpoint='https://' + long_host + '/v1'))
        for line in long_notice.split('\n'):
            self.assertLessEqual(len(line), 300)
            self.assertTrue(line.endswith('Screen Narrator cannot check this.'), line)


if __name__ == '__main__':
    unittest.main()
