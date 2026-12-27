"""Session-scoped clipboard. The host grants directions, never commands or paths."""
import base64
import errno
import hashlib
import json
import os
import re
import runpy
import stat
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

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
        self.duplex = False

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
            # Never change an old peer's filtering policy or send it file frames.
            self.duplex = (mode == 'both' and type(packet.get('fileCopy')) is int
                           and packet['fileCopy'] == 1)
            self.until = time.monotonic()+5
            return
        if not self.allows('out') or packet.get('id') != self.ticket:
            raise ValueError()
        data = base64.b64decode(packet['data'], validate=True)
        kind = packet['kind']
        validate(kind, data, self.duplex)
        self.echo = hashlib.sha256(data).digest()
        return kind, data

    def offer(self, kind, data):
        if not self.allows('in') or self.echo == hashlib.sha256(data).digest():
            return
        self.echo = None
        try:
            validate(kind, data, self.duplex)
        except ValueError:
            return dict(v=2, id=self.ticket, blocked=True)
        return dict(v=2, id=self.ticket, kind=kind, data=base64.b64encode(data).decode())


def validate(kind, data, duplex=False):
    if not 0 < len(data) <= LIMIT:
        raise ValueError()
    if kind == 'text':
        text = data.decode()
        if b'\0' in data or (not duplex and SECRET.search(text)):
            raise ValueError()
    elif kind != 'png' or not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError()


# Optional v2 capability. Only an explicit host paste can publish a batch.
ATTACH_LIMIT = 32*1024*1024
CHUNK_LIMIT = 512*1024
RUNTIME = Path('/run/workspace-attachments')
GNOME_FILES = 'x-special/gnome-copied-files'


def local_files(target, raw):
    """Decode an explicit local copy. Neither a URL nor a path crosses the port."""
    if not raw or len(raw) > 1024*1024:
        raise ValueError()
    lines = raw.decode('utf-8').rstrip('\0').splitlines()
    if target == GNOME_FILES:
        if not lines or lines.pop(0) != 'copy':
            raise ValueError()
    elif target != 'text/uri-list':
        raise ValueError()
    paths = []
    for line in lines:
        if not line or line.startswith('#'):
            continue
        if (not line.startswith('file://') or re.search(r'[\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})', line)
                or '?' in line or '#' in line):
            raise ValueError()
        uri = urlsplit(line)
        path = unquote(uri.path, errors='strict')
        parts = path.split('/')
        if (uri.netloc not in ('', 'localhost') or not path.startswith('/')
                or any(not p or p in ('.', '..') for p in parts[1:])
                or parts[1] in ('proc', 'dev', 'sys') or len(parts) > 128
                or parts[-1].startswith('.') or len(parts[-1].encode()) > 255
                or re.search(r'[\x00-\x1f\x7f\\:]', path) or len(paths) >= 200):
            raise ValueError()
        paths.append(Path(path))
    if not paths:
        raise ValueError()
    return paths


def read_regular(path, limit):
    # Resolve each component without following links. Opening a FIFO must never
    # put the clipboard and heartbeat loop to sleep.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    parent = os.open('/', flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            sub = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = sub
        before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or not 0 <= before.st_size <= limit:
            raise ValueError()
        fd = os.open(path.name, flags, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, 'rb') as stream:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError()
        data = stream.read(before.st_size+1)
        after = os.fstat(fd)
        if (len(data) != before.st_size or after.st_size != before.st_size
                or after.st_ctime_ns != before.st_ctime_ns or after.st_mtime_ns != before.st_mtime_ns):
            raise ValueError()
        return data


class FileCopy:
    """One Mac copy gesture, one new Guest selection, one immutable file batch."""
    def __init__(self, state, msg):
        if (not state.duplex or not state.allows('in') or msg.get('id') != state.ticket
                or type(msg.get('v')) is not int or msg['v'] != 2 or msg.get('step') != 'arm'
                or not re.fullmatch('[A-F0-9-]{36}', msg['copy'])):
            raise ValueError()
        self.state = state
        self.common = dict(v=2, id=state.ticket, copy=msg['copy'])
        self.deadline = time.monotonic()+3
        self.used = False

    def current(self):
        return (self.state.duplex and self.state.allows('in') and self.common['id'] == self.state.ticket
                and time.monotonic() < self.deadline)

    def packets(self, target, raw):
        if self.used or not self.current():
            raise ValueError()
        self.used = True
        self.deadline = time.monotonic()+30
        items, payload = [], bytearray()
        for path in local_files(target, raw):
            if not self.current():
                raise ValueError()
            data = read_regular(path, ATTACH_LIMIT-len(payload))
            items.append(dict(name=path.name, size=len(data)))
            payload.extend(data)
        if not self.current():
            raise ValueError()
        yield dict(self.common, step='begin', items=items, sha256=hashlib.sha256(payload).hexdigest())
        for offset in range(0, len(payload), CHUNK_LIMIT):
            if not self.current():
                raise ValueError()
            chunk = payload[offset:offset+CHUNK_LIMIT]
            yield dict(self.common, step='chunk', offset=offset, data=base64.b64encode(chunk).decode())
        if not self.current():
            raise ValueError()
        yield dict(self.common, step='end')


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
    """Serve raw PNG, or the same file selection to browsers and file managers."""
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
            if self.data is not None and info < len(self.formats):
                target, data = self.formats[info]
                write(selection, target, 8, data, len(data))

        @c.CFUNCTYPE(None, ptr, ptr)
        def clear(_, context):
            self.data = None
            self.formats = []

        def publish(mime, data):
            entries = [(mime.encode('ascii'), data)]
            if mime == 'text/uri-list':
                entries.append((GNOME_FILES.encode(), b'copy\n'+b'\n'.join(data.splitlines())))
            targets = (Target*len(entries))(*(Target(name, 0, i) for i, (name, _) in enumerate(entries)))
            if not assign(board, targets, len(entries), get, clear, None):
                raise ValueError()
            self.formats = [(atom(name, 0), raw) for name, raw in entries]
            self.data = data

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
    armed = sending = None
    gnome = Gdk.Atom.intern(GNOME_FILES, False)
    uris = Gdk.Atom.intern('text/uri-list', False)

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
        nonlocal armed, sending
        record(reason)
        armed = sending = None
        state.duplex = False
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

    def part(job, packets):
        # Yield to incoming heartbeats, changes of ownership and revocation
        # between chunks rather than monopolizing the GTK loop for a whole batch.
        nonlocal sending
        if sending is not job or not job.current():
            return False
        try:
            packet = next(packets)
        except (OSError, ValueError):
            packet = dict(job.common, step='abort')
        if sending is job and job.current():
            send(packet)
        if packet['step'] in ('end', 'abort'):
            sending = None
            return False
        return True

    def changed(*args):
        nonlocal armed, sending
        job, armed, sending = armed, None, None
        if not state.allows('in') or owner.data is not None:
            return
        ticket = state.ticket
        target = gnome if board.wait_is_target_available(gnome) else uris if board.wait_is_uris_available() else None
        if target is not None:
            # Never read file contents for a right click, Ctrl+C or an
            # unsolicited clipboard update. Never fall back to sending paths.
            if job is not None and job.current():
                sending = job
                selection = board.wait_for_contents(target)
                raw = selection.get_data() if selection else None
                GLib.idle_add(part, job, job.packets(target.name(), raw))
            return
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
        nonlocal empty_reads, armed, sending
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
                if 'copy' in packet:
                    armed = FileCopy(state, packet)
                    sending = None
                    send(dict(armed.common, step='armed'))
                    continue
                if 'paste' in packet:
                    armed = sending = None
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
                if not state.allows('in'):
                    armed = sending = None
                payload = state.accept(packet)
                if not payload:
                    if not state.allows('out') or batch.key and batch.key[0] != state.ticket:
                        batch.reset()
                    if not state.duplex or any(j and not j.current() for j in (armed, sending)):
                        armed = sending = None
                    reply = dict(v=2, id=state.ticket, ready=True, attachments=1 if os.access(directory, os.W_OK) else 0)
                    if state.duplex:
                        reply['fileCopy'] = 1
                    send(reply)
                    continue
                armed = sending = None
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
