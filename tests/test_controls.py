"""Disposable control plane fixtures. Never connect to a VM, a real clipboard, or a service."""
import ast
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from test_boundaries import load

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src/host'))
import access
import dashboard as panel
clip = load('src/guest/workspace-clipboard.py', 'clip')


class Controls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        for obj, name, value in [(access, 'BASE', self.base), (panel.vmctl, 'ROOT', self.base)]:
            change = patch.object(obj, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.config = self.base/'permissions.json'

    def policy(self, **values):
        access.write(self.config, dict(access.DEFAULT, **values))

    def setup_sharing(self):
        self.policy(ssh=True, clipboard='both')
        access.write(self.base/'ssh-access.json', {'keys': [{'label': 'example'}]})
        info = dict(state=1, panel_ready=True, startup_ready=True, control_version=2,
                    network_devices=0, shared_directories=0, socket_devices=1,
                    clipboard_mode='off', lease_live=False)
        for change in [patch.object(panel, 'runtime', return_value=info),
                       patch.object(panel.vmctl, 'request', return_value={'hello': True, 'protocol': 2})]:
            change.start()
            self.addCleanup(change.stop)
        return info

    def test_startup_explicit_independent_and_idempotent(self):
        info = self.setup_sharing()
        for name in ('ssh', 'clipboard'):
            self.assertTrue(panel.perform('startup', name)['skipped'])
            self.assertFalse(access.token(name))
            self.assertTrue(panel.perform('autostart', name+'-on')['ok'])
            self.assertFalse(access.token(name))
        self.assertEqual((self.base/'startup.json').stat().st_mode & 0o777, 0o600)
        self.assertTrue(panel.perform('startup', 'ssh')['ok'])
        key = access.token('ssh')
        self.assertTrue(key)
        self.assertTrue(panel.perform('startup', 'ssh')['ok'])
        self.assertEqual(key, access.token('ssh'))
        reply = panel.perform('startup', 'clipboard')
        self.assertTrue(reply['ok'])
        self.assertEqual(reply['stamp'][2], [access.token('clipboard'), 'both'])
        self.assertTrue(panel.perform('clipboard', 'off')['ok'])
        self.assertIsNone(access.token('clipboard'))
        self.assertTrue(panel.perform('startup', 'clipboard')['ok'])
        self.assertTrue(access.token('clipboard'))
        self.assertFalse(access.token('build'))
        self.assertFalse(panel.perform('startup', 'build')['ok'])
        self.assertFalse(panel.perform('autostart', 'build-on')['ok'])
        self.assertTrue(panel.perform('autostart', 'ssh-off')['ok'])
        self.assertTrue(panel.perform('ssh', 'off')['ok'])
        self.assertTrue(panel.perform('startup', 'ssh')['skipped'])
        self.assertIsNone(access.token('ssh'))
        self.assertTrue(access.token('clipboard'))
        info.update(clipboard_mode='both', attachment_version=1, file_copy_version=1)
        with patch.object(panel, 'guest', side_effect=AssertionError):
            state = panel.perform('sharing')
        self.assertEqual(state['startup'], dict(ssh=False, clipboard=True))
        self.assertIn('文件可双向复制', state['text'])
        self.assertIn('专用网络未连接', state['text'])
        for text in (key, access.token('clipboard'), '构建', '磁盘', '模板', '工具链'):
            self.assertNotIn(text, str(state))

    def test_startup_rechecks_policy_and_ignores_incompatible_guests(self):
        info = self.setup_sharing()
        access.set_startup('clipboard', True)
        access.set_startup('ssh', True)
        for key, invalid in [('startup_ready', False), ('panel_ready', False), ('control_version', 1),
                             ('state', 0), ('network_devices', 1), ('shared_directories', 1),
                             ('socket_devices', 2)]:
            with self.subTest(key=key), patch.dict(info, {key: invalid}):
                self.assertFalse(panel.perform('startup', 'clipboard')['ok'])
                self.assertFalse(panel.perform('startup', 'ssh')['ok'])
                self.assertFalse(access.grants())
        with patch.object(panel.vmctl, 'request', return_value={'hello': True, 'protocol': 1}):
            self.assertFalse(panel.perform('startup', 'clipboard')['ok'])
        self.policy(ssh=False, clipboard='out')
        for name in access.STARTUP:
            self.assertFalse(panel.perform('startup', name)['ok'])
            self.assertFalse(panel.perform('autostart', name+'-on')['ok'])
        self.assertFalse(access.grants())
        self.policy(ssh=True, clipboard='both')
        (self.base/'ssh-access.json').unlink()
        self.assertFalse(panel.perform('startup', 'ssh')['ok'])
        self.assertTrue(panel.perform('startup', 'clipboard')['ok'])
        self.assertIsNone(access.token('ssh'))

    def test_startup_does_not_revive_a_revocation(self):
        self.setup_sharing()
        access.set_startup('ssh', True)
        access.set_startup('clipboard', True)
        with patch.object(panel, 'compatible', side_effect=lambda _: access.set_startup('ssh', False)):
            self.assertFalse(panel.perform('startup', 'ssh')['ok'])
        self.assertFalse(access.grants())
        access.emergency()
        self.assertFalse(panel.perform('startup', 'clipboard')['ok'])
        self.assertFalse(panel.perform('autostart', 'ssh-on')['ok'])
        access.emergency(True)
        self.assertTrue(panel.perform('startup', 'clipboard')['skipped'])
        self.assertFalse(access.grants())
        access.set_startup('ssh', True)
        self.assertEqual(access.startup(), dict(ssh=True, clipboard=False))
        self.assertTrue(panel.perform('startup', 'ssh')['ok'])

    def test_invalid_startup_file_fails_closed_without_blocking_manual_controls(self):
        self.setup_sharing()
        access.set_startup('ssh', True)
        target = self.base/'startup.json'
        original = access.read(target)
        for update in [dict(version=True), dict(ssh=1), dict(clipboard='both'), dict(extra=1)]:
            access.write(target, dict(original, **update))
            self.assertFalse(panel.perform('startup', 'ssh')['ok'])
        access.write(target, original)
        target.chmod(0o644)
        self.assertFalse(panel.perform('startup', 'ssh')['ok'])
        self.assertIsNone(access.token('ssh'))
        self.assertTrue(panel.perform('ssh', 'on')['ok'])
        self.assertTrue(panel.perform('ssh', 'off')['ok'])

    def test_defaults_types_duplicates_ownership_and_links(self):
        self.assertFalse(panel.perform('policy')['ok'])
        self.assertEqual(json.loads((ROOT/'examples/permissions.example.json').read_bytes()), access.DEFAULT)
        self.policy()
        for name, value in [('ssh', True), ('build', True), ('clipboard', 'in')]:
            with self.assertRaises(PermissionError):
                access.change(name, value)
        for update in [dict(version=True), dict(version=1), dict(version=3), dict(ssh=1), dict(clipboard='yes'),
                       dict(tasks=['a', 'a']), dict(tasks=['../bad']), dict(tasks=[False]),
                       dict(unknown=False), dict(tasks=['a; id'])]:
            self.policy(**update)
            with self.assertRaises(PermissionError):
                access.policy()
        self.policy()
        self.config.write_text('{"ssh":true,'+self.config.read_text()[1:])
        with self.assertRaises(PermissionError):
            access.policy()
        self.policy()
        self.config.chmod(0o644)
        with self.assertRaises(PermissionError):
            access.policy()
        self.config.rename(self.base/'real')
        self.config.symlink_to(self.base/'real')
        with self.assertRaises(OSError):
            access.policy()

    def test_lock_revokes_grants_and_cannot_resurrect(self):
        self.policy(ssh=True, clipboard='out')
        with self.assertRaises(PermissionError):
            access.change('clipboard', 'both')
        access.change('clipboard', 'out')
        access.change('ssh', True)
        old = access.token('ssh')
        self.assertTrue(old)
        self.assertTrue(panel.perform('emergency')['ok'])
        self.assertTrue(access.locked())
        self.assertFalse(panel.perform('install')['ok'])
        with self.assertRaises(PermissionError):
            access.change('ssh', True)
        self.assertTrue(panel.perform('restore')['ok'])
        for name in panel.CAPS:
            self.assertFalse(access.token(name))
        access.change('ssh', True)
        self.assertNotEqual(old, access.token('ssh'))
        self.policy()
        self.assertFalse(access.token('ssh'))

    def test_legacy_records_cannot_restore_removed_capabilities(self):
        old = dict(access.LEGACY, ssh=True, clipboard='both', templates=True, cleanup=True,
                   extension=True, tasks=['example'])
        access.write(self.config, old)
        self.assertEqual(access.policy(), dict(version=2, ssh=True, clipboard='both'))
        self.assertEqual(access.read(self.config), old)
        access.write(self.base/'grants.json', dict(build=['1'*32, True], ssh=['2'*32, True]))
        self.assertEqual(access.token('ssh'), '2'*32)
        self.assertFalse(access.token('build'))
        with self.assertRaises(PermissionError):
            access.change('build', True)
        access.change('clipboard', 'both')
        self.assertEqual(set(access.read(self.base/'grants.json')), {'ssh', 'clipboard'})
        for invalid in [dict(tasks=['example', 'example']), dict(tasks=[None]), dict(cleanup=1),
                        dict(tasks=['../abc']), dict(version=2), dict(extra=False)]:
            access.write(self.config, dict(old, **invalid))
            self.assertIsNone(access.token('ssh'))

    def test_retired_actions_cannot_issue_guest_requests(self):
        self.setup_sharing()
        for name in ('build', 'disk', 'tools', 'sandbox', 'preview', 'install', 'undo', 'cleanup', 'packages'):
            self.assertFalse(panel.perform(name, 'on')['ok'])
        panel.vmctl.request.assert_not_called()
        self.assertFalse(access.grants())

    def test_seed_contains_v2_and_no_spice_fallback(self):
        seed = load('tools/build_seed.py', 'seed_test')
        seed.build(self.base)
        boot = self.base/'isolated-vm/seed/bootstrap'
        self.assertFalse((boot/'usr/local/lib/workspace-care.py').exists())
        for name in ('workspace-clipboard.py', 'workspace-ssh-guest.py'):
            self.assertEqual((boot/'usr/local/lib'/name).read_bytes(), (ROOT/'src/guest'/name).read_bytes())
        self.assertNotIn('spice', (boot/'etc/systemd/system/workspace-clipboard-agent.service').read_text())
        native = (ROOT/'src/macos/main.m').read_text()
        self.assertNotIn('VZSpiceAgentPortAttachment', native)
        self.assertIn('cfg.networkDevices=@[]', native)
        self.assertIn('cfg.directorySharingDevices=@[]', native)

    def test_audit_bound_redaction(self):
        access.write(self.base/'audit.json', [[1, 'ssh', 'ok', 'none']]*256 + [[2, 'private', 'ok', 'none']])
        with self.assertRaises(PermissionError):
            access.audit('ssh', 'denied', 'private')
        with patch.object(panel, 'runtime', side_effect=ValueError('sensitive detail')):
            self.assertFalse(panel.perform('network')['ok'])
        self.assertEqual(len(access.history()), 256)
        output = panel.execute('audit')
        self.assertIn('network   failed', output)
        self.assertNotIn('sensitive', output)
        self.assertNotIn('private', output)
        self.assertEqual((self.base/'audit.json').stat().st_mode & 0o777, 0o600)

    def test_paused_gateway_eof_is_unavailable(self):
        # Load the probe alone, without running the Guest script's live network tests.
        path = ROOT/'src/guest/workspace-guest-check.py'
        body = ast.parse(path.read_bytes()).body
        probe = next(n for n in body if isinstance(n, ast.FunctionDef) and n.name == 'rejected')
        sock = MagicMock()
        context = {'socket': sock}
        exec(compile(ast.Module(body=[probe], type_ignores=[]), str(path), 'exec'), context)
        stream = sock.create_connection.return_value.__enter__.return_value.makefile.return_value
        for response, expected in [(b'', None), (b'HTTP/1.1 502 Blocked', True),
                                   (b'HTTP/1.1 200 Connection established', False)]:
            stream.__enter__.return_value.readline.return_value = response
            self.assertIs(context['rejected']('127.0.0.1:80'), expected)

    def test_network_strict_redaction(self):
        info = dict(lease_live=True, network_devices=0, shared_directories=0, socket_devices=1)
        summary = dict(direct=True, host=True, interfaces=True, loopback=True, private=True,
                       exit=True, dns=True, country='SG', fingerprint='a'*64, raw='private')
        current = dict(country='SG', exit_ip_sha256='a'*64)
        with patch.object(panel, 'guest', return_value=summary), patch.object(panel, 'lease', return_value=current):
            result = panel.network(info)
            self.assertEqual(result.count('通过'), 8)
            self.assertNotIn('a'*64, result)
            self.assertNotIn('private', result)
            summary.update(fingerprint='mismatch', dns=1, direct=False)
            self.assertEqual(panel.network(info).count('失败'), 2)
            self.assertIn(panel.UNKNOWN, panel.network(info))
            info.update(network_devices=1)
            self.assertEqual(panel.network(info).count('失败'), 3)

    def test_compatibility_uses_only_versioned_hello(self):
        info = self.setup_sharing()
        request = panel.vmctl.request
        info['control_version'] = 1
        self.assertIn('升级', panel.perform('ssh', 'on')['text'])
        request.assert_not_called()
        info['control_version'] = 2
        for reply in [{}, dict(protocol=1, hello=True), dict(protocol=2, hello=1),
                      dict(protocol=2.0, hello=True), dict(exit_code=0, stdout='{}')]:
            request.return_value = reply
            self.assertFalse(panel.perform('ssh', 'on')['ok'])
            self.assertFalse(panel.perform('clipboard', 'both')['ok'])
            self.assertFalse(access.grants())
        request.reset_mock()
        request.return_value = dict(protocol=2, hello=True)
        self.assertTrue(panel.perform('clipboard', 'both')['ok'])
        request.assert_called_once_with(dict(op='guest', request=dict(protocol=2, hello=True)), 12)
        self.assertTrue(panel.perform('clipboard', 'off')['ok'])
        self.assertFalse(access.grants())

    def test_clipboard_directions_and_detection(self):
        state = clip.Session()
        ticket = 'A'*36
        data = dict(v=2, id=ticket, kind='text', data=base64.b64encode(b'sample').decode())
        for mode in ('off', 'out', 'in', 'both'):
            state.accept(dict(v=2, mode=mode, id=ticket))
            if mode in ('both', 'out'):
                self.assertEqual(state.accept(data), ('text', b'sample'))
            else:
                with self.assertRaises(ValueError):
                    state.accept(data)
            self.assertEqual(bool(state.offer('text', b'other')), mode in ('in', 'both'))
        for secret in [b'Authorization: Bearer sample', b'token=sample', b'-----BEGIN '+'PRIVATE KEY-----'.encode(),
                       b'sk-' + b'x'*24, b'password: test']:
            self.assertEqual(state.offer('text', secret), dict(v=2, id=ticket, blocked=True))
            with self.assertRaises(ValueError):
                state.accept(dict(data, data=base64.b64encode(secret).decode()))
        for field in [dict(v=1), dict(id='stale'), dict(kind='file')]:
            with self.assertRaises(ValueError):
                state.accept(dict(data, **field))
        state.until = 0
        self.assertIsNone(state.offer('text', b'no'))
        with self.assertRaises(ValueError):
            state.accept(data)


if __name__ == '__main__':
    unittest.main()
