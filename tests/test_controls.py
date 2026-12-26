"""Disposable control plane fixtures. Never connect to a VM, a real clipboard, or a service."""
import ast
import base64
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from test_boundaries import load
from test_builder import Fixture, broker, snapshot
import worker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src/host'))
import access
import dashboard as panel
care = load('src/guest/workspace-care.py', 'care')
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

    def test_defaults_types_duplicates_ownership_and_links(self):
        self.assertIn(panel.MISSING, panel.health())
        self.assertEqual(json.loads((ROOT/'examples/permissions.example.json').read_bytes()), access.DEFAULT)
        self.policy()
        for name, value in [('ssh', True), ('build', True), ('clipboard', 'in')]:
            with self.assertRaises(PermissionError):
                access.change(name, value)
        for update in [dict(version=True), dict(version=2), dict(ssh=1), dict(clipboard='yes'),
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
        self.policy(ssh=True, tasks=['hello'], clipboard='out')
        with self.assertRaises(PermissionError):
            access.change('clipboard', 'both')
        access.change('clipboard', 'out')
        access.change('ssh', True)
        access.change('build', True)
        old = access.token('ssh')
        self.assertTrue(old)
        self.assertFalse(access.token('build', 'other'))
        self.assertTrue(access.token('build', 'hello'))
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

    def test_parent_and_child_both_required(self):
        keys = 'loopback loopback6 private testnet dns_udp udp6 host_socket host_file bind'.split()
        line = json.dumps(dict.fromkeys(keys, 1)).encode()+b'\n'
        self.assertEqual(worker.verify_probes(line*2), dict(parent='passed', child='passed'))
        for bad in (line, line+b'{}', line+json.dumps(dict.fromkeys(keys, 61)).encode()):
            with self.assertRaises(ValueError):
                worker.verify_probes(bad)

    def test_seed_contains_v2_and_no_spice_fallback(self):
        seed = load('tools/build_seed.py', 'seed_test')
        seed.build(self.base)
        boot = self.base/'isolated-vm/seed/bootstrap'
        for name in ('workspace-care.py', 'workspace-clipboard.py', 'workspace-ssh-guest.py'):
            self.assertEqual((boot/'usr/local/lib'/name).read_bytes(), (ROOT/'src/guest'/name).read_bytes())
        self.assertNotIn('spice', (boot/'etc/systemd/system/workspace-clipboard-agent.service').read_text())
        native = (ROOT/'src/macos/main.m').read_text()
        self.assertNotIn('VZSpiceAgentPortAttachment', native)
        self.assertIn('cfg.networkDevices=@[]', native)
        self.assertIn('cfg.directorySharingDevices=@[]', native)

    def test_live_step_revocation_kills_group(self):
        process = MagicMock()
        process.pid = 99999
        process.__enter__.return_value = process
        process.communicate.side_effect = worker.subprocess.TimeoutExpired('sample', .2)
        auth = iter([True, True, False])
        with patch.object(worker.subprocess, 'Popen', return_value=process), patch.object(os, 'killpg') as kill:
            with self.assertRaises(ValueError):
                worker.run_offline(self.base, '', None, 'sample', authorised=lambda: next(auth))
            kill.assert_called_once_with(process.pid, worker.signal.SIGKILL)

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

    def test_health_and_version_refusals(self):
        self.policy(extension=True, templates=True, clipboard='out')
        status = self.base/'extension-status.json'
        access.write(status, dict(version=1, time=int(time.time()), ready=True))
        info = dict(control_version=2, private_input_channel_ready=True, clipboard_mode='off')
        with patch.object(panel, 'runtime', return_value=info), patch.object(panel, 'guest') as request:
            request.side_effect = [dict(care=2), dict(free=2**30)]
            value = panel.health()
            for item in ('服务自报', '匹配 v2', '1024.0 MiB', '就绪'):
                self.assertIn(item, value)
            request.reset_mock()
            info['control_version'] = 1
            self.assertIn('升级', panel.perform('install')['text'])
            request.assert_not_called()
            info['control_version'] = 2
            request.side_effect = [dict(care=1)]
            self.assertFalse(panel.perform('install')['ok'])
            self.assertEqual(request.call_count, 1)
            request.side_effect = [dict(care=2)]
            self.assertTrue(panel.perform('clipboard', 'out')['ok'])
            self.assertTrue(panel.perform('clipboard', 'off')['ok'])
        access.write(status, dict(version=1, time=0, ready=True))
        self.assertEqual(panel.optional(panel.extension), panel.UNKNOWN)
        with patch.object(panel.vmctl, 'request', return_value={'exit_code': 0, 'stdout': '{}'}):
            with self.assertRaises(PermissionError):
                panel.guest(['version'])

    def test_toolchain_detection_never_executes(self):
        binary = self.base/'go'
        binary.touch(mode=0o700)
        (self.base/'VERSION').write_text('go1.24.1\n')
        with patch('subprocess.Popen', side_effect=AssertionError):
            result = panel.tool_versions({'Go': [(self.base, 'go', 'VERSION')], 'Java': []})
            self.assertIn('1.24.1', result['Go'])
            self.assertEqual(result['Java'], '未检测到')
        self.assertFalse(access.token('build'))

    def test_guest_template_transaction(self):
        (self.base/'Workspace').mkdir()
        target = self.base/'Workspace/claude-starter'
        self.assertTrue(care.templates('preview', self.base)['available'])
        self.assertFalse(target.exists())

        def move(a, b):
            if os.path.lexists(b):
                raise FileExistsError()
            a.rename(b)

        with patch.object(care, 'exclusive_move', move if sys.platform != 'linux' else care.exclusive_move):
            care.templates('install', self.base)
            self.assertFalse((target/'.mcp.json').exists())
            self.assertFalse((target/'.claude/settings.json').exists())
            self.assertTrue((target/'.claude/skills/workspace-review/SKILL.md').is_file())
            with self.assertRaises(OSError):
                care.templates('install', self.base)
            path = target/'.mcp.json.example'
            original = path.read_bytes()
            path.write_text('user edit')
            with self.assertRaises(ValueError):
                care.templates('undo', self.base)
            self.assertEqual(path.read_text(), 'user edit')
            path.write_bytes(original)
            care.templates('undo', self.base)
            self.assertFalse(target.exists())
        with patch.object(care, 'exclusive_move', side_effect=OSError):
            with self.assertRaises(OSError):
                care.templates('install', self.base)
        self.assertEqual(list(target.parent.iterdir()), [])

    def test_cleanup_only_exact_idle_preview(self):
        (self.base/'lock').touch()
        old = time.time()-40*86400

        def sample(name):
            p = self.base/name
            p.write_bytes(b'!<arch>\nfixture')
            os.utime(p, (old, old))
            return p

        package = sample('linux_1.0_arm64.deb')
        code = sample('source.py')
        secret = sample('credentials')
        (self.base/'link_1_all.deb').symlink_to(code)
        os.link(secret, self.base/'link2_1_all.deb')
        sample('recent_1_all.deb').touch()
        busy = sample('busy_1_all.deb')

        def simulated_lease(fd):
            if os.fstat(fd).st_ino == busy.stat().st_ino:
                raise BlockingIOError()
            return nullcontext()

        def run(confirmation=None):
            return care.packages(confirmation, self.base, simulated_lease)

        preview = run()
        self.assertTrue(package.exists())
        self.assertEqual(preview['count'], 1)
        self.assertNotIn('linux', json.dumps(preview))
        sample(package.name).write_bytes(b'!<arch>\nchanged')
        with self.assertRaises(ValueError):
            run(preview['digest'])
        sample(package.name)
        (self.base/'.git').touch()
        with self.assertRaises(ValueError):
            run()
        (self.base/'.git').unlink()
        run(run()['digest'])
        self.assertFalse(package.exists())
        self.assertTrue(all(p.exists() for p in (busy, code, secret)))
        self.assertGreater(care.usage(self.base, self.base)['packages'], 0)

    def test_read_only_estimate_never_opens_package_or_confirm(self):
        sample = self.base/'sample_1_all.deb'
        sample.write_bytes(b'!<arch>\ntest')
        os.utime(sample, (1, 1))
        with patch.object(os, 'open', wraps=os.open) as opened:
            estimate = care.packages(folder=self.base, estimate=True)
            self.assertEqual(opened.call_count, 1)
            self.assertEqual(opened.call_args.args[0], self.base)
        self.assertEqual(estimate, dict(estimate=True, count=1, bytes=sample.stat().st_size))
        with self.assertRaises(ValueError):
            care.packages('a'*64, self.base, estimate=True)
        self.policy()
        with patch.object(panel, 'runtime'), patch.object(panel, 'compatible'), \
                patch.object(panel, 'guest', return_value=estimate) as request:
            reply = panel.perform('packages')
            request.assert_called_once_with(panel.CARE+['package-estimate'], 30)
            self.assertNotIn('confirm', reply)
            self.assertIn('只读预览', reply['text'])
            self.assertFalse(panel.perform('cleanup', 'a'*64)['ok'])
            self.assertEqual(request.call_count, 1)
            self.policy(cleanup=True)
            request.return_value = dict(count=1, bytes=100, digest='a'*64)
            self.assertEqual(panel.perform('packages')['confirm'], 'a'*64)
            self.policy(cleanup=False)
            self.assertFalse(panel.perform('cleanup', 'a'*64)['ok'])
            self.assertEqual(request.call_count, 2)
            self.assertTrue(sample.exists())

    def test_builder_guidance_does_not_issue_grant(self):
        self.policy()
        with patch.object(panel.mac_login, 'approved', return_value=True):
            reply = panel.perform('build', 'on')
            self.assertFalse(reply['ok'])
            self.assertIn('受信快照', reply['text'])
            self.assertIn('workspace-mac', reply['text'])
        with patch.object(panel, 'selected', return_value='sample'):
            self.assertIn('任务未获准', panel.perform('build', 'on')['text'])
            self.policy(tasks=['sample'])
            self.assertIn('未检测到离线构建服务', panel.perform('build', 'on')['text'])
        self.assertFalse(access.token('build'))

    @unittest.skipUnless(sys.platform == 'linux', 'Linux file leases')
    def test_linux_open_file(self):
        (self.base/'lock').touch()
        sample = self.base/'libexample_1_all.deb'
        sample.write_bytes(b'!<arch>\ntest')
        os.utime(sample, (1, 1))
        with sample.open('rb'):
            self.assertEqual(care.packages(folder=self.base)['count'], 0)
        self.assertEqual(care.packages(folder=self.base)['count'], 1)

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


class ProjectControls(Fixture):
    def test_select_task_on_host_and_cancel(self):
        first = self.pin()
        self.profile['name'] = 'second'
        self.pin()
        self.assertFalse(broker.Jobs(self.root, None).active())
        self.assertEqual(snapshot.select_project(self.root, 'hello'), first)
        jobs = broker.Jobs(self.root, None)
        self.assertTrue(jobs.active())
        with self.assertRaises(ValueError):
            snapshot.select_project(self.root, '../hello')
        access.emergency()
        access.emergency(True)
        access.change('build', True)
        self.assertFalse(jobs.active())
        with self.assertRaises(ValueError):
            jobs.dispatch(b'B')
        with patch.object(worker.subprocess, 'Popen') as create, self.assertRaises(ValueError):
            worker.run_offline(self.root, '', None, 'unused', authorised=jobs.active)
        create.assert_not_called()

    def test_old_ssh_exchange(self):
        with patch.object(broker, 'guest', return_value=json.dumps(['a'*24, ''])):
            with self.assertRaises(ValueError):
                broker.exchange('', 0, b'', False)


if __name__ == '__main__':
    unittest.main()
