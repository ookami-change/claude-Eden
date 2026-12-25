"""Called inside the build sandbox, before any recipe runs."""
import errno
import json
import os
import socket
import subprocess
import sys


def require_denial(key, attempt):
    try:
        attempt()
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES):
            return exc.errno
    raise RuntimeError('Policy check failed: ' + key)


def connect(family, kind, address):
    with socket.socket(family, kind) as sock:
        sock.settimeout(.4)
        if kind == socket.SOCK_DGRAM:
            sock.sendto(b'probe', address)
        else:
            sock.connect(address)


def test():
    v4, v6 = socket.AF_INET, socket.AF_INET6
    tcp, udp = socket.SOCK_STREAM, socket.SOCK_DGRAM
    # Fail on loopback first. Refused, unreachable or timeout is not policy denial.
    checks = {}
    for key, family, kind, addr in [
        ('loopback', v4, tcp, ('127.0.0.1', 1)),
        ('loopback6', v6, tcp, ('::1', 1)),
        ('private', v4, tcp, ('192.168.255.254', 443)),
        ('testnet', v4, tcp, ('192.0.2.1', 443)),
        ('dns_udp', v4, udp, ('192.0.2.1', 53)),
        ('udp6', v6, udp, ('2001:db8::1', 53)),
        ('host_socket', socket.AF_UNIX, tcp, sys.argv[2])
    ]:
        checks[key] = require_denial(key, lambda: connect(family, kind, addr))
    checks['host_file'] = require_denial('host_file', lambda: open(sys.argv[1], 'rb'))
    checks['bind'] = require_denial('bind', lambda: socket.socket().bind(('127.0.0.1', 0)))
    if any(k.lower().endswith('_proxy') or k in ('SSH_AUTH_SOCK', 'GH_TOKEN', 'GITHUB_TOKEN') for k in os.environ):
        raise RuntimeError('Inherited environment')
    if len(sys.argv) == 3:
        subprocess.run([sys.executable, '-IB', __file__, *sys.argv[1:], 'child'], check=True)
    print(json.dumps(checks))


if __name__ == '__main__':
    test()
