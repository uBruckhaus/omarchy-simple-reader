"""OpenAI-compatible speech servers, with owner-only optional credentials."""
import http.client
import ipaddress
import json
import os
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


WILDCARDS = {ipaddress.ip_address('0.0.0.0'), ipaddress.ip_address('::')}


def _unmapped(address):
    return getattr(address, 'ipv4_mapped', None) or address


def loopback_addresses(host):
    """The loopback IPs a host name stands for; [] when it is not a loopback host."""
    host = (host or '').lower()
    if host.rstrip('.') == 'localhost':
        return [ipaddress.ip_address('127.0.0.1'), ipaddress.ip_address('::1')]
    try:
        address = _unmapped(ipaddress.ip_address(host))
    except ValueError:
        return []
    return [address] if address.is_loopback else []


def endpoint_url(endpoint):
    url = urllib.parse.urlsplit(str(endpoint).strip().rstrip('/'))
    if not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('Enter a provider base URL without credentials, query or fragment')
    try:
        port = url.port
    except ValueError:
        port = -1
    if port is not None and not 1 <= port <= 65535:
        raise ValueError('Enter a port between 1 and 65535')
    if url.scheme != 'https' and not (url.scheme == 'http' and loopback_addresses(url.hostname)):
        raise ValueError('Use HTTPS for remote providers')
    return urllib.parse.urlunsplit(url)


def endpoint_port(url):
    return url.port if url.port is not None else (443 if url.scheme == 'https' else 80)


def _proc_address(text):
    """Address column of /proc/net/tcp{,6}: 32-bit words in host byte order."""
    address, port = text.split(':')
    raw = bytes.fromhex(address)
    raw = b''.join(raw[i:i + 4][::-1] if sys.byteorder == 'little' else raw[i:i + 4] for i in range(0, len(raw), 4))
    return _unmapped(ipaddress.ip_address(raw)), int(port, 16)


def _socket_rows(proc_net):
    """(local, remote, state, uid) of every TCP socket in the kernel's tables."""
    for name in ('tcp', 'tcp6'):
        try:
            lines = (Path(proc_net) / name).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            try:
                yield _proc_address(fields[1]), _proc_address(fields[2]), fields[3], int(fields[7])
            except (IndexError, ValueError):
                continue


def loopback_owned_by_user(host, port, proc_net='/proc/net', uid=None):
    """True when every socket listening for host:port belongs to this user, and there is one.

    The cheap check before connecting: another local user's listener on that port is never
    contacted. The kernel's socket table records the owner uid of each socket; wildcard
    listeners (0.0.0.0, ::) count too."""
    uid = os.getuid() if uid is None else uid
    wanted = set(loopback_addresses(host))
    if not wanted:
        return False
    # :: (dual-stack) accepts IPv4 and IPv6 connections, 0.0.0.0 only IPv4 ones.
    wanted |= {w for w in WILDCARDS if w.version == 6 or any(a.version == 4 for a in wanted)}
    owners = {owner for local, _, state, owner in _socket_rows(proc_net)
              if state == '0A' and local[1] == port and local[0] in wanted}
    return owners == {uid}


def connection_owned_by_user(local, peer, proc_net='/proc/net', uid=None):
    """True when the server end of this loopback TCP connection belongs to this user.

    local and peer are our socket's (ip, port). The server's row in the socket table has
    them swapped (its local address is our peer) and records the server socket's owner."""
    uid = os.getuid() if uid is None else uid
    ours = (_unmapped(ipaddress.ip_address(local[0])), local[1])
    theirs = (_unmapped(ipaddress.ip_address(peer[0])), peer[1])
    if not theirs[0].is_loopback:
        return False
    return any(row_local == theirs and row_remote == ours and state == '01' and owner == uid
               for row_local, row_remote, state, owner in _socket_rows(proc_net))


def not_sent(where):
    return ValueError(f'Nothing sent: no server of your user account listens on {where}. '
                      'Start the server under your own account, or check the address.')


def connect_owned(address, timeout, source_address=None):
    """socket.create_connection for loopback providers: only to loopback IPs, and the
    connected socket is handed to HTTP only when this user owns the server's end."""
    host, port = address
    error = OSError(f'{host} is not a loopback address')
    for ip in loopback_addresses(host):
        try:
            sock = socket.create_connection((str(ip), port), timeout)
        except OSError as failure:
            error = failure
            continue
        try:
            for _ in range(5):  # the server's row appears with the handshake; a short grace
                if connection_owned_by_user(sock.getsockname()[:2], sock.getpeername()[:2]):
                    return sock
                time.sleep(0.01)
        except BaseException:
            sock.close()
            raise
        sock.close()
        raise not_sent(f'{host}:{port}')
    raise error


class OwnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = connect_owned


class OwnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = connect_owned


class OwnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(OwnedHTTPConnection, req)


class OwnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(OwnedHTTPSConnection, req, context=self._context)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api_request(endpoint, path, token, payload=None, limit=32 * 1024 * 1024, timeout=60):
    base = endpoint_url(endpoint)
    if not base.endswith('/v1'):
        base += '/v1'
    headers = {'Content-Type': 'application/json'}
    if token:
        if '\n' in token or '\r' in token:
            raise ValueError('Invalid token')
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(base + path, headers=headers,
                                     data=json.dumps(payload).encode() if payload is not None else None)
    url = urllib.parse.urlsplit(base)
    handlers = [NoRedirect()]  # no redirects at all: the checked endpoint is the only one contacted
    if loopback_addresses(url.hostname):
        # Loopback addresses: never through an environment proxy, only to loopback IPs, and only
        # to a listener of this user account, checked before connecting and again on the
        # connected socket (this says nothing about where that server sends the text).
        if not loopback_owned_by_user(url.hostname, endpoint_port(url)):
            raise not_sent(url.netloc)
        handlers += [urllib.request.ProxyHandler({}), OwnedHTTPHandler(), OwnedHTTPSHandler()]
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=timeout) as response:
            data = response.read(limit + 1)
            if len(data) > limit:
                raise ValueError('Provider response is too large')
            return data
    except urllib.error.HTTPError as error:
        raise ValueError(f'Server returned HTTP {error.code}. Check endpoint, token and model.') from None
    except urllib.error.URLError:
        raise ValueError('Cannot reach the server. Check that it is running, the endpoint and the network.') from None
    except (http.client.HTTPException, OSError):
        raise ValueError('The server closed the connection or sent an invalid reply.') from None


def saved_token(path, endpoint):
    try:
        data = json.loads(Path(path).read_text())
        return str(data.get('token', '')) if data.get('endpoint') == endpoint_url(endpoint) else ''
    except (OSError, ValueError, TypeError):
        return ''


def store_token(path, endpoint, token, remember):
    path = Path(path)
    if not remember or not token:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.speech-token-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump({'endpoint': endpoint_url(endpoint), 'token': token}, output)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def list_models(endpoint, token):
    data = json.loads(api_request(endpoint, '/models', token, limit=2 * 1024 * 1024))
    if not isinstance(data, dict) or not isinstance(data.get('data', []), list):
        raise ValueError('Provider returned no model list')
    return sorted({item['id'] for item in data.get('data', [])
                   if isinstance(item, dict) and isinstance(item.get('id'), str) and len(item['id']) <= 256})[:200]


def synthesize(config, token, text, output):
    if not text.strip() or len(text) > 4096:
        raise ValueError('Speech input must contain 1–4096 characters')
    model, voice = config.get('online_model', '').strip(), config.get('online_voice', '').strip()
    if not model or not voice:
        raise ValueError('Choose an online speech model and voice')
    data = api_request(config['online_endpoint'], '/audio/speech', token,
                       {'model': model, 'voice': voice, 'input': text, 'response_format': 'wav', 'speed': 1.0})
    if len(data) < 44 or data[:4] != b'RIFF' or data[8:12] != b'WAVE':
        raise ValueError('Provider did not return WAV audio. Use a compatible speech endpoint.')
    Path(output).write_bytes(data)
    os.chmod(output, 0o600)


if __name__ == '__main__':
    try:
        payload = json.loads(sys.stdin.readline())
        config, token = payload['settings'], payload.get('token', '')
        if payload.get('action') == 'models':
            print(json.dumps({'models': list_models(config['online_endpoint'], token)}))
        else:
            synthesize(config, token, Path(payload['input']).read_text(), payload['output'])
    except (ValueError, KeyError, OSError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
