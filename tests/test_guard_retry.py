import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch


class GuardRetry(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / 'src/host/vm-guard.py'
        spec = importlib.util.spec_from_file_location('guard', source)
        self.guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.guard)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.guard.ROOT = Path(temp.name)
        (self.guard.ROOT / 'forwarder.pid').write_text('22')
        self.controller = c = Mock()
        c.ExitProbeTimeout = type('ExitProbeTimeout', (RuntimeError,), {})
        c.state.return_value = dict(enabled=True, pid=11)
        c.api.side_effect = [{'mode': 'rule'}, {'proxies': {
            'WORKSPACE-EXIT': {'all': ['fixed-exit'], 'now': 'fixed-exit'}}}]
        c.verify_exit.return_value = {'verified': True}
        self.ok = [Mock(stdout=value, returncode=0) for value in
                   ('11', str(self.guard.ROOT / 'vm-ipv4-proxy.py'), '22')]
        self.timeout = subprocess.TimeoutExpired(['/usr/sbin/lsof'], 5)

    def simulate(self, results, expected_times):
        elapsed = 0
        writes = []

        def save(path, status):
            path.write_text(json.dumps(status))
            writes.append((elapsed, status))
            if len(writes) == len(expected_times):
                self.guard.stop()

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds
            self.assertLess(elapsed, 100)

        self.controller.save.side_effect = save
        with patch.object(subprocess, 'run', side_effect=results), patch('time.sleep', sleep), \
                patch('time.time', side_effect=lambda: elapsed), patch('builtins.print'):
            self.guard.monitor(self.controller)
        self.assertEqual([t for t, _ in writes], expected_times)
        for _, status in writes:
            if not status['allowed']:
                self.assertEqual(status['valid_until_epoch'], 0)
        return [s['allowed'] for _, s in writes]

    def test_transient_timeout_keeps_original_lease_without_writing(self):
        c = self.controller
        c.verify_exit.side_effect = [{}, c.ExitProbeTimeout(), {}]
        with patch.object(self.guard, 'check_local', return_value=(11, 22)) as check:
            self.assertEqual(self.simulate([], [0, 31]), [True, True])
            self.assertEqual(check.call_count, 4)
        self.assertEqual(c.save.call_args_list[0].args[1]['valid_until_epoch'], 75)

    def test_timeouts_never_extend_expiry(self):
        c = self.controller
        c.verify_exit.side_effect = [{}] + [c.ExitProbeTimeout()] * 8
        with patch.object(self.guard, 'check_local', return_value=(11, 22)):
            # Probes at 30, 31, 34, 42, 57 and 72 do not write. Relay expires at 75.
            self.assertEqual(self.simulate([], [0, 87]), [True, False])

    def test_timeout_cannot_grant_initial_access(self):
        c = self.controller
        c.verify_exit.side_effect = [c.ExitProbeTimeout(), c.ExitProbeTimeout(), {}]
        with patch.object(self.guard, 'check_local', return_value=(11, 22)):
            self.assertEqual(self.simulate([], [0, 1, 4]), [False, False, True])

    def test_owner_change_during_timeout_revokes(self):
        c = self.controller
        c.verify_exit.side_effect = [{}, c.ExitProbeTimeout()]
        with patch.object(self.guard, 'check_local', side_effect=[(11, 22), (11, 22), (11, 23)]):
            self.assertEqual(self.simulate([], [0, 30]), [True, False])

    def test_pause_during_timeout_cannot_be_undone(self):
        c = self.controller
        def probe():
            if c.verify_exit.call_count == 1:
                return {}
            (self.guard.ROOT / 'bridge-lease.json').write_text('{"allowed":false}')
            raise c.ExitProbeTimeout()
        c.verify_exit.side_effect = probe
        with patch.object(self.guard, 'check_local', return_value=(11, 22)):
            self.assertEqual(self.simulate([], [0, 30]), [True, False])

    def test_mismatch_after_timeout_closes_immediately(self):
        c = self.controller
        c.verify_exit.side_effect = [{}, c.ExitProbeTimeout(), RuntimeError('exit changed')]
        with patch.object(self.guard, 'check_local', return_value=(11, 22)):
            self.assertEqual(self.simulate([], [0, 31]), [True, False])

    def test_full_recheck_after_both_timeouts(self):
        results = [self.timeout, self.ok[0], subprocess.TimeoutExpired(['/bin/ps'], 5)] + self.ok
        self.assertEqual(self.simulate(results, [0, 1, 3]), [False, False, True])
        self.assertEqual(self.controller.validate_config.call_count, 3)
        self.controller.verify_exit.assert_called_once()

    def test_persistent_timeout_stays_closed(self):
        self.assertEqual(self.simulate([self.timeout] * 4, [0, 1, 3, 33]), [False] * 4)

    def test_owner_mismatch_cancels_fast_retries(self):
        self.assertEqual(self.simulate([self.timeout, Mock(stdout='99', returncode=0)] + self.ok,
                                       [0, 1, 31]), [False, False, True])

    def test_exit_rejected_after_timeout(self):
        self.controller.verify_exit.side_effect = RuntimeError('wrong exit')
        self.assertEqual(self.simulate([self.timeout] + self.ok, [0, 1]), [False, False])

    def test_pause_during_retry_wait(self):
        with patch.object(subprocess, 'run', side_effect=self.timeout), patch('builtins.print'), \
                patch('time.sleep', side_effect=self.guard.stop):
            self.guard.monitor(self.controller)
        self.controller.save.assert_called_once()
        self.assertFalse(self.controller.save.call_args.args[1]['allowed'])
