import http.server
import io
import os
import threading
import json
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import online_provider
from online_provider import endpoint_url, store_token, saved_token, synthesize, list_models, api_request, loopback_owned_by_user
from online_provider import connection_owned_by_user, loopback_addresses
from install_kokoro import ASSETS, download_asset
from reader import available_voices


class ProviderTests(unittest.TestCase):
    def test_only_https_or_loopback_is_allowed(self):
        self.assertEqual(endpoint_url('https://example.org/v1/'), 'https://example.org/v1')
        self.assertEqual(endpoint_url('http://localhost:8000'), 'http://localhost:8000')
        for value in ['http://example.org', 'https://user:secret@example.org', 'file:///tmp/a', 'https://example.org?token=secret']:
            with self.assertRaises(ValueError):
                endpoint_url(value)

    def test_token_storage_is_private_and_bound_to_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'credentials.json'
            store_token(path, 'https://provider.test', 'test-secret', True)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(saved_token(path, 'https://provider.test'), 'test-secret')
            self.assertEqual(saved_token(path, 'https://other.test'), '')
            store_token(path, 'https://provider.test', 'test-secret', False)
            self.assertFalse(path.exists())

    def test_speech_request_and_wav_validation(self):
        config = {'online_endpoint':'https://provider.test', 'online_model':'speech-model', 'online_voice':'voice-id'}
        wav = b'RIFF' + b'\x00' * 4 + b'WAVE' + b'\x00' * 32
        with tempfile.TemporaryDirectory() as folder, patch('online_provider.api_request', return_value=wav) as request:
            output=Path(folder)/'speech.wav'
            synthesize(config, 'test-token', 'Hello', output)
            payload=request.call_args.args[3]
            self.assertEqual(payload['input'], 'Hello')
            self.assertEqual(payload['response_format'], 'wav')
            self.assertEqual(payload['speed'], 1.)
            self.assertNotIn('token', payload)
            self.assertEqual(output.read_bytes(), wav)
            request.return_value=b'not audio'
            with self.assertRaises(ValueError):
                synthesize(config, 'test-token', 'Hello', output)

    def test_models_endpoint_accepts_custom_model_ids(self):
        with patch('online_provider.api_request', return_value=b'{"data":[{"id":"custom-speech"},{"id":"custom-speech"}]}'):
            self.assertEqual(list_models('https://provider.test',''), ['custom-speech'])
        many = json.dumps({'data': [{'id': f'model-{i:04d}'} for i in range(500)] + [{'id': 'x' * 300}]}).encode()
        with patch('online_provider.api_request', return_value=many):
            models = list_models('https://provider.test', '')
        self.assertEqual(len(models), 200)
        self.assertNotIn('x' * 300, models)

    def test_authentication_is_header_only_and_api_path_is_normalized(self):
        with patch('online_provider.urllib.request.build_opener') as build:
            build.return_value.open.return_value.__enter__.return_value.read.return_value=b'data'
            api_request('https://provider.test/v1','/models','test-token')
            req=build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url,'https://provider.test/v1/models')
            self.assertEqual(req.get_header('Authorization'),'Bearer test-token')
            self.assertNotIn('test-token',req.full_url)

    def write_proc(self, folder, tcp=(), tcp6=()):
        header = '  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n'
        row = '   0: {} {} {} 00000000:00000000 00:00000000 00000000 {:5d}        0 4242 1\n'
        for name, rows in (('tcp', tcp), ('tcp6', tcp6)):
            (Path(folder) / name).write_text(header + ''.join(row.format(*r) for r in rows))

    def test_loopback_listener_must_belong_to_this_user(self):
        v4_any, v6_any = '00000000:0000', '00000000000000000000000000000000:0000'
        with tempfile.TemporaryDirectory() as folder:
            self.write_proc(folder, [('0100007F:1F90', v4_any, '0A', 1000)])  # 127.0.0.1:8080
            self.assertTrue(loopback_owned_by_user('127.0.0.1', 8080, folder, uid=1000))
            self.assertTrue(loopback_owned_by_user('localhost', 8080, folder, uid=1000))
            self.assertFalse(loopback_owned_by_user('127.0.0.1', 8080, folder, uid=1001))
            self.assertFalse(loopback_owned_by_user('127.0.0.1', 8081, folder, uid=1000))
            self.assertFalse(loopback_owned_by_user('::1', 8080, folder, uid=1000))
            # Only listening sockets count; a connection on that port is not a server.
            self.write_proc(folder, [('0100007F:1F90', '0100007F:D431', '01', 1000)])
            self.assertFalse(loopback_owned_by_user('127.0.0.1', 8080, folder, uid=1000))
            # ::1 and a dual-stack wildcard in tcp6; another user's wildcard listener vetoes.
            self.write_proc(folder, tcp6=[('00000000000000000000000001000000:1F90', v6_any, '0A', 1000)])
            self.assertTrue(loopback_owned_by_user('::1', 8080, folder, uid=1000))
            self.assertTrue(loopback_owned_by_user('localhost', 8080, folder, uid=1000))
            self.write_proc(folder, [('0100007F:1F90', v4_any, '0A', 1000)],
                            [('00000000000000000000000000000000:1F90', v6_any, '0A', 0)])
            self.assertFalse(loopback_owned_by_user('127.0.0.1', 8080, folder, uid=1000))
            self.write_proc(folder, tcp6=[('0000000000000000FFFF00000100007F:1F90', v6_any, '0A', 1000)])
            self.assertTrue(loopback_owned_by_user('127.0.0.1', 8080, folder, uid=1000))
            # 0.0.0.0 takes IPv4 connections only: it neither serves nor vetoes ::1.
            self.write_proc(folder, [('00000000:1F90', v4_any, '0A', 1000)])
            self.assertTrue(loopback_owned_by_user('127.0.0.1', 8080, folder, uid=1000))
            self.assertFalse(loopback_owned_by_user('::1', 8080, folder, uid=1000))
            self.write_proc(folder, [('00000000:1F90', v4_any, '0A', 0)],
                            [('00000000000000000000000001000000:1F90', v6_any, '0A', 1000)])
            self.assertTrue(loopback_owned_by_user('::1', 8080, folder, uid=1000))
            self.assertFalse(loopback_owned_by_user('localhost', 8080, folder, uid=1000))
        self.assertFalse(loopback_owned_by_user('127.0.0.1', 8080, '/nonexistent', uid=1000))

    def test_loopback_requests_skip_proxies_and_unverified_servers(self):
        with patch('online_provider.urllib.request.build_opener') as build, \
             patch('online_provider.loopback_owned_by_user', return_value=False) as owned:
            with self.assertRaisesRegex(ValueError, 'Nothing sent'):
                api_request('http://localhost:8080', '/chat/completions', 'test-token', {'messages': []})
            owned.assert_called_once_with('localhost', 8080)
            build.return_value.open.assert_not_called()
            owned.return_value = True
            build.return_value.open.return_value.__enter__.return_value.read.return_value = b'data'
            self.assertEqual(api_request('http://[::1]:8000/v1', '/models', 'test-token'), b'data')
            proxies = [h for h in build.call_args.args if isinstance(h, urllib.request.ProxyHandler)]
            self.assertEqual([h.proxies for h in proxies], [{}])
            owned.reset_mock()
            api_request('https://provider.test', '/models', '')
            owned.assert_not_called()
            self.assertFalse(any(isinstance(h, urllib.request.ProxyHandler) for h in build.call_args.args))

    def test_loopback_hosts_and_ports(self):
        self.assertEqual([str(a) for a in loopback_addresses('localhost.')], ['127.0.0.1', '::1'])
        for host in ['127.0.0.2', '::ffff:127.0.0.1', '0:0:0:0:0:0:0:1', 'LOCALHOST']:
            self.assertTrue(loopback_addresses(host), host)
        for host in ['example.org', '10.0.0.1', '', None, 'localhost.example.org']:
            self.assertEqual(loopback_addresses(host), [], host)
        self.assertEqual(endpoint_url('http://[::ffff:127.0.0.1]:8080'), 'http://[::ffff:127.0.0.1]:8080')
        for value in ['http://127.0.0.1:abc', 'http://127.0.0.1:99999', 'http://127.0.0.1:0', 'https://example.org:0']:
            with self.assertRaises(ValueError):
                endpoint_url(value)

    def test_connected_socket_needs_this_users_server_end(self):
        ours, server = ('127.0.0.1', 50000), ('127.0.0.1', 8080)  # 0xC350, 0x1F90
        with tempfile.TemporaryDirectory() as folder:
            self.write_proc(folder, [('0100007F:1F90', '0100007F:C350', '01', 1000),   # server end
                                     ('0100007F:C350', '0100007F:1F90', '01', 1001)])  # our end
            self.assertTrue(connection_owned_by_user(ours, server, folder, uid=1000))
            self.assertFalse(connection_owned_by_user(ours, server, folder, uid=1001))  # own row is not the server
            self.assertFalse(connection_owned_by_user(('127.0.0.1', 50001), server, folder, uid=1000))
            self.assertFalse(connection_owned_by_user(('10.0.0.2', 50000), ('10.0.0.1', 8080), folder, uid=1000))
            self.write_proc(folder, [('0100007F:1F90', '0100007F:C350', '0A', 1000)])
            self.assertFalse(connection_owned_by_user(ours, server, folder, uid=1000))
            # A dual-stack server lists an IPv4 client as IPv4-mapped in tcp6.
            self.write_proc(folder, tcp6=[('0000000000000000FFFF00000100007F:1F90',
                                           '0000000000000000FFFF00000100007F:C350', '01', 1000)])
            self.assertTrue(connection_owned_by_user(ours, server, folder, uid=1000))

    def test_local_server_gets_request_without_proxy_only_when_owned(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get('Authorization'))
                body = b'{"data":[{"id":"local-model"}]}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint = f'http://localhost:{server.server_port}'
        proxy = {'http_proxy': 'http://127.0.0.1:9', 'HTTP_PROXY': 'http://127.0.0.1:9', 'no_proxy': '', 'NO_PROXY': ''}
        with patch.dict(os.environ, proxy):
            self.assertEqual(list_models(endpoint, 'test-token'), ['local-model'])
            self.assertEqual(seen, ['Bearer test-token'])
            # The pre-check passes, but the connected socket's server end is not ours: nothing sent.
            with patch('online_provider.connection_owned_by_user', return_value=False):
                with self.assertRaisesRegex(ValueError, 'Nothing sent'):
                    list_models(endpoint, 'test-token')
            self.assertEqual(seen, ['Bearer test-token'])
        with patch('online_provider.api_request', return_value=b'[]'):
            with self.assertRaises(ValueError):
                list_models(endpoint, '')

    def test_language_model_selection_uses_distinct_assets(self):
        self.assertEqual([a[0] for a in ASSETS['de']], ['kokoro-martin.onnx','voices-martin.npz'])
        self.assertEqual([a[0] for a in ASSETS['en']], ['kokoro-v1.0.onnx','voices-v1.0.bin'])

    def test_download_failure_preserves_existing_model(self):
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'model.onnx';target.write_bytes(b'old model')
            with patch('install_kokoro.urllib.request.urlopen',side_effect=OSError('offline')):
                with self.assertRaises(OSError):
                    download_asset('model.onnx','https://example.org/','missing-digest',Path(folder),lambda _:None)
            self.assertEqual(target.read_bytes(),b'old model')
            self.assertEqual(list(Path(folder).iterdir()),[target])

    def test_unavailable_optional_engines_are_not_advertised(self):
        with patch('reader.voice_is_available',side_effect=lambda key:key.startswith('kokoro-')):
            self.assertEqual(set(available_voices('de')),{'kokoro-martin'})
            self.assertEqual(set(available_voices('en')),{'kokoro-heart','kokoro-nicole','kokoro-adam','kokoro-bf_emma','kokoro-bm_george'})
            self.assertEqual(set(available_voices('es')),{'kokoro-ef_dora','kokoro-em_alex'})
            self.assertEqual(set(available_voices('nl')),set())

    def test_qwen_and_custom_piper_only_for_their_languages(self):
        with patch('reader.voice_is_available', return_value=True):
            dutch = set(available_voices('nl', {'piper_model': '/v/de_DE-thorsten-high.onnx'}))
            german = set(available_voices('de', {'piper_model': '/v/de_DE-thorsten-high.onnx'}))
        self.assertFalse({'qwen-kerstin', 'qwen-custom', 'piper-custom'} & dutch)
        self.assertTrue({'qwen-kerstin', 'piper-custom'} <= german)


if __name__ == '__main__':
    unittest.main()
