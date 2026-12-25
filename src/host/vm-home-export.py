#!/usr/bin/python3
"""Host-only read view of the guest /home/browser directory.

The guest is never given a host folder. This process asks the guest, over the
existing control socket, for one path at a time and serves that data on
127.0.0.1. The mount URL contains an unguessable token so another local
program cannot browse the view. Writes are refused.
"""
import base64
import json
import os
import secrets
import subprocess
import sys
import threading
from datetime import datetime, timezone
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote
from xml.sax.saxutils import escape

import vmctl
import access

EPOCH = None

HOST = '127.0.0.1'
PORT = int(os.environ.get('VM_HOME_PORT', '18793'))
MOUNT = Path(os.environ.get('VM_HOME_MOUNT', Path.home() / 'Library/Application Support/WorkspaceVM/guest-home'))
GUEST_ROOT = '/home/browser'
CHUNK = 512 * 1024
TOKEN = os.environ.get('VM_HOME_TOKEN') or secrets.token_urlsafe(32)
PREFIX = '/' + TOKEN
LOCK = threading.Lock()
CACHE = {}
CACHE_TTL = 3

GUEST = r'''
import base64, json, os, sys
from pathlib import Path
root = Path('/home/browser').resolve()
op, rel, off_s, len_s = sys.argv[1:5]
rel = rel.replace('\\', '/').lstrip('/')
parts = [p for p in rel.split('/') if p not in ('', '.')]
if any(p == '..' for p in parts):
    print(json.dumps({'error': 'outside'})); raise SystemExit
target = (root.joinpath(*parts)).resolve() if parts else root
if target != root and root not in target.parents:
    print(json.dumps({'error': 'outside'})); raise SystemExit
if not target.exists():
    print(json.dumps({'error': 'missing'})); raise SystemExit
if op == 'list':
    rows = []
    if target.is_dir() and not target.is_symlink():
        for item in sorted(target.iterdir(), key=lambda p: p.name):
            try:
                resolved = item.resolve()
            except OSError:
                continue
            if resolved != root and root not in resolved.parents:
                continue
            try:
                st = resolved.stat()
            except OSError:
                continue
            kind = 'dir' if resolved.is_dir() else 'file'
            rows.append({'name': item.name, 'kind': kind, 'size': st.st_size if kind == 'file' else 0, 'mtime': int(st.st_mtime)})
    st = target.stat()
    print(json.dumps({'kind': 'dir' if target.is_dir() else 'file', 'size': st.st_size if target.is_file() else 0, 'mtime': int(st.st_mtime), 'entries': rows}))
elif op == 'read':
    if not target.is_file():
        print(json.dumps({'error': 'notfile'})); raise SystemExit
    off = max(0, int(off_s)); length = min(max(0, int(len_s)), 524288)
    with open(target, 'rb') as handle:
        handle.seek(off)
        print(json.dumps({'data': base64.b64encode(handle.read(length)).decode(), 'size': target.stat().st_size}))
else:
    print(json.dumps({'error': 'op'}))
'''


def guest(op, rel, offset=0, length=0):
    access.require(not access.locked() and access.generation() == EPOCH, 'locked')
    key = (op, rel, offset, length)
    now = datetime.now(timezone.utc).timestamp()
    cached = CACHE.get(key)
    if cached and now - cached[0] < CACHE_TTL:
        return cached[1]
    with LOCK:
        cached = CACHE.get(key)
        if cached and now - cached[0] < CACHE_TTL:
            return cached[1]
        reply = vmctl.request({
            'op': 'guest',
            'request': {'argv': ['/usr/bin/python3', '-c', GUEST, op, rel, str(offset), str(length)], 'timeout': 30},
        }, timeout=50)
        if reply.get('exit_code') != 0 or 'exit_code' not in reply:
            raise RuntimeError('guest read failed')
        data = json.loads(reply.get('stdout') or '{}')
        if data.get('error'):
            CACHE[key] = (now, data)
            return data
        CACHE[key] = (now, data)
        return data


def http_date(epoch):
    return formatdate(epoch, usegmt=True)


def prop(info, href, name):
    kind = info.get('kind')
    if kind == 'dir':
        body = '<D:resourcetype><D:collection/></D:resourcetype>'
    else:
        body = '<D:resourcetype/>' + f'<D:getcontentlength>{int(info.get("size") or 0)}</D:getcontentlength>'
    title = escape(name or GUEST_ROOT)
    return (
        '<D:response><D:href>' + escape(href) + '</D:href><D:propstat><D:prop>'
        + body
        + '<D:displayname>' + title + '</D:displayname>'
        + '<D:getlastmodified>' + escape(http_date(int(info.get('mtime') or 0))) + '</D:getlastmodified>'
        + '</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>'
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        return

    def path_inside(self):
        raw = unquote(self.path.split('?', 1)[0])
        if raw != PREFIX and not raw.startswith(PREFIX + '/'):
            return None
        return raw[len(PREFIX):].lstrip('/')

    def reject(self, code):
        body = b''
        self.send_response(code)
        self.send_header('Content-Length', '0')
        self.send_header('Connection', 'close')
        self.end_headers()
        return body

    def guard(self):
        if self.client_address[0] != '127.0.0.1':
            self.reject(403)
            return None
        rel = self.path_inside()
        if rel is None:
            self.reject(404)
            return None
        if self.command not in ('OPTIONS', 'PROPFIND', 'GET', 'HEAD'):
            self.reject(405)
            return None
        return rel

    def do_OPTIONS(self):
        if self.guard() is None:
            return
        self.send_response(200)
        self.send_header('DAV', '1')
        self.send_header('Allow', 'OPTIONS, GET, HEAD, PROPFIND')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_PROPFIND(self):
        rel = self.guard()
        if rel is None:
            return
        try:
            info = guest('list', rel)
        except Exception:
            self.reject(503)
            return
        if info.get('error'):
            self.reject(404)
            return
        base = PREFIX + ('/' + quote(rel, safe='/') if rel else '')
        if info.get('kind') == 'dir' and not base.endswith('/'):
            base += '/'
        parts = []
        parts.append(prop(info, base, Path(rel).name if rel else 'browser'))
        depth = self.headers.get('Depth', '1')
        if depth != '0' and info.get('kind') == 'dir':
            for row in info.get('entries') or []:
                href = base + quote(row['name'])
                if row['kind'] == 'dir':
                    href += '/'
                parts.append(prop(row, href, row['name']))
        xml = ('<?xml version="1.0" encoding="utf-8"?>'
               '<D:multistatus xmlns:D="DAV:">' + ''.join(parts) + '</D:multistatus>').encode()
        self.send_response(207)
        self.send_header('Content-Type', 'application/xml; charset=utf-8')
        self.send_header('Content-Length', str(len(xml)))
        self.end_headers()
        self.wfile.write(xml)

    def do_HEAD(self):
        self.do_GET(head=True)

    def do_GET(self, head=False):
        rel = self.guard()
        if rel is None:
            return
        try:
            info = guest('list', rel)
        except Exception:
            self.reject(503)
            return
        if info.get('error') or info.get('kind') != 'file':
            self.reject(404)
            return
        size = int(info.get('size') or 0)
        start, end = 0, size - 1 if size else 0
        status = 200
        range_header = self.headers.get('Range')
        if range_header and range_header.startswith('bytes=') and '-' in range_header[6:] and ',' not in range_header:
            left, right = range_header[6:].split('-', 1)
            try:
                start = int(left) if left else max(0, size - int(right))
                end = int(right) if right and left else (size - 1 if not left else int(right) if right else size - 1)
            except ValueError:
                start, end = 0, size - 1
            start = max(0, start)
            end = min(size - 1, end) if size else 0
            status = 206 if size else 200
        length = 0 if size == 0 else end - start + 1
        self.send_response(status)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(max(0, length)))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Last-Modified', http_date(int(info.get('mtime') or 0)))
        if status == 206:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        self.end_headers()
        if head or length <= 0:
            return
        remaining = length
        offset = start
        while remaining > 0:
            piece = min(CHUNK, remaining)
            try:
                data = guest('read', rel, offset, piece)
            except Exception:
                break
            raw = base64.b64decode(data.get('data') or '')
            if not raw:
                break
            if access.locked() or access.generation() != EPOCH:
                break
            self.wfile.write(raw)
            offset += len(raw)
            remaining -= len(raw)


def mount_local():
    MOUNT.mkdir(mode=0o700, exist_ok=True)
    url = f'http://{HOST}:{PORT}{PREFIX}/'
    current = subprocess.run(['/sbin/mount'], capture_output=True, text=True).stdout
    if str(MOUNT) in current and 'webdav' in current:
        return
    subprocess.run(['/sbin/mount_webdav', '-S', '-o', 'rdonly', url, str(MOUNT)], check=True)


def main():
    global EPOCH
    EPOCH = access.generation()
    access.require(not access.locked(), 'locked')
    access.audit('export', 'started')
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    mount_local()
    print(json.dumps({'mounted': str(MOUNT), 'guest': GUEST_ROOT, 'read_only': True}), flush=True)
    while not access.locked() and EPOCH == access.generation():
        threading.Event().wait(.25)
    httpd.shutdown()
    httpd.server_close()
    CACHE.clear()


if __name__ == '__main__':
    main()
