#!/usr/bin/env python3
"""A dedicated proxy process; never changes host routes, DNS, TUN or firewall."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time

BASE = Path.home() / 'Library/Application Support/WorkspaceVM'
RUNTIME = BASE / 'runtime'
CONFIG = RUNTIME / 'config.json'
CORE = BASE / 'bin/mihomo'
PROFILE = BASE / 'gateway.sb'
CORE_PROFILE = BASE / 'core.sb'
STATE = BASE / 'state.json'
SOCKET = str(RUNTIME / 'core.sock')
PORT = 18791
PROXY = 'http://127.0.0.1:' + str(PORT)


class ExitMismatchError(RuntimeError):
    pass


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix='.workspace-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def settings(value=None):
    value = json.loads((BASE / 'node.local.json').read_text()) if value is None else value
    required = {'server', 'port', 'sni', 'password', 'certificate_sha256', 'country'}
    if set(value) != required:
        raise ValueError('Node settings must contain exactly the documented fields')
    address = ipaddress.ip_address(value['server'])
    if address.version != 4 or not address.is_global:
        raise ValueError('The node needs a public numeric IPv4 address')
    if type(value['port']) is not int or not 1 <= value['port'] <= 65535:
        raise ValueError('Invalid node port')
    if not isinstance(value['sni'], str) or not re.fullmatch(r'[A-Za-z0-9.-]{1,253}', value['sni']):
        raise ValueError('Invalid TLS server name')
    if not isinstance(value['password'], str) or not value['password'] or value['password'].startswith('REPLACE_'):
        raise ValueError('Enter your node credential locally')
    if not re.fullmatch(r'[a-fA-F0-9]{64}', value['certificate_sha256']) or len(set(value['certificate_sha256'])) == 1:
        raise ValueError('Supply a verified certificate SHA-256, without separators')
    if not re.fullmatch(r'[A-Z]{2}', value['country']):
        raise ValueError('Expected a two-letter country code')
    return value


def config_for(value, base=None):
    value = settings(value)
    base = BASE if base is None else Path(base)
    return {
        'mixed-port': PORT, 'bind-address': '127.0.0.1', 'allow-lan': False,
        'mode': 'rule', 'log-level': 'warning', 'ipv6': False,
        'external-controller-unix': str(base / 'runtime/core.sock'),
        'tun': {'enable': False}, 'profile': {'store-selected': False},
        'dns': {'enable': True, 'ipv6': False, 'enhanced-mode': 'redir-host',
                'nameserver': ['https://1.1.1.1/dns-query#WORKSPACE-EXIT'],
                'default-nameserver': ['1.1.1.1']},
        'proxies': [{'name': 'fixed-exit', 'type': 'hysteria2',
                     'server': value['server'], 'port': value['port'],
                     'password': value['password'], 'sni': value['sni'],
                     'skip-cert-verify': False, 'fingerprint': value['certificate_sha256']}],
        'proxy-groups': [{'name': 'WORKSPACE-EXIT', 'type': 'select', 'proxies': ['fixed-exit']}],
        'rules': ['MATCH,WORKSPACE-EXIT'],
    }


def policies(value):
    value = settings(value)
    deny = '(version 1)\n(allow default)\n(deny network-outbound (remote ip "*:*"))\n'
    no_dns = '(deny network-outbound (literal "/private/var/run/mDNSResponder"))\n'
    # sandbox-exec is a compatibility dependency. Test it on the target macOS.
    core = deny + '(allow network-outbound (remote udp "*:' + str(value['port']) + '"))\n' + no_dns
    gateway = deny + '(allow network-outbound (remote tcp "localhost:18791"))\n' + no_dns
    return core, gateway


def validate_config():
    value = settings()
    if json.loads(CONFIG.read_text()) != config_for(value):
        raise RuntimeError('Dedicated proxy configuration differs from the reviewed settings')
    core, gateway = policies(value)
    if CORE_PROFILE.read_text() != core or PROFILE.read_text() != gateway:
        raise RuntimeError('Dedicated process network restrictions have changed')
    return value


def state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def ours(pid):
    if type(pid) is not int or pid < 2:
        return False
    row = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'args='], capture_output=True, text=True, timeout=5)
    return row.returncode == 0 and str(CORE) in row.stdout and str(CONFIG) in row.stdout


def api(route):
    class UnixHTTP(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(5)
            self.sock.connect(SOCKET)
    client = UnixHTTP('localhost', timeout=5)
    try:
        client.request('GET', route)
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError('Dedicated proxy API unavailable')
        return json.loads(response.read())
    finally:
        client.close()


def fetch(url, socks=False, retry_transport=False):
    # Match the VM gateway. A proxy can resolve a hostname to IPv6 even with curl -4.
    hosts = {'https://www.cloudflare.com/cdn-cgi/trace': 'www.cloudflare.com',
             'https://api.country.is/': 'api.country.is'}
    host = hosts.get(url)
    if not host:
        return _probe_request(url, socks, retry_transport, [])
    dns = 'https://1.1.1.1/dns-query?name=' + host + '&type=A'
    reply = json.loads(_probe_request(dns, socks, retry_transport, ['-H', 'Accept: application/dns-json']))
    if reply.get('Status') == 0:
        for answer in reply.get('Answer', []):
            if answer.get('type') == 1:
                address = ipaddress.IPv4Address(answer['data'])
                if address.is_global and not address.is_multicast:
                    # Only the CONNECT destination changes. TLS still verifies the original hostname.
                    return _probe_request(url, socks, retry_transport,
                                          ['--connect-to', f'{host}:443:{address}:443'])
    raise RuntimeError('No public IPv4 address for exit probe')


class ExitProbeTimeout(RuntimeError):
    """No contradictory response, but at least one probe timed out."""


class _RequestTimeout(RuntimeError):
    """A single request cannot determine the other probes' results."""


def _probe_request(url, socks, retry_transport, options):
    proxy = ['--socks5-hostname', '127.0.0.1:' + str(PORT)] if socks else ['--proxy', PROXY]
    argv = ['/usr/bin/sandbox-exec', '-f', str(PROFILE), '/usr/bin/curl',
            '-q', '--silent', '--show-error', '--fail', *proxy, '--noproxy', '', *options,
            '--connect-timeout', '5', '--max-time', '12', url]
    attempts = 2 if retry_transport else 1
    only_timeouts = True
    for attempt in range(attempts):
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=15)
            code = result.returncode
            if code == 0:
                return result.stdout
        except subprocess.TimeoutExpired:
            code = 28
        only_timeouts = only_timeouts and code == 28
        # No retry for a received country mismatch, HTTP rejection, or TLS verification failure.
        if code not in {5, 6, 7, 18, 28, 35, 52, 55, 56, 92} or attempt + 1 == attempts:
            if only_timeouts:
                raise _RequestTimeout('Exit request timed out')
            raise RuntimeError('Exit probe failed (curl code ' + str(code) + '); no new lease')


def _probe_address(expected, pinned=None):
    # A timeout in one future must not hide a mismatch or rejection in another.
    with ThreadPoolExecutor(max_workers=3) as pool:
        a = pool.submit(fetch, 'https://www.cloudflare.com/cdn-cgi/trace', retry_transport=True)
        b = pool.submit(fetch, 'https://api.country.is/', retry_transport=True)
        c = pool.submit(fetch, 'https://www.cloudflare.com/cdn-cgi/trace', True, retry_transport=True)
        address = pinned
        timed_out = False
        for future, field in ((a, 'loc'), (b, 'country'), (c, 'loc')):
            try:
                raw = future.result()
            except _RequestTimeout:
                timed_out = True
                continue
            data = (json.loads(raw) if field == 'country' else
                    dict(line.split('=', 1) for line in raw.splitlines() if '=' in line))
            ip = data.get('ip')
            if (data.get(field) != expected or not isinstance(ip, str) or not ip
                    or (address is not None and ip != address)):
                raise ExitMismatchError('Exit country or HTTP/SOCKS consistency check failed')
            ipaddress.ip_address(ip)
            address = ip
    if timed_out:
        raise ExitProbeTimeout('Exit probe timed out')
    return address


def verify_exit():
    expected = settings()['country']
    address = _probe_address(expected)
    result = {'verified_at_utc': datetime.now(timezone.utc).isoformat(),
              'country': expected, 'http_socks_same_exit': True,
              'exit_ip_sha256': hashlib.sha256(address.encode()).hexdigest()}
    save(BASE / 'last-verification.json', result)
    return result


def stop():
    pid = state().get('pid')
    if ours(pid):
        os.kill(pid, signal.SIGTERM)
        for _ in range(30):
            if not ours(pid):
                break
            time.sleep(.1)
        if ours(pid):
            raise RuntimeError('Dedicated proxy has not exited')
    save(STATE, {'enabled': False})
    return {'enabled': False, 'message': 'Workspace networking paused. Host networking is unchanged.'}


def start():
    validate_config()
    current = state()
    if not ours(current.get('pid')):
        with socket.socket() as check:
            if check.connect_ex(('127.0.0.1', PORT)) == 0:
                raise RuntimeError('Dedicated proxy port is occupied')
        result = subprocess.run([str(CORE), '-t', '-d', str(RUNTIME), '-f', str(CONFIG)], capture_output=True, timeout=20)
        if result.returncode:
            raise RuntimeError('Dedicated proxy configuration validation failed; credentials are not printed')
        with (BASE / 'core.log').open('a') as log:
            child = subprocess.Popen(['/usr/bin/sandbox-exec', '-f', str(CORE_PROFILE), str(CORE),
                                      '-d', str(RUNTIME), '-f', str(CONFIG)], stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=log, start_new_session=True)
        save(STATE, {'enabled': False, 'pid': child.pid})
        for _ in range(50):
            if child.poll() is not None:
                raise RuntimeError('Dedicated proxy exited')
            try:
                api('/version')
                break
            except (OSError, ValueError, RuntimeError):
                time.sleep(.1)
    try:
        live = api('/configs')
        group = api('/proxies')['proxies']['WORKSPACE-EXIT']
        if live['mode'] != 'rule' or group['all'] != ['fixed-exit'] or group['now'] != 'fixed-exit':
            raise RuntimeError('Unexpected live proxy selector')
        verified = verify_exit()
        current = state()
        current.update(enabled=True, verification=verified)
        save(STATE, current)
        return verified
    except Exception:
        stop()
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['probe', 'status'])
    args = parser.parse_args()
    print(json.dumps(verify_exit() if args.action == 'probe' else {'enabled': state().get('enabled', False),
                                                                'running': ours(state().get('pid'))}, indent=2))
