"""Private, disposable attachment fixtures. Neither OS clipboard is used."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlparse

from test_boundaries import load

clip = load('src/guest/workspace-clipboard.py', 'paste_test')


class Copy(unittest.TestCase):
    def setUp(self):
        self.state = clip.Session()
        self.msg = dict(v=2, id='A'*36, copy='B'*36, step='arm')
        self.grant = dict(v=2, mode='both', id='A'*36, fileCopy=1)
        self.state.accept(self.grant)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.file = self.folder/'文 #.txt'
        self.file.write_bytes(b'a'*(clip.CHUNK_LIMIT+2))

    def job(self):
        return clip.FileCopy(self.state, self.msg)

    def selection(self, *paths):
        return '\r\n'.join(p.as_uri() for p in paths).encode()+b'\r\n'

    def test_file_lists_chunking_and_one_use(self):
        other = self.folder/'second'/self.file.name
        other.parent.mkdir()
        other.touch()
        raw = self.selection(self.file, other)
        for target, data in [('text/uri-list', raw), (clip.GNOME_FILES, b'copy\n'+raw)]:
            job = self.job()
            begin, first, second, end = list(job.packets(target, data))
            self.assertEqual([x['step'] for x in [begin, first, second, end]], ['begin', 'chunk', 'chunk', 'end'])
            self.assertEqual(begin['items'], [dict(name=self.file.name, size=n) for n in (clip.CHUNK_LIMIT+2, 0)])
            self.assertNotIn(str(self.folder), json.dumps(begin))
            self.assertEqual(second['offset'], clip.CHUNK_LIMIT)
            body = b''.join(base64.b64decode(p['data'], validate=True) for p in [first, second])
            self.assertEqual(body, self.file.read_bytes())
            self.assertEqual(begin['sha256'], hashlib.sha256(body).hexdigest())
            with self.assertRaises(ValueError):
                list(job.packets(target, data))

    def test_legacy_mismatch_revoke_and_expiry(self):
        for grant in [dict(self.grant, mode=m) for m in ('off', 'in', 'out')]+[
                dict(self.grant, fileCopy=True), dict(self.grant, fileCopy=2),
                dict(v=2, mode='both', id='A'*36)]:
            self.state.accept(grant)
            with self.assertRaises(ValueError):
                self.job()
        self.assertTrue(self.state.offer('text', b'token=example')['blocked'])
        self.state.accept(self.grant)
        self.assertEqual(self.state.offer('text', b'token=example')['kind'], 'text')
        self.assertEqual(self.state.accept(dict(v=2, id='A'*36, kind='text',
                         data=base64.b64encode(b'token=example').decode())), ('text', b'token=example'))
        for bad in [dict(id='C'*36), dict(v=1), dict(copy='bad'), dict(step='begin')]:
            with self.assertRaises(ValueError):
                clip.FileCopy(self.state, dict(self.msg, **bad))
        job = self.job()
        job.deadline = 0
        with self.assertRaises(ValueError):
            next(job.packets('text/uri-list', self.selection(self.file)))
        packets = self.job().packets('text/uri-list', self.selection(self.file))
        next(packets)
        self.state.accept(dict(self.grant, id='C'*36))
        with self.assertRaises(ValueError):
            next(packets)

    def test_unsafe_inputs_and_size(self):
        link = self.folder/'link'
        link.symlink_to(self.file)
        parent_link = self.folder/'parent'
        parent_link.symlink_to(self.folder)
        fifo = self.folder/'fifo'
        os.mkfifo(fifo)
        invalid = [self.selection(p) for p in (link, self.folder, parent_link/self.file.name, fifo)]
        invalid += [b'file://remote/a', b'https://example.invalid/a', b'file:///proc/self/status',
                    b'file:///tmp/%2e%2e/test', b'file:///tmp/a%00b', b'file:///tmp/.hidden',
                    b'file:///tmp/invalid%gh', b'file:///tmp/f%0A', self.selection(self.file)*201]
        for data in invalid:
            with self.subTest(data=data[:40]), self.assertRaises((OSError, ValueError)):
                next(self.job().packets('text/uri-list', data))
        with self.assertRaises(ValueError):
            next(self.job().packets(clip.GNOME_FILES, b'cut\n'+self.selection(self.file)))
        with patch.object(clip, 'ATTACH_LIMIT', 10), self.assertRaises(ValueError):
            next(self.job().packets('text/uri-list', self.selection(self.file)))


class Paste(unittest.TestCase):
    def setUp(self):
        self.session = clip.Session()
        self.common = dict(v=2, id='A'*36, paste='B'*36)
        self.session.accept(dict(v=2, id='A'*36, mode='both'))
        self.batch = clip.Batch()
        self.begin = dict(self.common, step='begin', kind='files',
                          items=[dict(name='中 #.txt', size=1), dict(name='中 #.txt', size=2)],
                          sha256=hashlib.sha256(b'abc').hexdigest())
        self.chunk = dict(self.common, step='chunk', offset=0, data=base64.b64encode(b'abc').decode())
        self.end = dict(self.common, step='end')

    def accept(self, msg):
        return self.batch.accept(self.session, msg)

    def reject(self, msg):
        with self.assertRaises(ValueError):
            self.accept(msg)
        self.assertIsNone(self.batch.key)
        self.assertFalse(self.batch.payload)

    def test_receives_only_complete_original_batch(self):
        self.accept(self.begin)
        self.accept(dict(self.chunk, data='YQ=='))
        self.accept(dict(self.chunk, data='YmM=', offset=1))
        with tempfile.TemporaryDirectory() as root:
            store = clip.Attachments(root)
            mime, urls = store.encode(*self.accept(self.end))
            self.assertEqual(mime, 'text/uri-list')
            files = [Path(unquote(urlparse(u).path)) for u in urls.decode().splitlines()]
            self.assertEqual([p.name for p in files], ['中 #.txt']*2)
            self.assertEqual([p.read_bytes() for p in files], [b'a', b'bc'])
            self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in files))
            store.saved[0] = (0, *store.saved[0][1:])
            store.expire()
            self.assertFalse(list(Path(root).iterdir()))
        self.reject(self.end)

    def test_session_revocation_and_invalid_order(self):
        for mode in ('off', 'in'):
            self.session.mode = mode
            self.reject(self.begin)
        self.session.mode = 'out'
        for bad in (dict(self.begin, v=1), dict(self.begin, id='X'*36), dict(self.begin, kind='path')):
            self.reject(bad)
        for bad in (dict(self.chunk, offset=1), dict(self.chunk, data='!!'),
                    dict(self.chunk, paste='C'*36), self.end):
            self.accept(self.begin)
            self.reject(bad)
        self.accept(self.begin)
        self.session.until = 0
        self.reject(self.chunk)

    def test_names_limits_and_digest(self):
        for name in ('', '/tmp/a', '../a', 'a/b', 'a\\b', '.secret', 'a\nfile', '界'*86):
            self.reject(dict(self.begin, items=[dict(name=name, size=1)]))
        for size in [-1, True, 32*1024*1024+1]:
            self.reject(dict(self.begin, items=[dict(name='a', size=size)]))
        self.reject(dict(self.begin, items=[dict(name='a', size=1)]*201))
        self.accept(dict(self.begin, sha256='0'*64))
        self.accept(self.chunk)
        self.reject(self.end)
        self.accept(dict(self.begin, kind='png', items=[dict(name='img.png', size=3)]))
        self.accept(self.chunk)
        self.reject(self.end)
