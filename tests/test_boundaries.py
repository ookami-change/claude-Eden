import base64
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import socket
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from image_lib import safe_name, TarRoot, cpio, read_cpio, unpack_initrd, has_driver
from check_publication import scan_text


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.c = load('src/host/controller.py', 'controller_test')
        self.value = {'server': '8.8.8.8', 'port': 443, 'sni': 'node.example.invalid',
                      'password': 'unit-test-only', 'certificate_sha256': 'ab' * 32, 'country': 'SG'}

    def test_only_one_exit_no_tun_or_direct(self):
        config = self.c.config_for(self.value, Path('/tmp/workspace-example'))
        self.assertEqual(config['rules'], ['MATCH,WORKSPACE-EXIT'])
        self.assertEqual(config['proxy-groups'][0]['proxies'], ['fixed-exit'])
        self.assertFalse(config['tun']['enable'])
        self.assertFalse(config['allow-lan'])
        self.assertFalse(config['proxies'][0]['skip-cert-verify'])
        self.assertTrue(all('#WORKSPACE-EXIT' in p for p in config['dns']['nameserver']))

    def test_bad_node_inputs(self):
        for patch in [{'server': '127.0.0.1'}, {'server': '10.1.2.3'}, {'server': '::1'},
                      {'server': 'node.example.invalid'}, {'server': '203.0.113.10'},
                      {'port': True}, {'port': 0}, {'country': 'sg'}, {'country': 'anything'},
                      {'sni': 'node\ninvalid'}, {'certificate_sha256': '0' * 64}, {'password': 'REPLACE_ME'},
                      {'extra_fallback': 'DIRECT'}]:
            with self.subTest(patch=patch), self.assertRaises((ValueError, TypeError)):
                self.c.settings({**self.value, **patch})

    def test_policy_has_only_required_socket(self):
        core, gateway = self.c.policies(self.value)
        self.assertIn('(remote udp "*:443")', core)
        self.assertIn('(remote tcp "localhost:18791")', gateway)
        self.assertIn('(deny network-outbound', core)
        self.assertIn('/private/var/run/mDNSResponder', gateway)

    def test_received_wrong_country_is_not_retried(self):
        def result(url, socks=False, retry_transport=False):
            return json.dumps({'country': 'US', 'ip': '8.8.8.8'}) if 'country.is' in url else 'loc=SG\nip=8.8.8.8\n'
        with mock.patch.object(self.c, 'settings', return_value=self.value), mock.patch.object(self.c, 'fetch', side_effect=result) as fetch, mock.patch.object(self.c, 'save') as save:
            with self.assertRaises(self.c.ExitMismatchError):
                self.c.verify_exit()
            self.assertEqual(fetch.call_count, 3)
            save.assert_not_called()

    def test_success_requires_same_ip(self):
        def result(url, socks=False, retry_transport=False):
            return json.dumps({'country': 'SG', 'ip': '8.8.4.4'}) if 'country.is' in url else 'loc=SG\nip=8.8.8.8\n'
        with mock.patch.object(self.c, 'settings', return_value=self.value), mock.patch.object(self.c, 'fetch', side_effect=result), mock.patch.object(self.c, 'save') as save:
            with self.assertRaises(self.c.ExitMismatchError):
                self.c.verify_exit()
            save.assert_not_called()

    def test_partial_timeout_does_not_hide_another_failure(self):
        c = self.c
        for other, pin, expected in [('loc=US', None, c.ExitMismatchError),
                                     ('loc=SG', None, c.ExitProbeTimeout),
                                     ('loc=SG', '8.8.4.4', c.ExitMismatchError),
                                     (ValueError(), None, ValueError)]:
            def probe(url, socks=False, retry_transport=False):
                if 'country.is' in url:
                    return json.dumps(dict(country='SG', ip='8.8.8.8'))
                if not socks:
                    raise c._RequestTimeout()
                if isinstance(other, Exception):
                    raise other
                return other + '\nip=8.8.8.8'
            with mock.patch.object(c, 'fetch', side_effect=probe), self.assertRaises(expected):
                c._probe_address('SG', pin)

    def test_all_probes_match_pin(self):
        def probe(url, socks=False, retry_transport=False):
            if 'country.is' in url:
                return json.dumps(dict(country='SG', ip='8.8.8.8'))
            return 'loc=SG\nip=8.8.8.8'
        with mock.patch.object(self.c, 'fetch', side_effect=probe):
            self.assertEqual(self.c._probe_address('SG', '8.8.8.8'), '8.8.8.8')

    def test_only_pure_timeouts_get_grace(self):
        for errors, transient in [([28, 28], True), ([56, 28], False), ([28, 60], False)]:
            with mock.patch.object(self.c.subprocess, 'run', side_effect=[
                    mock.Mock(returncode=n) for n in errors]), self.assertRaises(RuntimeError) as raised:
                self.c.fetch('https://example.invalid', retry_transport=True)
            self.assertEqual(isinstance(raised.exception, self.c._RequestTimeout), transient)

    def test_probe_pins_public_ipv4_through_same_proxy(self):
        for socks, flag in [(True, '--socks5-hostname'), (False, '--proxy')]:
            dns = json.dumps({'Status': 0, 'Answer': [{'type': 1, 'data': '8.8.8.8'}]})
            with mock.patch.object(self.c.subprocess, 'run', side_effect=[
                    mock.Mock(returncode=0, stdout=dns), mock.Mock(returncode=0, stdout='ok')]) as run:
                self.assertEqual(self.c.fetch('https://api.country.is/', socks), 'ok')
                first, second = [call.args[0] for call in run.call_args_list]
                for cmd in (first, second):
                    self.assertIn(flag, cmd)
                    self.assertIn('-q', cmd)
                    self.assertNotIn('--insecure', cmd)
                self.assertEqual(first[-1], 'https://1.1.1.1/dns-query?name=api.country.is&type=A')
                self.assertEqual(second[second.index('--connect-to')+1], 'api.country.is:443:8.8.8.8:443')
                self.assertEqual(second[-1], 'https://api.country.is/')

    def test_probe_never_falls_back_to_hostname(self):
        for kind, value in [(28, '::1'), (1, '127.0.0.1'), (1, '169.254.169.254'), (1, '224.0.0.1')]:
            dns = json.dumps({'Status': 0, 'Answer': [{'type': kind, 'data': value}]})
            with mock.patch.object(self.c.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=dns)) as run:
                with self.assertRaises(RuntimeError):
                    self.c.fetch('https://www.cloudflare.com/cdn-cgi/trace')
                run.assert_called_once()

    def test_legacy_upgrade_preserves_exit_checks(self):
        from tools.upgrade_exit_probe import upgrade
        source = (ROOT / 'src/host/controller.py').read_text()
        legacy = 'def fetch(url): pass\n\ndef verify_exit(): raise RuntimeError("pin")\n'
        updated = upgrade(legacy, source)
        self.assertTrue(updated.endswith(legacy[legacy.index('def verify_exit'):]))
        self.assertEqual(upgrade(updated, source), updated)

    def test_retry_transport_but_not_tls_failure(self):
        for error, count in [(28, 2), (60, 1), (22, 1)]:
            with self.subTest(error=error), mock.patch.object(self.c.subprocess, 'run', return_value=mock.Mock(returncode=error, stdout='')) as run:
                with self.assertRaises(RuntimeError):
                    self.c.fetch('https://example.invalid', retry_transport=True)
                self.assertEqual(run.call_count, count)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.g = load('src/host/vm-ipv4-proxy.py', 'gateway_test')

    def test_rejects_local_and_ipv6_without_connecting(self):
        with mock.patch.object(self.g.socket, 'create_connection') as connect:
            for address in ['127.0.0.1', '10.0.0.1', '192.168.1.1', '169.254.169.254', '::1', '2606:4700:4700::1111', '192.0.2.1']:
                with self.subTest(address=address), self.assertRaises(ValueError):
                    self.g.upstream(address, 443)
            connect.assert_not_called()

    def test_dns_private_answers_fail_closed(self):
        conn = mock.Mock()
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b'{"Status":0,"Answer":[{"type":1,"data":"127.0.0.1"}]}'
        with mock.patch.object(self.g.http.client, 'HTTPSConnection', return_value=conn):
            with self.assertRaises(ValueError):
                self.g.ipv4('private.example.invalid')
            conn.set_tunnel.assert_called_once_with('1.1.1.1', 443)

    def test_udp_and_ipv6_socks_are_rejected(self):
        class MemorySocket:
            def __init__(self, incoming):
                self.data = io.BytesIO(incoming)
                self.sent = bytearray()
            def settimeout(self, _): pass
            def recv(self, n): return self.data.read(n)
            def sendall(self, data): self.sent.extend(data)
        for payload, status in [(b'\x05\x01\x00\x05\x03\x00\x01', 7), (b'\x05\x01\x00\x05\x01\x00\x04', 8)]:
            sock = MemorySocket(payload)
            with mock.patch.object(self.g, 'upstream') as upstream:
                self.g.Gateway(sock, ('127.0.0.1', 0), None)
                self.assertEqual(sock.sent[3], status)
                upstream.assert_not_called()


class SSHTests(unittest.TestCase):
    def test_filter_selection_and_capability(self):
        f = load('src/host/workspace-ssh-filter.py', 'ssh_filter_test')
        with tempfile.TemporaryDirectory() as temporary:
            p = Path(temporary)
            key = b'public-test-key'
            pub = p / 'key.pub'
            pub.write_text('ssh-ed25519 ' + base64.b64encode(key).decode() + ' identity@example.invalid\n')
            f.CONFIG = p / 'config.json'
            base_patch = mock.patch.object(f.access, 'BASE', p)
            base_patch.start()
            self.addCleanup(base_patch.stop)
            f.access.write(p/'permissions.json', dict(f.access.DEFAULT, ssh=True))
            f.CONFIG.write_text(json.dumps({'bridge_token': 'test-capability-' * 4, 'keys': [{'public_path': str(pub)}]}))
            f.access.change('ssh', True)
            f.exchange = lambda body: b'\x0c' + struct.pack('!I', 1) + f.string(key) + f.string(b'private-comment') if body == b'\x0b' else b'\x0e' + f.string(b'signature')
            self.assertNotIn(b'private-comment', f.process(b'\x0b'))
            self.assertIn(b'Workspace key 1', f.process(b'\x0b'))
            def sign(k=key, flags=0, tail=b''):
                return f.process(b'\x0d' + f.string(k) + f.string(b'challenge') + struct.pack('!I', flags) + tail)
            self.assertTrue(sign().startswith(b'\x0e'))
            self.assertEqual(sign(b'other'), b'\x05')
            self.assertEqual(sign(flags=1), b'\x05')
            self.assertEqual(sign(tail=b'x'), b'\x05')
            for op in range(17, 28):
                self.assertEqual(f.process(bytes([op]) + b'payload'), b'\x05')
            for headers in [[], ['X-Workspace-Agent-Token: wrong'], ['X-Workspace-Agent-Token: ' + 'test-capability-' * 4] * 2]:
                with self.assertRaises(PermissionError):
                    f.authorize_http(['CONNECT workspace-agent.invalid:22 HTTP/1.1', 'X-Workspace-Protocol: 2'] + headers)
            token = 'X-Workspace-Agent-Token: ' + 'test-capability-' * 4
            with self.assertRaises(PermissionError):
                f.authorize_http(['CONNECT', token])
            ticket = f.authorize_http(['CONNECT', 'X-Workspace-Protocol: 2', token])
            self.assertTrue(ticket)
            f.access.change('ssh', True)
            with self.assertRaises(PermissionError):
                f.process(b'\x0b', ticket)
            f.access.change('ssh', False)
            with self.assertRaises(PermissionError):
                f.process(b'\x0b')


class IntegrityTests(unittest.TestCase):
    def test_changed_component_is_not_an_account_failure(self):
        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(Path, 'home', return_value=Path(temporary)):
            base = Path(temporary) / 'Library/Application Support/WorkspaceVM'
            root = base / 'isolated-vm'
            root.mkdir(parents=True)
            (base / 'controller.py').write_bytes((ROOT / 'src/host/controller.py').read_bytes())
            (root / 'vmctl.py').write_bytes((ROOT / 'src/host/vmctl.py').read_bytes())
            m = load('src/host/vm-manager.py', 'manager_test')
            self.assertFalse(m.readiness())
            component = root / 'component.py'
            component.write_text('reviewed')
            record = {'passed': True, 'account_acceptance': False,
                      'component_sha256': {str(component): hashlib.sha256(component.read_bytes()).hexdigest()}}
            (root / 'ready.json').write_text(json.dumps(record))
            self.assertTrue(m.readiness())
            component.write_text('changed')
            self.assertFalse(m.readiness())
            self.assertEqual(m.integrity()['changed'], ['component.py'])
            with self.assertRaisesRegex(RuntimeError, 'Components changed'):
                m.require_ready()


class ImageAndPublicationTests(unittest.TestCase):
    def test_required_driver_can_be_builtin(self):
        builtin = {'usr/lib/modules/example/modules.builtin': (0o644, b'kernel/drivers/input/misc/uinput.ko\n')}
        self.assertTrue(has_driver(builtin, 'uinput.ko'))
        self.assertFalse(has_driver(builtin, 'vmw_vsock_virtio_transport.ko'))
        self.assertTrue(has_driver({'usr/lib/modules/example/kernel/net/vmw_vsock/vmw_vsock_virtio_transport.ko.zst': (0o644, b'fixture')}, 'vmw_vsock_virtio_transport.ko'))

    def test_cpio_roundtrip_and_unsafe_names(self):
        import stat
        files = {'init': (stat.S_IFREG | 0o755, b'example-init')}
        archive = cpio(files)
        self.assertEqual(read_cpio(archive)[0]['init'], files['init'])
        import gzip
        self.assertEqual(unpack_initrd(gzip.compress(archive))['init'], files['init'])
        for path in ['../escape', '/etc/passwd', 'bad\nname']:
            with self.assertRaises(ValueError): safe_name(path)

    def test_linux_symlinks_do_not_read_host_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'root.tar'
            with tarfile.open(path, 'w') as tar:
                link = tarfile.TarInfo('lib'); link.type = tarfile.SYMTYPE; link.linkname = '/usr/lib'; tar.addfile(link)
                file = tarfile.TarInfo('usr/lib/example'); file.size = 5; tar.addfile(file, io.BytesIO(b'guest'))
            root = TarRoot(path)
            self.assertEqual(root.read('/lib/example'), b'guest')
            root.archive.close()

    def test_publication_scanner_redacts_values(self):
        value = '/Users/' + 'someone-private/project/file.py'
        findings = scan_text('example.txt', value.encode())
        self.assertEqual(findings[0]['rule'], 'personal_home_path')
        self.assertNotIn(value, json.dumps(findings))
        self.assertTrue(scan_text('backup.raw', b'data'))
        self.assertFalse(scan_text('example.txt', b'/home/browser/Workspace'))
        self.assertFalse(scan_text('src/macos/AppIcon.png', b'\x89PNG'))
        self.assertTrue(scan_text('notes/screenshot.png', b'\x89PNG'))
        policy = json.loads((ROOT / 'src/guest/policies/chrome.json').read_text())
        self.assertEqual(policy['ExtensionSettings']['*']['installation_mode'], 'blocked')
        extension = policy['ExtensionSettings']['fcoeoabgfenejglbffodgkkbkcdhcgfn']
        self.assertEqual(extension['installation_mode'], 'force_installed')
        self.assertEqual(extension['update_url'], 'https://clients2.google.com/service/update2/crx')
        published = [(ROOT / name).read_text() for name in [
            'src/guest/setup.sh', 'src/guest/bin/workspace-1password', 'src/guest/install-1password.py']]
        combined = '\n'.join(published)
        self.assertIn('\n  curl ca-certificates gnupg openssh-client git ', published[0])
        self.assertIn('xfce4-terminal --title=终端', published[0])
        self.assertIn('# workspace fixed proxy', published[0])
        self.assertIn('3FEF9748469ADBE15DA7CA80AC2D62742012EA22', published[2])
        self.assertNotIn('/Users/', combined)
        self.assertNotIn('17891', combined)


if __name__ == '__main__':
    unittest.main()
