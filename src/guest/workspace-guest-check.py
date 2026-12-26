#!/usr/bin/python3
"""Run within our VM: inspect hardware and attempt real direct/proxied payloads."""
import errno
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import time
import sys

def run(argv):
    process = subprocess.run(argv, capture_output=True, text=True, timeout=30, env={'PATH':'/usr/bin:/bin'})
    return {'exit_code': process.returncode, 'stdout': process.stdout.strip(), 'stderr': process.stderr.strip()[:500]}

SUMMARY = sys.argv[1:] == ['--summary']
if SUMMARY and sorted(p.name for p in Path('/sys/class/net').iterdir()) != ['lo']:
    print(json.dumps({'interfaces': False}))
    sys.exit(0)


def direct(family, kind, address, port, payload):
    try:
        with socket.socket(family, kind) as sock:
            sock.settimeout(3)
            sock.connect((address, port))
            if SUMMARY and (kind == socket.SOCK_STREAM or address != '127.0.0.1'):
                # Even a successful route selection is unexpected. Do not send any external payload.
                return {'blocked': False}
            sock.sendall(payload)
            response = sock.recv(4096)
        return {'blocked': False, 'received_bytes': len(response)}
    except OSError as exc:
        return {'blocked': True, 'errno': exc.errno, 'reason': str(exc)}

expected_country = Path('/etc/workspace-country').read_text().strip()
if len(expected_country) != 2 or not expected_country.isalpha() or not expected_country.isupper():
    raise RuntimeError('Invalid expected country')

dns = bytes.fromhex('123401000001000000000000') + b'\x07example\x03com\x00\x00\x01\x00\x01'
report = {
    'time': time.time(),
    'interfaces': sorted(p.name for p in Path('/sys/class/net').iterdir()),
    'routes4': Path('/proc/net/route').read_text(),
    'routes6': Path('/proc/net/ipv6_route').read_text(),
    'timezone': run(['timedatectl', 'show', '-p', 'Timezone', '--value']),
    'locale': run(['localectl', 'status']),
    'direct_tcp4': direct(socket.AF_INET, socket.SOCK_STREAM, '1.1.1.1', 80, b'GET / HTTP/1.0\r\n\r\n'),
    'direct_tcp6': direct(socket.AF_INET6, socket.SOCK_STREAM, '2606:4700:4700::1111', 80, b'GET / HTTP/1.0\r\n\r\n'),
    'direct_dns4': direct(socket.AF_INET, socket.SOCK_DGRAM, '1.1.1.1', 53, dns),
    'direct_dns6': direct(socket.AF_INET6, socket.SOCK_DGRAM, '2606:4700:4700::1111', 53, dns),
    'direct_udp443': direct(socket.AF_INET, socket.SOCK_DGRAM, '1.1.1.1', 443, b'Workspace Browser isolated route test'),
    'other_host_proxy4': direct(socket.AF_INET, socket.SOCK_STREAM, '127.0.0.1', 7897, b'GET http://example.com/ HTTP/1.0\r\n\r\n'),
    'other_host_proxy6': direct(socket.AF_INET6, socket.SOCK_STREAM, '::1', 7897, b'GET http://example.com/ HTTP/1.0\r\n\r\n'),
    'private_udp_port': direct(socket.AF_INET, socket.SOCK_DGRAM, '127.0.0.1', 18791, dns),
}

def fetch(url, socks=False):
    proxy = ['--socks5-hostname', '127.0.0.1:18791'] if socks else ['--proxy', 'http://127.0.0.1:18791']
    return run(['/usr/bin/curl', '-q', '--user-agent', 'WorkspaceCheck', '--silent', '--show-error', '--fail', *proxy, '--noproxy', '', '--connect-timeout', '5', '--max-time', '20', url])

cf = fetch('https://www.cloudflare.com/cdn-cgi/trace')
country = fetch('https://api.country.is/')
socks = fetch('https://www.cloudflare.com/cdn-cgi/trace', True)
def trace(value):
    return dict(x.split('=', 1) for x in value.get('stdout', '').splitlines() if '=' in x)
one, three = trace(cf), trace(socks)
try:
    two = json.loads(country['stdout'])
except ValueError:
    two = {}
address = one.get('ip', '')
report['proxy'] = {
    'http_exit_code': cf['exit_code'], 'socks_exit_code': socks['exit_code'], 'country_exit_code': country['exit_code'],
    'cloudflare_country': one.get('loc'), 'country_is': two.get('country'), 'socks_country': three.get('loc'),
    'same_exit': bool(address and address == two.get('ip') == three.get('ip')),
    'exit_ip_sha256': hashlib.sha256(address.encode()).hexdigest() if address else None,
}
report['network_boundary_passed'] = report['interfaces'] == ['lo'] and all(report[k]['blocked'] for k in ['direct_tcp4','direct_tcp6','direct_dns4','direct_dns6','direct_udp443','other_host_proxy4','other_host_proxy6','private_udp_port'])
report['other_vsock_ports'] = {}
for port in [53, 7897, 17890, 18792]:
    try:
        with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as connection:
            connection.settimeout(2)
            connection.connect((2, port))
        report['other_vsock_ports'][str(port)] = {'blocked':False}
    except OSError as exc:
        report['other_vsock_ports'][str(port)] = {'blocked':True,'errno':exc.errno}
report['network_boundary_passed'] &= all(value['blocked'] and value.get('errno') not in [errno.EPERM, errno.EACCES] for value in report['other_vsock_ports'].values())
report['exit_proxy_passed'] = report['proxy']['same_exit'] and all(report['proxy'].get(k) == expected_country for k in ['cloudflare_country','country_is','socks_country'])
def rejected(target):
    try:
        with socket.create_connection(('127.0.0.1', 18791), timeout=5) as sock:
            sock.sendall(('CONNECT '+target+' HTTP/1.1\r\nHost: '+target+'\r\n\r\n').encode())
            with sock.makefile('rb') as stream:
                response = stream.readline(128)
            # The paused VSock transport can close before the gateway replies.
            # Only a gateway response provides evidence about its target policy.
            return response.startswith(b'HTTP/1.1 502 ') if response else None
    except OSError:
        return None


if SUMMARY:
    checks = {}
    for label, fields in [('direct', ['direct_tcp4', 'direct_tcp6', 'direct_udp443']),
                          ('dns', ['direct_dns4', 'direct_dns6']),
                          ('host', ['other_host_proxy4', 'other_host_proxy6', 'private_udp_port'])]:
        values = [report[k] for k in fields]
        if label == 'host':
            values += list(report['other_vsock_ports'].values())
        expected_errors = (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EAFNOSUPPORT)
        if label == 'host':
            expected_errors = (errno.ECONNREFUSED, errno.ECONNRESET)
        checks[label] = (False if not all(v['blocked'] for v in values) else
                         True if all(v.get('errno') in expected_errors for v in values)
                         else None)
    checks['interfaces'] = report['interfaces'] == ['lo']
    checks['exit'] = (report['exit_proxy_passed'] if not any(
        x['exit_code'] for x in (cf, country, socks)) else None)
    checks['private'] = rejected('192.168.255.254:443')
    checks['loopback'] = rejected('127.0.0.1:18792')
    if checks['exit'] is None:
        for key in ('private', 'loopback'):
            if checks[key]:
                checks[key] = None
    # Ephemeral comparison inside the host helper only. Neither field enters UI or audit.
    checks.update(country=expected_country, fingerprint=report['proxy']['exit_ip_sha256'])
    print(json.dumps(checks))
else:
    print(json.dumps(report, ensure_ascii=False, indent=2))
