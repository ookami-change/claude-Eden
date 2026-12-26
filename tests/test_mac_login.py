"""Opt-in Mac login. No pairing with a VM, user SSH config changes or external network."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from test_boundaries import ROOT, load
sys.path.insert(0, str(ROOT/'src/host'))
import access
import mac_login
import pair_mac_login


class Login(unittest.TestCase):
    def setUp(self):
        # StrictModes rejects /tmp ancestors, even when the test keys themselves are private.
        real = sys.platform == 'darwin' and os.environ.get('WORKSPACE_SSH_TEST') == '1'
        tmp = tempfile.TemporaryDirectory(dir=ROOT if real else None, prefix='test private ')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.directory = self.base/'isolated-vm'
        self.directory.mkdir()
        override = patch.object(access, 'BASE', self.base)
        override.start()
        self.addCleanup(override.stop)
        access.write(self.base/'permissions.json', dict(access.DEFAULT, ssh=True))
        access.change('ssh', True)
        self.ticket = access.token('ssh')
        self.lease = dict(allowed=True, forwarder_pid=os.getpid(), valid_until_epoch=time.time()+120)
        access.write(self.directory/'bridge-lease.json', self.lease)

    def test_signing_alone_never_allows_login(self):
        self.assertFalse(mac_login.approved())
        self.assertFalse(mac_login.allowed(self.ticket))
        with self.assertRaises(PermissionError):
            mac_login.serve(None, self.ticket)
        with patch.object(mac_login, 'approved', return_value=True):
            self.assertTrue(mac_login.allowed(self.ticket))
            for values in [dict(allowed=False), dict(forwarder_pid=1), dict(valid_until_epoch=1)]:
                access.write(self.directory/'bridge-lease.json', dict(self.lease, **values))
                self.assertFalse(mac_login.allowed(self.ticket))
            access.write(self.directory/'bridge-lease.json', self.lease)
            access.emergency()
            self.assertFalse(mac_login.allowed(self.ticket))
            access.emergency(restore=True)
            access.change('ssh', True)
            self.assertFalse(mac_login.allowed(self.ticket))

    @unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('WORKSPACE_SSH_TEST') == '1',
                         'macOS opt-in, temporary loopback and independent keys')
    def test_private_login(self):
        for name in ('client', 'other'):
            subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'example',
                            '-f', self.base/name], check=True)
        class VM:
            def request(_, data, timeout):
                self.assertEqual(data['request']['protocol'], 2)
                return dict(exit_code=0, protocol=2, stdout=' '.join(
                    (self.base/'client.pub').read_text().split()[:2]))
        old = os.umask(0o077)
        try:
            pair_mac_login.pair(mac_login, VM())
        finally:
            os.umask(old)
        self.assertTrue(mac_login.approved())
        with self.assertRaises(FileExistsError):
            pair_mac_login.pair(mac_login, VM())
        known = self.base/'known'
        known.write_text('workspace-mac.invalid '+(mac_login.root()/'server.pub').read_text())
        gateway = load('src/host/vm-ipv4-proxy.py', 'gateway_test')
        gateway._agent_filter.CONFIG = self.base/'ssh-access.json'
        access.write(gateway._agent_filter.CONFIG, dict(bridge_token='X'*40))
        (self.base/'bridge').write_text('X'*40)
        with gateway.Server(('127.0.0.1', 0), gateway.Gateway) as service:
            port = service.server_address[1]
            gate = patch.object(mac_login, 'GATEWAY', service.server_address)
            gate.start()
            self.addCleanup(gate.stop)
            stop = threading.Event()
            worker = threading.Thread(target=mac_login.listen, args=(stop,), daemon=True)
            worker.start()
            self.addCleanup(worker.join, 2)
            self.addCleanup(stop.set)
            for _ in range(100):
                if mac_login.bridge().is_socket():
                    break
                time.sleep(.01)
            self.assertTrue(mac_login.bridge().is_socket())
            proxy = self.base/'proxy'
            proxy.write_text((ROOT/'src/guest/workspace-mac.py').read_text().replace(
                '/etc/workspace-ssh-token', str(self.base/'bridge')).replace('18791', str(port)))
            thread = threading.Thread(target=service.serve_forever, daemon=True)
            thread.start()
            def run(key):
                cmd = ['/usr/bin/ssh', '-T', '-F', '/dev/null', '-o', 'IdentityAgent=none',
                       '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile="'+str(known)+'"',
                       '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'IdentitiesOnly=yes',
                       '-o', 'BatchMode=yes', '-o', 'ProxyCommand=/usr/bin/python3 -IB "'+str(proxy)+'" --proxy',
                       '-i', self.base/key, '--', 'workspace-mac.invalid', '/usr/bin/id -u']
                return subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            try:
                ok = run('client')
                self.assertEqual(ok.returncode, 0, ok.stderr[-220:])
                self.assertEqual(ok.stdout.strip(), str(os.getuid()))
                self.assertNotEqual(run('other').returncode, 0)
                access.change('ssh', False)
                self.assertNotEqual(run('client').returncode, 0)
                self.assertNotIn('id -u', str(access.history()))
                (mac_login.root()/'authorized_keys').write_text('changed')
                self.assertFalse(mac_login.approved())
            finally:
                service.shutdown()
