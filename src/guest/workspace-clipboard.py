"""Session-scoped clipboard. The host grants directions, never commands or paths."""
import base64
import hashlib
import json
import os
import re
import runpy
import time

LIMIT = 4*1024*1024
PORT = '/dev/virtio-ports/org.workspacevm.clipboard.v2'
SECRET = re.compile(r'(?i)(?:-----BEGIN [^\n]{0,40}PRIVATE KEY|(?:authorization|cookie|password|passwd|'
                    r'api[_-]?key|token|secret)\s*["\x27]?\s*[:=]|bearer\s+\S+|'
                    r'(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16}|'
                    r'eyJ[\w-]+\.[\w-]+\.[\w-]+|://[^/\s]+:[^/\s]+@)')


class Session:
    def __init__(self):
        self.mode = 'off'
        self.ticket = None
        self.until = 0
        self.echo = None

    def allows(self, direction):
        return self.mode in (direction, 'both') and time.monotonic() < self.until

    def accept(self, packet):
        if type(packet.get('v')) is not int or packet['v'] != 2:
            raise ValueError()
        if 'mode' in packet:
            mode = packet['mode']
            if mode not in ('off', 'in', 'out', 'both') or not re.fullmatch('[A-F0-9-]{36}', packet['id']):
                raise ValueError()
            if self.ticket != packet['id']:
                self.echo = None
            self.mode, self.ticket = mode, packet['id']
            self.until = time.monotonic()+5
            return
        if not self.allows('out') or packet.get('id') != self.ticket:
            raise ValueError()
        data = base64.b64decode(packet['data'], validate=True)
        kind = packet['kind']
        validate(kind, data)
        self.echo = hashlib.sha256(data).digest()
        return kind, data

    def offer(self, kind, data):
        if not self.allows('in') or self.echo == hashlib.sha256(data).digest():
            return
        self.echo = None
        try:
            validate(kind, data)
        except ValueError:
            return dict(v=2, id=self.ticket, blocked=True)
        return dict(v=2, id=self.ticket, kind=kind, data=base64.b64encode(data).decode())


def validate(kind, data):
    if not 0 < len(data) <= LIMIT:
        raise ValueError()
    if kind == 'text':
        if b'\0' in data or SECRET.search(data.decode()):
            raise ValueError()
    elif kind != 'png' or not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError()


def main():
    fd = os.open(PORT, os.O_RDWR | os.O_NOCTTY)
    runpy.run_path('/usr/local/bin/workspace-input-bridge')['browser_identity']()
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gdk, Gtk, GLib, GdkPixbuf
    board = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    state = Session()
    pending = bytearray()

    def send(packet):
        data = memoryview(json.dumps(packet).encode()+b'\n')
        while data:
            data = data[os.write(fd, data):]

    def changed(*args):
        if not state.allows('in'):
            return
        ticket = state.ticket
        text = board.wait_for_text()
        if text:
            kind, data = 'text', text.encode()
        else:
            image = board.wait_for_image()
            if not image:
                return
            kind, data = 'png', bytes(image.save_to_bufferv('png', [], [])[1])
        packet = state.offer(kind, data)
        if packet and ticket == state.ticket:
            send(packet)

    def read(*args):
        chunk = os.read(fd, 65536)
        if not chunk or len(pending)+len(chunk) > 6*1024*1024:
            raise SystemExit(1)
        pending.extend(chunk)
        while b'\n' in pending:
            line, _, rest = pending.partition(b'\n')
            pending[:] = rest
            try:
                packet = json.loads(line)
                payload = state.accept(packet)
                if not payload:
                    send(dict(v=2, id=state.ticket, ready=True))
                    continue
                kind, data = payload
                if kind == 'text':
                    board.set_text(data.decode(), -1)
                else:
                    loader = GdkPixbuf.PixbufLoader.new_with_type('png')
                    loader.write(data)
                    loader.close()
                    board.set_image(loader.get_pixbuf())
            except Exception:
                state.mode = 'off'
        return True

    board.connect('owner-change', changed)
    GLib.io_add_watch(fd, GLib.IO_IN, read)
    Gtk.main()


if __name__ == '__main__':
    main()
