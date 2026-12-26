"""Private, disposable attachment fixtures. Neither OS clipboard is used."""
import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
from urllib.parse import unquote, urlparse

from test_boundaries import load

clip = load('src/guest/workspace-clipboard.py', 'paste_test')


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
