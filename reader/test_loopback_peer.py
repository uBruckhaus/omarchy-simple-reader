"""Loopback speech/translation servers: the owner check is bound to the connected socket.

Real loopback listeners where possible. Another account's listener is simulated by letting this
process believe it runs under another uid (online_provider.os.getuid), so the real server socket
of this test counts as someone else's."""
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import online_provider
import translator
from online_provider import api_request, connect_owned, list_models, peer_owners, require_own_peer, synthesize

OTHER_UID = os.getuid() + 1


class Listener:
    """A real loopback TCP listener; records whether a connection was accepted and every byte it
    received. With a reply, it answers one HTTP request with it."""

    def __init__(self, testcase, host='127.0.0.1', reply=None):
        family = socket.AF_INET6 if ':' in host else socket.AF_INET
        self.server = socket.socket(family)
        self.server.bind((host, 0))
        self.server.listen()
        self.server.settimeout(5)
        self.port = self.server.getsockname()[1]
        self.reply, self.received, self.accepted = reply, bytearray(), threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        testcase.addCleanup(self.server.close)

    def run(self):
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        self.accepted.set()
        with conn:
            conn.settimeout(3)
            try:
                while chunk := conn.recv(65536):
                    self.received += chunk
                    head, sep, body = bytes(self.received).partition(b'\r\n\r\n')
                    if self.reply is not None and sep:
                        length = next((int(line.split(b':', 1)[1]) for line in head.split(b'\r\n')
                                       if line.lower().startswith(b'content-length:')), 0)
                        if len(body) >= length:
                            conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n'
                                         % len(self.reply) + self.reply)
                            return
            except OSError:
                pass

    def finish(self):
        self.thread.join(5)
        return bytes(self.received)


def fake_socket(ours, theirs):
    return SimpleNamespace(getsockname=lambda: ours, getpeername=lambda: theirs)


class ConnectedSocketOwnerTests(unittest.TestCase):
    def write_proc(self, folder, tcp=(), tcp6=()):
        header = '  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n'
        row = '   0: {} {} {} 00000000:00000000 00:00000000 00000000 {:5d}        0 4242 1\n'
        for name, rows in (('tcp', tcp), ('tcp6', tcp6)):
            (Path(folder) / name).write_text(header + ''.join(row.format(*r) for r in rows))

    def test_exact_address_pair_of_the_server_end(self):
        sock = fake_socket(('127.0.0.1', 50000), ('127.0.0.1', 8080))   # 0xC350, 0x1F90
        with tempfile.TemporaryDirectory() as folder:
            self.write_proc(folder, [('0100007F:1F90', '0100007F:C350', '01', 1000),    # server end
                                     ('0100007F:C350', '0100007F:1F90', '01', 1001),    # our end
                                     ('0100007F:1F90', '0100007F:C351', '01', 1002),    # another client
                                     ('0100007F:1F90', '00000000:0000', '0A', 1003)])   # the listener
            self.assertEqual(peer_owners(sock, folder), [1000])
            require_own_peer(sock, 'here', folder, uid=1000)
            with self.assertRaisesRegex(ValueError, 'Nothing sent'):
                require_own_peer(sock, 'here', folder, uid=1001)   # our own row is not the server end
            # A pending connection (SYN_RECV, not accepted yet) shows its listener's owner too.
            self.write_proc(folder, [('0100007F:1F90', '0100007F:C350', '03', 1000)])
            self.assertEqual(peer_owners(sock, folder), [1000])
            # A dual-stack server lists an IPv4 client as IPv4-mapped in tcp6.
            self.write_proc(folder, tcp6=[('0000000000000000FFFF00000100007F:1F90',
                                           '0000000000000000FFFF00000100007F:C350', '01', 1000)])
            self.assertEqual(peer_owners(sock, folder), [1000])

    def test_listen_and_time_wait_rows_never_count_and_every_owner_must_be_ours(self):
        sock = fake_socket(('127.0.0.1', 50000), ('127.0.0.1', 8080))
        with tempfile.TemporaryDirectory() as folder:
            self.write_proc(folder, [('0100007F:1F90', '0100007F:C350', '0A', 1000),
                                     ('0100007F:1F90', '0100007F:C350', '06', 0)])
            self.assertEqual(peer_owners(sock, folder), [])
            with patch('online_provider.time.sleep'), self.assertRaisesRegex(ValueError, 'Nothing sent'):
                require_own_peer(sock, 'here', folder, uid=1000)   # fails closed when nobody is found
            self.write_proc(folder, [('0100007F:1F90', '0100007F:C350', '01', 1000),
                                     ('0100007F:1F90', '0100007F:C350', '08', 1001)])
            with self.assertRaisesRegex(ValueError, 'Nothing sent'):
                require_own_peer(sock, 'here', folder, uid=1000)
        with patch('online_provider.time.sleep'), self.assertRaisesRegex(ValueError, 'Nothing sent'):
            require_own_peer(sock, 'here', '/nonexistent', uid=1000)

    def test_peer_must_be_loopback(self):
        with tempfile.TemporaryDirectory() as folder:
            self.write_proc(folder, [('0200000A:1F90', '0100000A:C350', '01', 1000)])
            self.assertEqual(peer_owners(fake_socket(('10.0.0.1', 50000), ('10.0.0.2', 8080)), folder), [])

    def test_a_self_connected_socket_is_not_a_server(self):
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        try:
            sock.connect(('127.0.0.1', port))   # TCP simultaneous open with itself
        except OSError:
            self.skipTest('self-connect not possible here')
        self.assertEqual(peer_owners(sock), [])
        with patch('online_provider.socket.create_connection', return_value=sock), \
             patch('online_provider.time.sleep'), self.assertRaisesRegex(ValueError, 'Nothing sent'):
            connect_owned(('127.0.0.1', port), 1)


class NothingWrittenBeforeTheCheckTests(unittest.TestCase):
    """Every sender (speech, model list, translation) goes through api_request → connect_owned:
    connect first, check that connected socket, only then write."""

    def refused(self, call, host='127.0.0.1', scheme='http'):
        listener = Listener(self, host)
        endpoint = f'{scheme}://{"[%s]" % host if ":" in host else host}:{listener.port}/v1'
        with patch('online_provider.os.getuid', return_value=OTHER_UID), \
             patch('online_provider.time.sleep'), self.assertRaisesRegex(ValueError, 'Nothing sent'):
            call(endpoint)
        received = listener.finish()
        self.assertTrue(listener.accepted.is_set(), 'the check runs on the connected socket')
        self.assertEqual(received, b'', 'not a byte before the check')

    def test_another_accounts_server_gets_no_byte_of_a_translation(self):
        self.refused(lambda endpoint: translator.translate_llm(endpoint, 'm', 'secret-token', 'de', 'en', 'page text'))

    def test_another_accounts_server_gets_no_byte_of_speech_or_a_model_request(self):
        config = {'online_model': 'm', 'online_voice': 'v'}
        with tempfile.TemporaryDirectory() as folder:
            self.refused(lambda endpoint: synthesize(dict(config, online_endpoint=endpoint), 'secret-token',
                                                     'page text', Path(folder) / 'out.wav'))
        self.refused(lambda endpoint: list_models(endpoint, 'secret-token'))

    def test_https_to_loopback_sends_no_tls_hello_before_the_check(self):
        self.refused(lambda endpoint: list_models(endpoint, 'secret-token'), scheme='https')

    def test_ipv6_loopback(self):
        if not socket.has_ipv6:
            self.skipTest('no IPv6')
        try:
            Listener(self, '::1').server.close()
        except OSError:
            self.skipTest('no ::1')
        self.refused(lambda endpoint: list_models(endpoint, 'secret-token'), host='::1')

    def test_own_server_gets_the_request_whatever_an_earlier_listener_look_up_said(self):
        listener = Listener(self, reply=b'{"data":[{"id":"local-model"}]}')
        # The listener look-up is only the readiness status; a stale "not yours" from it does not
        # decide, the connected socket does.
        with patch('online_provider.loopback_owned_by_user', return_value=False):
            self.assertEqual(list_models(f'http://localhost:{listener.port}', 'secret-token'), ['local-model'])
        received = listener.finish()
        self.assertTrue(received.startswith(b'GET /v1/models HTTP/1.1\r\n'))
        self.assertIn(b'Authorization: Bearer secret-token', received)

    def test_no_environment_proxy_for_loopback(self):
        listener = Listener(self, reply=b'{"data":[]}')
        proxy = {'http_proxy': 'http://127.0.0.1:9', 'HTTP_PROXY': 'http://127.0.0.1:9', 'no_proxy': '', 'NO_PROXY': ''}
        with patch.dict(os.environ, proxy):
            self.assertEqual(api_request(f'http://127.0.0.1:{listener.port}', '/models', ''), b'{"data":[]}')
        self.assertTrue(listener.finish().startswith(b'GET /v1/models '))


if __name__ == '__main__':
    unittest.main()
