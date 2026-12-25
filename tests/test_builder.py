"""Tests with disposable Git objects and no external repositories."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/'src/builder'))
import broker
import snapshot


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir='/private/tmp' if sys.platform == 'darwin' else None)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        base = patch.object(broker.access, 'BASE', self.root)
        base.start()
        self.addCleanup(base.stop)
        broker.access.write(self.root/'permissions.json', dict(broker.access.DEFAULT, tasks=['hello']))
        broker.access.change('build', True)
        self.repo = self.root/'repo'
        self.developer = self.root/'Developer'
        (self.developer/'usr/bin').mkdir(parents=True)
        self.profile = json.loads((REPO/'examples/builder/profile.json').read_bytes())
        shutil.copytree(REPO/'examples/builder', self.repo/'examples/builder')
        self.git('init', '-q')
        self.git('add', 'examples')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'Offline fixture')
        self.commit = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.check_output(['/usr/bin/git', '-C', self.repo, *args],
                                       env={'PATH': '/usr/bin:/bin', 'HOME': str(self.root),
                                            'GIT_CONFIG_NOSYSTEM': '1'}, text=True).strip()

    def pin(self):
        return snapshot.prepare(self.root, self.repo, self.commit, self.profile, self.root, self.developer)


class SnapshotTests(Fixture):
    def test_uncommitted_bytes_ignored_and_tampering_blocked(self):
        name = self.profile['recipe']
        (self.repo/name).write_text('unreviewed')
        key = self.pin()
        self.assertEqual((self.root/key/name).read_bytes(), (REPO/name).read_bytes())
        (self.root/key/name).write_text('modified')
        with self.assertRaises(ValueError):
            snapshot.materialize(self.root, key, snapshot.load(self.root)[1], self.root/'sandbox')

    def test_validation(self):
        for value in ('../file', '/bin/bash', 'x/./a', 'x:y', '.git/config', 'out/x', 'X/../f'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                snapshot.validate(dict(self.profile, assets={value: '0'*64}))
        with self.assertRaises(ValueError):
            snapshot.validate(dict(self.profile, name='a;pwd'))
        with self.assertRaises(ValueError):
            snapshot.validate(dict(self.profile, product='../unsafe'))
        with self.assertRaises(ValueError):
            snapshot.prepare(self.root, self.repo, 'HEAD', self.profile, self.root, self.developer)
        self.profile['recipe_sha256'] = '0'*64
        with self.assertRaises(ValueError):
            self.pin()

    def test_dependency_and_link(self):
        self.profile['assets']['dep'] = '0'*64
        dep = self.root/'dep'
        dep.write_bytes(b'cached')
        with self.assertRaises(ValueError):
            self.pin()
        self.profile['assets']['dep'] = snapshot.digest(dep)
        self.assertEqual((self.root/self.pin()/'dep').read_bytes(), b'cached')
        self.profile['files'].append('link')
        (self.repo/'link').symlink_to('examples/builder/hello.c')
        self.git('add', 'link')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'Symlink fixture')
        self.commit = self.git('rev-parse', 'HEAD')
        with self.assertRaises(ValueError):
            self.pin()

    def test_redaction_dedupe_and_restart(self):
        self.pin()
        ready = threading.Event()
        jobs = broker.Jobs(self.root, None)

        def fail(*_):
            ready.wait(2)
            raise ValueError('private details')

        with patch.object(broker, 'build', side_effect=fail) as worker:
            with self.assertRaises(ValueError):
                jobs.dispatch(b'B;id')
            self.assertEqual(json.loads(jobs.dispatch(b'S')), dict(state='idle'))
            first = jobs.dispatch(b'B')
            self.assertEqual(jobs.dispatch(b'B'), first)
            ready.set()
            jobs.worker.join(3)
            result = jobs.dispatch(b'B')
            self.assertEqual(json.loads(result)['state'], 'failed')
            self.assertNotIn(b'private', result)
            self.assertEqual(worker.call_count, 1)
            jobs.path.write_bytes(first)
            recovered = broker.Jobs(self.root, None)
            self.assertEqual(recovered.dispatch(b'S'), result)
            self.assertEqual(recovered.dispatch(b'B'), result)
            self.assertEqual(worker.call_count, 1)

    def test_receipt_allowlist(self):
        self.pin()
        lock = snapshot.load(self.root)[1]
        data = dict(state='success', job='1'*16, artifact='hello-'+self.commit[:12]+'.zip',
                    commit=self.commit, bytes=1, sha256='c'*64, network='denied',
                    signature='adhoc-verified', raw_log='private')
        self.assertNotIn(b'private', broker.receipt(data, lock))
        for k, v in [('commit', 'd'*40), ('bytes', True), ('artifact', '../x'),
                     ('network', 'unknown'), ('job', 'private')]:
            with self.assertRaises(ValueError):
                broker.receipt(dict(data, **{k: v}), lock)
