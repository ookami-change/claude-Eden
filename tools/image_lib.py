"""Read verified Linux archives without executing code or following host symlinks."""
import ctypes
import ctypes.util
import gzip
import io
from pathlib import Path, PurePosixPath
import posixpath
import shutil
import stat
import struct
import subprocess
import tarfile
import zlib


def safe_name(name):
    if name.startswith('/') or '..' in PurePosixPath(name).parts or any(c in name for c in '\n\r\x00'):
        raise ValueError('Unsafe archive member')
    return str(PurePosixPath(name))


class TarRoot:
    def __init__(self, path):
        self.archive = tarfile.open(path, 'r:*')
        self.members = {safe_name(m.name): m for m in self.archive}

    def read(self, name):
        name = posixpath.normpath('/' + name.lstrip('/')).lstrip('/')
        for _ in range(40):
            parts = name.split('/')
            for i in range(len(parts)):
                prefix = '/'.join(parts[:i + 1])
                item = self.members.get(prefix)
                if item and (item.issym() or item.islnk()):
                    target = item.linkname
                    if item.issym() and not target.startswith('/'):
                        target = posixpath.join(posixpath.dirname(prefix), target)
                    name = posixpath.normpath('/' + posixpath.join(target.lstrip('/'), *parts[i + 1:])).lstrip('/')
                    break
            else:
                item = self.members[name]
                if not item.isfile():
                    raise ValueError('Expected a regular Linux file')
                return self.archive.extractfile(item).read()
        raise ValueError('Archive symlink loop')


def elf_dependencies(data):
    if data[:6] != b'\x7fELF\x02\x01':
        raise ValueError('Expected a little-endian ELF64 binary')
    if struct.unpack_from('<H', data, 18)[0] != 183:
        raise ValueError('Expected ARM64 ELF')
    offset = struct.unpack_from('<Q', data, 32)[0]
    size, count = struct.unpack_from('<HH', data, 54)
    segments = [struct.unpack_from('<IIQQQQQQ', data, offset + i * size) for i in range(count)]
    interpreter = next((data[p[2]:p[2] + p[5]].rstrip(b'\0').decode() for p in segments if p[0] == 3), None)
    dynamic = next((p for p in segments if p[0] == 2), None)
    if dynamic is None:
        return [], interpreter
    entries = []
    for position in range(dynamic[2], dynamic[2] + dynamic[5], 16):
        tag, value = struct.unpack_from('<QQ', data, position)
        if tag == 0:
            break
        entries.append((tag, value))
    address = next(v for t, v in entries if t == 5)
    segment = next(p for p in segments if p[0] == 1 and p[3] <= address < p[3] + p[5])
    strings = segment[2] + address - segment[3]
    return [data[strings + v:].split(b'\0', 1)[0].decode() for t, v in entries if t == 1], interpreter


def cpio(files):
    files = dict(files)
    for name in list(files):
        safe_name(name)
        for parent in PurePosixPath(name).parents:
            if str(parent) != '.':
                files.setdefault(str(parent), (stat.S_IFDIR | 0o755, b''))
    result = bytearray()
    ordered = sorted(files, key=lambda p: (not stat.S_ISDIR(files[p][0]), p.count('/'), p))
    for index, name in enumerate(ordered + ['TRAILER!!!'], 1):
        mode, data = files.get(name, (0, b''))
        encoded = name.encode() + b'\0'
        fields = [index, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(encoded), 0]
        result.extend(b'070701' + b''.join(f'{v:08x}'.encode() for v in fields) + encoded)
        result.extend(b'\0' * (-len(result) % 4))
        result.extend(data)
        result.extend(b'\0' * (-len(result) % 4))
    return bytes(result)


def read_cpio(data, start=0):
    files = {}
    pos = start
    while True:
        header = data[pos:pos + 110]
        if header[:6] not in (b'070701', b'070702'):
            raise ValueError('Unsupported initramfs CPIO')
        fields = [int(header[6 + i * 8:14 + i * 8], 16) for i in range(13)]
        mode, length, namesize = fields[1], fields[6], fields[11]
        name = data[pos + 110:pos + 110 + namesize - 1].decode()
        content = (pos + 110 + namesize + 3) & ~3
        end = (content + length + 3) & ~3
        if end > len(data) or namesize < 1:
            raise ValueError('Truncated initramfs')
        if name == 'TRAILER!!!':
            return files, end
        name = safe_name(name)
        if stat.S_ISREG(mode):
            files[name] = (mode, data[content:content + length])
        pos = end


def unpack_initrd(data):
    files = {}
    pos = 0
    while pos < len(data):
        while pos < len(data) and data[pos] == 0:
            pos += 1
        if pos == len(data):
            break
        if data[pos:pos + 6] in (b'070701', b'070702'):
            part, pos = read_cpio(data, pos)
            files.update(part)
            continue
        if data[pos:pos + 2] == b'\x1f\x8b':
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = decoder.decompress(data[pos:]) + decoder.flush()
            pos = len(data) - len(decoder.unused_data)
        elif data[pos:pos + 4] == b'\x28\xb5\x2f\xfd':
            binary = shutil.which('zstd')
            library = ctypes.util.find_library('zstd')
            if not library and shutil.which('brew'):
                prefix = subprocess.check_output(['brew', '--prefix', 'zstd'], text=True).strip()
                library = str(Path(prefix) / 'lib/libzstd.dylib')
            if not binary or not library:
                raise RuntimeError('Install zstd to unpack this initramfs')
            lib = ctypes.CDLL(library)
            lib.ZSTD_findFrameCompressedSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            lib.ZSTD_findFrameCompressedSize.restype = ctypes.c_size_t
            buf = ctypes.create_string_buffer(data[pos:])
            length = lib.ZSTD_findFrameCompressedSize(buf, len(data) - pos)
            if not 0 < length <= len(data) - pos:
                raise ValueError('Invalid zstd frame')
            raw = subprocess.run([binary, '-dc'], input=data[pos:pos + length], capture_output=True, check=True).stdout
            pos += length
        else:
            raise ValueError('Unsupported initrd compression; supply a gzip/zstd vendor initrd')
        part, _ = read_cpio(raw)
        files.update(part)
    return files


def deb_modules(path):
    names = subprocess.check_output(['ar', '-t', str(path)], text=True).splitlines()
    name = next(n for n in names if n.startswith('data.tar'))
    data = subprocess.check_output(['ar', '-p', str(path), name])
    if name.endswith('.zst'):
        data = subprocess.run(['zstd', '-dc'], input=data, capture_output=True, check=True).stdout
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as archive:
        for member in archive:
            name = safe_name(member.name)
            if member.isfile() and name.startswith(('lib/modules/', 'usr/lib/modules/')):
                if name.startswith('lib/'):
                    name = 'usr/' + name
                files[name] = (stat.S_IFREG | member.mode, archive.extractfile(member).read())
    if not files:
        raise ValueError('Kernel module package contained no modules')
    return files


def has_driver(files, driver):
    """A verified kernel can provide a driver as a module or as built-in code."""
    return any(driver in name for name in files) or any(
        line.rsplit(b'/', 1)[-1] == driver.encode()
        for name, (_, data) in files.items() if name.endswith('modules.builtin')
        for line in data.splitlines()
    )
