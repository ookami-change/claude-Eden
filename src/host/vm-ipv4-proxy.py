#!/usr/bin/python3
"""Loopback gateway: remote DNS over SG/IPv4, numeric IPv4 SOCKS targets only.

Run inside browser-only.sb. Every outbound socket goes to 127.0.0.1:18791;
there is no system DNS, IPv6 target, UDP associate, DIRECT, or other proxy.
The browser's end-to-end TLS passes through unchanged.
"""
import http.client
import ipaddress
import json
import select
import socket
import socketserver
import ssl
import struct
import threading
import time
from urllib.parse import quote, urlsplit
import importlib.util
from pathlib import Path

# Fixed local capability. It cannot choose a host socket or an IP destination.
_agent_spec = importlib.util.spec_from_file_location('workspace_ssh_filter', Path(__file__).with_name('workspace-ssh-filter.py'))
_agent_filter = importlib.util.module_from_spec(_agent_spec)
_agent_spec.loader.exec_module(_agent_filter)

CACHE = {}
LOCK = threading.Lock()

def exact(sock, count):
    data = b''
    while len(data) < count:
        block = sock.recv(count - len(data))
        if not block:
            raise ConnectionError('Truncated proxy request')
        data += block
    return data

def ipv4(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if address.version != 4 or not address.is_global:
            raise ValueError('Only public IPv4 destinations are supported')
        return str(address)
    domain = host.rstrip('.').encode('idna').decode('ascii')
    if not domain or len(domain) > 253 or any(c in domain for c in '/:@\\\r\n'):
        raise ValueError('Invalid domain')
    with LOCK:
        cached = CACHE.get(domain)
        if cached and cached[0] > time.monotonic():
            return cached[1]
    # CONNECT uses a literal IPv4 address. TLS verifies Cloudflare's IP certificate.
    conn = http.client.HTTPSConnection('127.0.0.1', 18791, timeout=15, context=ssl.create_default_context())
    conn.set_tunnel('1.1.1.1', 443)
    try:
        conn.request('GET', '/dns-query?name=' + quote(domain, safe='') + '&type=A', headers={'Accept': 'application/dns-json', 'Host': '1.1.1.1'})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError('SG encrypted DNS failed')
        result = json.loads(response.read(131072))
    finally:
        conn.close()
    if result.get('Status') != 0:
        raise ValueError('DNS query failed')
    addresses = [str(ipaddress.IPv4Address(answer['data'])) for answer in result.get('Answer', []) if answer.get('type') == 1 and ipaddress.IPv4Address(answer['data']).is_global]
    if not addresses:
        raise ValueError('No public IPv4 DNS answer')
    with LOCK:
        CACHE[domain] = (time.monotonic() + 60, addresses[0])
    return addresses[0]

def upstream(host, port):
    address = ipv4(host)
    if not 1 <= port <= 65535:
        raise ValueError('Invalid port')
    sock = socket.create_connection(('127.0.0.1', 18791), timeout=15)
    try:
        sock.sendall(b'\x05\x01\x00')
        if exact(sock, 2) != b'\x05\x00':
            raise ConnectionError('SG proxy handshake failed')
        sock.sendall(b'\x05\x01\x00\x01' + socket.inet_aton(address) + struct.pack('!H', port))
        version, status, reserved, atyp = exact(sock, 4)
        if version != 5 or status != 0:
            raise ConnectionError('SG proxy destination failed')
        if atyp == 1:
            exact(sock, 6)
        elif atyp == 4:
            exact(sock, 18)
        elif atyp == 3:
            exact(sock, exact(sock, 1)[0] + 2)
        else:
            raise ConnectionError('Invalid SG proxy response')
        sock.settimeout(None)
        return sock
    except Exception:
        sock.close()
        raise

def relay(client, remote, initial=b''):
    if initial:
        remote.sendall(initial)
    sockets = [client, remote]
    pending = [bytearray(), bytearray()]
    readable = [True, True]
    shutdown = [False, False]
    for sock in sockets:
        sock.setblocking(False)
    while any(readable) or any(pending):
        reads = [sockets[i] for i in range(2) if readable[i] and len(pending[1-i]) < 262144]
        writes = [sockets[i] for i in range(2) if pending[i]]
        for i in range(2):
            if not readable[1-i] and not pending[i] and not shutdown[i]:
                sockets[i].shutdown(socket.SHUT_WR)
                shutdown[i] = True
        ready_read, ready_write, _ = select.select(reads, writes, [], 180)
        if not ready_read and not ready_write:
            return
        for sock in ready_write:
            i = sockets.index(sock)
            try:
                sent = sock.send(pending[i])
                del pending[i][:sent]
            except BlockingIOError:
                pass
        for sock in ready_read:
            i = sockets.index(sock)
            try:
                block = sock.recv(65536)
                if block:
                    pending[1-i].extend(block)
                else:
                    readable[i] = False
            except BlockingIOError:
                pass

class Gateway(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(20)
        remote = None
        kind = None
        connected = False
        try:
            first = exact(self.request, 1)
            if first == b'\x05':
                kind = 'socks'
                methods = exact(self.request, exact(self.request, 1)[0])
                if 0 not in methods:
                    self.request.sendall(b'\x05\xff')
                    return
                self.request.sendall(b'\x05\x00')
                version, command, reserved, atyp = exact(self.request, 4)
                if version != 5 or command != 1:
                    self.request.sendall(b'\x05\x07\x00\x01' + b'\0'*6)
                    return
                if atyp == 1:
                    host = socket.inet_ntoa(exact(self.request, 4))
                elif atyp == 3:
                    host = exact(self.request, exact(self.request, 1)[0]).decode('ascii')
                else:
                    self.request.sendall(b'\x05\x08\x00\x01' + b'\0'*6)
                    return
                port = struct.unpack('!H', exact(self.request, 2))[0]
                remote = upstream(host, port)
                self.request.sendall(b'\x05\x00\x00\x01' + b'\0'*6)
                connected = True
                relay(self.request, remote)
            else:
                kind = 'http'
                header = first
                while b'\r\n\r\n' not in header:
                    if len(header) > 65536:
                        raise ValueError('Oversize proxy header')
                    block = self.request.recv(4096)
                    if not block:
                        return
                    header += block
                text, initial = header.split(b'\r\n\r\n', 1)
                lines = text.decode('iso-8859-1').split('\r\n')
                method, target, version = lines[0].split(' ', 2)
                if method.upper() == 'CONNECT':
                    uri = urlsplit('//' + target)
                    if target in ('workspace-agent.invalid:22', 'workspace-mac.invalid:22'):
                        if initial:
                            raise ValueError('Pipelined agent messages are not accepted')
                        ticket = _agent_filter.authorize_http(lines)
                        if target == 'workspace-mac.invalid:22':
                            import mac_login
                            mac_login.forward(self.request, ticket)
                            return
                        self.request.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
                        connected = True
                        _agent_filter.serve(self.request, ticket)
                        return
                    remote = upstream(uri.hostname, uri.port or 443)
                    self.request.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
                    connected = True
                    relay(self.request, remote, initial)
                else:
                    uri = urlsplit(target)
                    if uri.scheme != 'http' or not uri.hostname or uri.username or uri.password:
                        raise ValueError('Expected an ordinary HTTP proxy request')
                    remote = upstream(uri.hostname, uri.port or 80)
                    origin = (uri.path or '/') + ('?' + uri.query if uri.query else '')
                    forwarded = [f'{method} {origin} {version}']
                    forwarded.extend(line for line in lines[1:] if line.partition(':')[0].lower() not in ['proxy-authorization','proxy-connection','connection'])
                    forwarded.extend(['Connection: close', '', ''])
                    connected = True
                    relay(self.request, remote, '\r\n'.join(forwarded).encode('iso-8859-1') + initial)
        except (OSError, ValueError, RuntimeError, UnicodeError) as exc:
            if not connected:
                try:
                    if kind == 'socks':
                        self.request.sendall(b'\x05\x04\x00\x01' + b'\0'*6)
                    elif kind == 'http':
                        self.request.sendall(b'HTTP/1.1 502 SG gateway unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                except OSError:
                    pass
        finally:
            if remote is not None:
                remote.close()

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

if __name__ == '__main__':
    with Server(('127.0.0.1', 18792), Gateway) as server:
        server.serve_forever()
