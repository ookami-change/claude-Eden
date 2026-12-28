"""Exercise private layout staging using only synthetic settings and no running agent."""
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import build_panel_upgrade as upgrade

PROFILE = dict(directory='SampleVM', input='org.example.input', proxy=20191,
               gateway=20192, country='JP', file_receiver=True)


class Upgrade(unittest.TestCase):
    def test_startup_file_is_separate_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            upgrade.stage_startup(base)
            path = base/'startup.json'
            self.assertEqual(set(base.iterdir()), {path})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_bytes()),
                             dict(version=1, generation='initial', ssh=True, clipboard=True))
            path.write_text('previous')
            with self.assertRaises(FileExistsError):
                upgrade.stage_startup(base)
            self.assertEqual(path.read_text(), 'previous')

    def test_reject_unsupported_profiles(self):
        for key, val in [('directory', '../tmp'), ('proxy', True), ('gateway', 20191),
                         ('country', 'jp'), ('input', 'workspace.maint'), ('input', '"'),
                         ('input', 'org.workspacevm.completion.v1'),
                         ('file_receiver', 1), ('extra', 'ignored')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                upgrade.validate({**PROFILE, key: val})

    def test_fixed_endpoints(self):
        main = upgrade.render('macos/main.m', PROFILE)
        self.assertIn('Library/Application Support/SampleVM/isolated-vm', main)
        self.assertIn('@"org.example.input"', main)
        self.assertTrue(main.startswith('#define WORKSPACE_FILE_RECEIVER 1'))
        self.assertNotIn('18791', main)
        self.assertIn('20192', main)
        self.assertIn('20191', upgrade.render('guest/workspace-ssh-guest.py', PROFILE))
        self.assertIn("expected_country = 'JP'", upgrade.render('guest/workspace-guest-check.py', PROFILE))
        self.assertIn('/workspace-panel-check.py', upgrade.render('host/dashboard.py', PROFILE))
        self.assertIn('Library/Application Support/SampleVM', upgrade.render('host/access.py', PROFILE))
        self.assertIn('20192', upgrade.render('host/vm-ipv4-proxy.py', PROFILE))

    def test_old_switch(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            base = Path(tmp)/'Library/Application Support/WorkspaceVM'
            base.mkdir(parents=True)
            config = json.loads((ROOT/'examples/permissions.example.json').read_bytes())
            (base/'permissions.json').write_text(json.dumps(dict(config, ssh=True)))
            (base/'permissions.json').chmod(0o600)
            # An existing dummy listener only answers the identity-count query.
            import socket
            import threading
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(base/'ssh.sock'))
                server.listen()
                server.settimeout(3)
                def respond():
                    for _ in range(2):
                        with server.accept()[0] as conn:
                            if conn.recv(5) == bytes.fromhex('000000010b'):
                                conn.sendall(bytes.fromhex('000000050c00000001'))
                thread = threading.Thread(target=respond, daemon=True)
                thread.start()
                (base/'ssh-access.json').write_text(json.dumps({'keys': [{'label': 'test'}]}))
                def switch(command):
                    return json.loads(subprocess.check_output(
                        [sys.executable, '-IB', ROOT/'src/host/workspace-ssh-agent.py', command],
                        env=dict(os.environ, HOME=tmp), timeout=10))
                self.assertTrue(switch('enable')['enabled'])
                thread.join(4)
                (base/'ssh.sock').unlink()
                self.assertFalse(switch('disable')['enabled'])
