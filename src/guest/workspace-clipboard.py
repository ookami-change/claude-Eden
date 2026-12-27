"""Session-scoped clipboard. The host grants directions, never commands or paths."""
import base64
import errno
import hashlib
import json
import os
import re
import runpy
import tempfile
import time
from pathlib import Path

LIMIT = 4*1024*1024
PORT = '/dev/virtio-ports/org.workspacevm.clipboard.v2'
SECRET = re.compile(r'(?i)(?:-----BEGIN [^\n]{0,40}PRIVATE KEY|(?:authorization|cookie|password|passwd|'
                    r'api[_-]?key|token|secret)\s*["\x27]?\s*[:=]|bearer\s+\S+|'
                    r'(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16}|'
                    r'eyJ[\w-]+\.[\w-]+\.[\w-]+|://[^/\s]+:[^/\s]+@)')


# An automatic 4 MiB image is ~5.33 MiB of base64. Foundation can escape
# every slash as two bytes. This is a framing limit, not a payload allowance.
MAX_LINE = 2*((LIMIT+2)//3*4)+4096


class Frames:
    """Incremental framing. Drop a malformed line without closing the Virtio port."""
    def __init__(self, limit=MAX_LINE):
        self.limit = limit
        self.pending = bytearray()
        self.dropping = False

    def reset(self):
        self.pending.clear()
        self.dropping = False

    def feed(self, data):
        offset = 0
        while offset < len(data):
            newline = data.find(b'\n', offset)
            end = len(data) if newline == -1 else newline
            if not self.dropping:
                if len(self.pending)+end-offset > self.limit:
                    self.pending.clear()
                    self.dropping = True
                    yield None
                else:
                    self.pending.extend(data[offset:end])
            if newline < 0:
                break
            if not self.dropping and self.pending:
                line = self.pending
                self.pending = bytearray()
                yield line
            self.dropping = False
            offset = end+1


def read_block(fd):
    # A Virtio console can signal readability and still return zero bytes.
    # A zero-length packet is distinct from a hangup or a device error.
    try:
        return os.read(fd, 65536)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EINTR):
            return None
        raise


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


# Optional v2 capability. Only an explicit host paste can publish a batch.
ATTACH_LIMIT = 32*1024*1024
CHUNK_LIMIT = 512*1024
RUNTIME = Path('/run/workspace-attachments')


class Batch:
    def __init__(self):
        self.reset()

    def reset(self):
        self.key = None
        self.payload = bytearray()
        self.deadline = 0

    def expire(self):
        if time.monotonic() >= self.deadline:
            self.reset()

    def accept(self, state, msg):
        self.expire()
        try:
            return self._accept(state, msg)
        except Exception:
            self.reset()
            raise

    def _accept(self, state, msg):
        key = msg['paste']
        if (type(msg.get('v')) is not int or msg['v'] != 2 or not state.allows('out') or
                msg['id'] != state.ticket or not re.fullmatch('[A-F0-9-]{36}', key)):
            raise ValueError()
        if msg['step'] == 'begin':
            self.reset()
            self.items = msg['items']
            self.kind = msg['kind']
            if (self.kind not in ('png', 'files') or type(self.items) is not list
                    or not 1 <= len(self.items) <= (1 if self.kind == 'png' else 200)):
                raise ValueError()
            self.total = 0
            for item in self.items:
                name, size = item['name'], item['size']
                if (type(name) is not str or not name or name.startswith('.') or '/' in name
                        or '\\' in name or any(ord(c) < 32 or ord(c) == 127 for c in name)
                        or len(name.encode()) > 255 or type(size) is not int or size < 0):
                    raise ValueError()
                self.total += size
            if self.total > ATTACH_LIMIT or not re.fullmatch('[a-f0-9]{64}', msg['sha256']):
                raise ValueError()
            self.digest = msg['sha256']
            self.key = (state.ticket, key)
            self.deadline = time.monotonic()+30
            return
        if self.key != (state.ticket, key):
            raise ValueError()
        if msg['step'] == 'chunk':
            data = base64.b64decode(msg['data'], validate=True)
            if (type(msg['offset']) is not int or msg['offset'] != len(self.payload)
                    or not 0 < len(data) <= CHUNK_LIMIT or len(self.payload)+len(data) > self.total):
                raise ValueError()
            self.payload.extend(data)
            return
        if (msg['step'] != 'end' or len(self.payload) != self.total
                or hashlib.sha256(self.payload).hexdigest() != self.digest):
            raise ValueError()
        if self.kind == 'png' and not self.payload.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError()
        result = self.kind, self.items, self.payload
        self.reset()
        return result


class Attachments:
    """Retain short-lived file URLs long enough for asynchronous browser reads."""
    def __init__(self, directory=RUNTIME):
        self.directory = directory
        self.saved = []

    def expire(self):
        while self.saved and self.saved[0][0] <= time.monotonic():
            self.saved.pop(0)[1].cleanup()

    def encode(self, kind, items, data):
        if kind == 'png':
            return 'image/png', bytes(data)
        self.expire()
        if len(self.saved) >= 12 or sum(row[2] for row in self.saved)+len(data) > 128*1024*1024:
            raise ValueError()
        temp = tempfile.TemporaryDirectory(dir=self.directory)
        try:
            start, urls = 0, []
            for i, item in enumerate(items):
                path = Path(temp.name)/str(i)/item['name']
                path.parent.mkdir(mode=0o700)
                end = start+item['size']
                with path.open('xb') as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(memoryview(data)[start:end])
                start = end
                urls.append(path.as_uri()+'\r\n')
            self.saved.append((time.monotonic()+600, temp, len(data)))
            return 'text/uri-list', ''.join(urls).encode('ascii')
        except Exception:
            temp.cleanup()
            raise


class ClipboardOwner:
    """GTK3's set_with_data is not exposed by PyGObject. Own just one MIME type."""
    def __init__(self):
        import ctypes as c
        ptr = c.c_void_p
        class Target(c.Structure):
            _fields_ = [('target', c.c_char_p), ('flags', c.c_uint), ('info', c.c_uint)]
        lib = c.CDLL('libgtk-3.so.0')
        def bind(name, result, *types):
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = types, result
            return fn
        atom = bind('gdk_atom_intern', ptr, c.c_char_p, c.c_int)
        board = bind('gtk_clipboard_get', ptr, ptr)(atom(b'CLIPBOARD', 0))
        write = bind('gtk_selection_data_set', None, ptr, ptr, c.c_int, c.c_char_p, c.c_int)
        assign = bind('gtk_clipboard_set_with_data', c.c_int, ptr, c.POINTER(Target),
                      c.c_uint, ptr, ptr, ptr)
        @c.CFUNCTYPE(None, ptr, ptr, c.c_uint, ptr)
        def get(_, selection, info, context):
            data = self.data
            if data is not None:
                write(selection, self.target, 8, data, len(data))

        @c.CFUNCTYPE(None, ptr, ptr)
        def clear(_, context):
            self.data = None

        def publish(mime, data):
            target = Target(mime.encode('ascii'), 0, 0)
            if not assign(board, c.byref(target), 1, get, clear, None):
                raise ValueError()
            self.target, self.data = atom(target.target, 0), data

        self.data = None
        self.publish = publish


def main():
    fd = os.open(PORT, os.O_RDWR | os.O_NOCTTY)
    runpy.run_path('/usr/local/bin/workspace-input-bridge')['browser_identity']()
    serve(fd)


def serve(fd, directory=RUNTIME):
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk, GLib
    board = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    state = Session()
    frames = Frames()
    batch = Batch()
    files = Attachments(directory)
    owner = ClipboardOwner()

    def expire():
        files.expire()
        batch.expire()
        if not state.allows('out'):
            batch.reset()
        return True

    last_fault = {}

    def record(reason):
        # Only fixed error classes, rate limited. No payload, path, ticket or exception.
        now = time.monotonic()
        if now-last_fault.get(reason, -60) >= 60:
            last_fault[reason] = now
            print('clipboard transport: '+reason, flush=True)

    def disconnect(reason):
        record(reason)
        state.mode, state.ticket, state.until, state.echo = 'off', None, 0, None
        batch.reset()

    def send(packet):
        data = memoryview(json.dumps(packet).encode()+b'\n')
        try:
            while data:
                count = os.write(fd, data[:65536])
                if count <= 0:
                    raise ConnectionError()
                data = data[count:]
        except OSError:
            disconnect('write failed')

    def changed(*args):
        if not state.allows('in') or owner.data is not None or board.wait_is_uris_available():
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

    fault = GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL
    empty_reads = 0

    def watch():
        GLib.io_add_watch(fd, GLib.IO_IN | fault, read)
        return False  # one-shot timer when rearming

    def read(source, condition):
        nonlocal empty_reads
        try:
            if condition & fault:
                raise ConnectionError()
            chunk = read_block(fd)
        except OSError:
            disconnect('port disconnected')
            frames.reset()
            empty_reads = 0
            GLib.timeout_add(120, watch)
            return False
        if chunk is None:
            return True
        if not chunk:
            # Apple Virtio can interleave empty packets with data from one line.
            # Do not discard the partial frame, sleep per packet, or renew access.
            empty_reads += 1
            record('empty packet')
            if empty_reads > 8:
                GLib.timeout_add(20, watch)
                return False
            return True
        empty_reads = 0
        for line in frames.feed(chunk):
            if line is None:
                disconnect('oversize frame')
                continue
            try:
                packet = json.loads(line)
                if 'paste' in packet:
                    try:
                        result = batch.accept(state, packet)
                        if result is None:
                            continue
                        mime, data = files.encode(*result)
                        if not state.allows('out'):
                            raise ValueError()
                        owner.publish(mime, data)
                        Gdk.Display.get_default().sync()
                        ok = owner.data is not None
                    except Exception:
                        record('attachment rejected')
                        ok = False
                    send(dict(v=2, id=state.ticket, paste=packet['paste'], staged=ok))
                    continue
                payload = state.accept(packet)
                if not payload:
                    if not state.allows('out') or batch.key and batch.key[0] != state.ticket:
                        batch.reset()
                    send(dict(v=2, id=state.ticket, ready=True, attachments=1 if os.access(directory, os.W_OK) else 0))
                    continue
                kind, data = payload
                if kind == 'text':
                    board.set_text(data.decode(), -1)
                else:
                    # Use the same byte-preserving GTK owner as explicit PNG
                    # pastes. No pixbuf decode, re-encode or outbound self-echo.
                    if state.allows('out'):
                        owner.publish('image/png', data)
            except Exception:
                disconnect('invalid frame')
        return True

    GLib.timeout_add_seconds(5, expire)
    board.connect('owner-change', changed)
    watch()
    Gtk.main()


if __name__ == '__main__':
    main()
