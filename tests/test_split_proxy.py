"""Exercise listener separation with synthetic, offline fixtures only."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src/host'))
sys.path.insert(0, str(ROOT/'tools'))
import build_panel_upgrade as upgrade
import host_proxy
import split_legacy_proxy as split


class Separation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir='/tmp')
        self.addCleanup(tmp.cleanup)
        self.base = base = Path(tmp.name).resolve()/'sample'
        self.target = base.parent/'stage'
        config = {'mixed-port': 20191, 'allow-lan': False, 'bind-address': '127.0.0.1',
                  'dns': {'listen': '127.0.0.1:20193'}, 'tun': {'enable': False},
                  'external-controller-unix': str(base/'runtime/relay.sock'),
                  'mode': 'rule', 'proxies': [dict(port=20220, name='example')],
                  'rules': ['MATCH,FIXED'], 'proxy-groups': [dict(name='FIXED', proxies=['example'])]}
        scripts = {
            'bin/mihomo': 'sample', 'runtime/config.json': json.dumps(config),
            'sg-core-only.sb': 'sample', 'browser-only.sb': 'localhost:20191',
            'diagnostics.py': "target=('127.0.0.1:20193',20191,True)",
            'isolated-vm/vm-guard.py': "listener='-iTCP:20191'",
            'isolated-vm/vm-ipv4-proxy.py': "with Server(('127.0.0.1', 20192), Gateway):\n    a=(20191,20191,20191)",
            'controller.py': """import subprocess
RUNTIME = BASE / 'runtime'
CONFIG = RUNTIME / 'config.json'
SOCKET = str(RUNTIME / 'relay.sock')
log=BASE/'core.log'
PORT = 20191
policy='localhost:20191'
def ours(pid):
    result=subprocess.run(['/bin/ps', '-p', str(pid)])
    return result.returncode == 0 and str(CORE) in result.stdout and str(CONFIG) in result.stdout
def validate_config():
    return node
"""}
        pins = {}
        for name, text in scripts.items():
            dest = base/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
            dest.chmod(0o600)
            pins[str(dest)] = hashlib.sha256(dest.read_bytes()).hexdigest()
        (base/'isolated-vm/ready.json').write_text(json.dumps(dict(passed=True, component_sha256=pins)))

    def stage(self, port=20211, dns=20213):
        split.stage(self.base, self.target, port, dns, 'org.example.host')

    def test_isolation(self):
        self.stage()
        self.assertFalse((self.base/'runtime/vm-config.json').exists())
        host = json.loads((self.base/'runtime/config.json').read_bytes())
        vm = json.loads((self.target/'runtime/vm-config.json').read_bytes())
        self.assertEqual(vm['mixed-port'], 20211)
        self.assertEqual({k for k in vm if vm[k] != host[k]}, {'mixed-port', 'dns', 'external-controller-unix'})
        self.assertEqual(vm['dns']['listen'], '127.0.0.1:20213')
        self.assertEqual((self.target/'browser-only.sb').read_text(), 'localhost:20211')
        self.assertNotIn('20191', (self.target/'isolated-vm/vm-ipv4-proxy.py').read_text())
        (self.target/'host-sg').rename(self.base/'host-sg')
        port, host_command = host_proxy.checked(self.base)
        self.assertEqual(port, 20191)
        namespace = dict(BASE=self.base, CORE=self.base/'bin/mihomo')
        exec((self.target/'controller.py').read_text(), namespace)
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, ' '.join(host_command))):
            self.assertFalse(namespace['ours'](123))
        vm_command = host_command[:-1]+[str(namespace['CONFIG'])]
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, ' '.join(vm_command))):
            self.assertTrue(namespace['ours'](123))
        (self.base/'sg-core-only.sb').write_text('changed')
        with self.assertRaises(ValueError):
            host_proxy.checked(self.base)

    def test_foreign_listener_and_invalid_config(self):
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '123')), \
                patch.object(subprocess, 'check_output', return_value='other'):
            with self.assertRaises(RuntimeError):
                host_proxy.existing(20191, ['expected'])
        for port in [80, 20191, 20192, 20193, 20213, 20220, True]:
            with self.subTest(port=port), self.assertRaises(ValueError):
                self.stage(port)
        (self.base/'controller.py').write_text('changed')
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.target.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS kqueue')
    def test_wait_for_existing_process(self):
        with subprocess.Popen(['/bin/sleep', '2']) as child:
            with patch.object(host_proxy, 'checked', return_value=(20191, [])), \
                    patch.object(host_proxy, 'existing', return_value=child.pid), \
                    patch.object(host_proxy.os, 'execv') as launch:
                host_proxy.run(self.base)
                launch.assert_not_called()
                self.assertEqual(child.wait(timeout=1), 0)

    def test_distinct_guest_transport(self):
        cfg = dict(directory='SampleVM', input='org.example.input', proxy=20191, gateway=20192,
                   country='JP', file_receiver=False, vm_core=20211)
        self.assertIn('20191', upgrade.render('guest/workspace-ssh-guest.py', cfg))
        self.assertIn('forPort:20191', upgrade.render('macos/main.m', cfg))
        self.assertIn('20211', upgrade.render('host/vm-ipv4-proxy.py', cfg))
        self.assertNotIn('20191', upgrade.render('host/vm-ipv4-proxy.py', cfg))
        with self.assertRaises(ValueError):
            upgrade.validate(dict(cfg, vm_core=20191))
