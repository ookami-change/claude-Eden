"""Desktop task transitions using synthetic indices and isolated pseudo terminals."""
import importlib.util
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
GUEST = ROOT/'src/guest/completion'
SCRIPT = GUEST/'workspace-completion.py'
spec = importlib.util.spec_from_file_location('completion', SCRIPT)
bell = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bell)


class Completion(unittest.TestCase):
    def test_retire_per_message_paths(self):
        self.assertFalse((GUEST/'80-workspace-completion.json').exists())
        self.assertNotIn('org.freedesktop.Notifications', SCRIPT.read_text())
        self.assertNotIn('--stop', SCRIPT.read_text())
        self.assertIn(' --desktop', (GUEST/'workspace-completion.service').read_text())
        rule = (GUEST/'80-workspace-completion.rules').read_text()
        self.assertIn('ATTR{name}=="'+Path(bell.PORT).name+'"', rule)
        self.assertIn('OWNER="browser", MODE="0200"', rule)
        self.assertIn('@"'+Path(bell.PORT).name+'"', (ROOT/'src/macos/main.m').read_text())

    def test_port_gets_only_one_byte(self):
        master, slave = os.openpty()
        try:
            with patch.object(bell, 'PORT', os.ttyname(slave)):
                self.assertTrue(bell.ring())
            self.assertTrue(select.select([master], [], [], 2)[0])
            self.assertEqual(os.read(master, 4096), b'D')
        finally:
            os.close(master)
            os.close(slave)

    def test_missing_busy_and_regular_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)/'not-a-port'
            with patch.object(bell, 'PORT', str(f)):
                self.assertFalse(bell.ring())
                self.assertFalse(f.exists())
                f.write_bytes(b'unchanged')
                self.assertFalse(bell.ring())
                self.assertEqual(f.read_bytes(), b'unchanged')
        with patch.object(bell.os, 'open', side_effect=BlockingIOError):
            self.assertFalse(bell.ring())

    def test_virtio_waits_for_first_writable_event_and_stops(self):
        with patch.object(bell, 'PORT', os.devnull), patch.object(bell.os, 'write') as write, \
                patch.object(bell.select, 'select') as wait:
            write.side_effect = [BlockingIOError(), 1]
            wait.return_value = ([], [1], [])
            self.assertTrue(bell.ring())
            self.assertEqual(write.call_count, 2)
            self.assertEqual(wait.call_count, 1)
            self.assertTrue(0 < wait.call_args.args[-1] <= .25)
            write.side_effect = BlockingIOError()
            wait.return_value = ([], [], [])
            self.assertFalse(bell.ring())
            self.assertEqual(write.call_count, 3)
            wait.return_value = ([], [1], [])
            self.assertFalse(bell.ring())
            self.assertEqual(write.call_count, 11)

    def test_cli_rejects_arbitrary_operands_without_output(self):
        for args in (['--stop'], ['--stop', 'unexpected']):
            result = subprocess.run([sys.executable, '-IB', SCRIPT, *args], input=b'private session',
                                    capture_output=True, timeout=4)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'', b''))


class Transitions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.proc = self.home/'proc'
        (self.proc/'42').mkdir(parents=True)
        (self.proc/'42/comm').write_text('claude')
        uid = '11111111-2222-3333-4444-555555555555'
        self.live = dict(pid=42, hostSessionId='local_'+uid, sessionId=uid, kind='interactive',
                         entrypoint='claude-desktop', status='busy')
        self.job = dict(sessionId='local_'+uid, cliSessionId=uid, isArchived=False, completedTurns=4,
                        lastTurnEdgeAt=1000, latestUserFrameAt=1300, lastFocusedAt=1200,
                        lastAssistantUuid=uid, postTurnSummaryFor=uid,
                        postTurnSummary=dict(summarizes_uuid=uid, status_category='completed'),
                        title='not for the host', cwd='private example')
        self.a = self.home/'.claude/sessions/42.json'
        self.b = self.home/'.config/Claude/claude-code-sessions'/uid/uid/('local_'+uid+'.json')
        self.a.parent.mkdir(parents=True)
        self.b.parent.mkdir(parents=True)
        self.watch = bell.Watch()

    def sample(self, tick):
        self.a.write_text(json.dumps(self.live))
        self.b.write_text(json.dumps(self.job))
        current = dict(bell.rows(self.home, self.proc, 2000+tick*1000))
        self.assertEqual(len(current), 1)
        self.assertNotIn('private', repr(current))
        self.assertNotIn('not for the host', repr(current))
        return self.watch.sample(current, tick)

    def finish(self, category='completed'):
        self.job['completedTurns'] += 1
        self.job['lastTurnEdgeAt'] += 900
        self.job['postTurnSummary']['status_category'] = category
        self.live['status'] = 'idle'

    def test_blue_new_work_only(self):
        self.finish()
        self.assertFalse(self.sample(0))
        self.assertFalse(self.sample(5))
        self.live['status'] = 'busy'
        self.assertFalse(self.sample(6))
        self.finish('review_ready')
        self.assertFalse(self.sample(9))
        self.assertTrue(self.sample(12))
        self.assertFalse(self.sample(20))
        self.assertFalse(self.sample(25))

    def test_busy_messages_and_unsettled_or_automatic_work(self):
        self.assertFalse(self.sample(0))
        self.finish('review_ready')
        self.live['status'] = 'busy'
        for i in range(1, 9):
            self.job['title'] = 'message '+str(i)
            self.assertFalse(self.sample(i))
        self.live['status'] = 'idle'
        self.job['postTurnSummary']['goes_on'] = True
        self.assertFalse(self.sample(9))
        self.assertFalse(self.sample(15))
        self.live['status'] = 'busy'
        self.assertFalse(self.sample(16))
        self.job['postTurnSummary'].pop('goes_on')
        self.finish()
        self.assertFalse(self.sample(17))
        self.live['status'] = 'busy'
        self.assertFalse(self.sample(18))
        self.assertFalse(self.sample(23))
        self.finish()
        self.assertFalse(self.sample(24))
        self.assertTrue(self.sample(27))

    def test_result_written_before_idle(self):
        self.assertFalse(self.sample(0))
        self.finish()
        self.live['status'] = 'busy'
        self.assertFalse(self.sample(1))
        self.live['status'] = 'idle'
        self.assertFalse(self.sample(3))
        self.assertTrue(self.sample(7))

    def test_idle_gap_is_not_completion_even_if_edge_changes(self):
        self.assertFalse(self.sample(0))
        self.live['status'] = 'idle'
        self.job['lastTurnEdgeAt'] = 1900
        self.assertFalse(self.sample(1))
        self.assertFalse(self.sample(6))
        self.job['completedTurns'] += 1
        self.job['postTurnSummaryFor'] = 'previous'
        self.assertFalse(self.sample(7))
        self.assertFalse(self.sample(11))

    def test_concurrent_rows_are_independent(self):
        busy = bell.Row('busy', 5, 1000)
        ready = bell.Row('idle', 6, 2500, 'blue')
        waiting = bell.Row('waiting', 5, 1500)
        self.assertFalse(self.watch.sample({'a': busy, 'b': busy}, 0))
        self.assertFalse(self.watch.sample({'a': ready, 'b': busy}, 2))
        self.assertTrue(self.watch.sample({'a': ready, 'b': busy}, 5))
        self.assertFalse(self.watch.sample({'a': ready, 'b': waiting}, 12))
        self.assertTrue(self.watch.sample({'a': ready, 'b': waiting}, 15))
        self.assertFalse(self.watch.sample({'a': ready, 'b': waiting}, 19))

    def test_yellow_waiting_and_blocked_once_each(self):
        self.assertFalse(self.sample(0))
        self.live['status'] = 'waiting'
        self.assertFalse(self.sample(1))
        self.assertTrue(self.sample(4))
        self.assertFalse(self.sample(9))
        self.finish('blocked')
        self.assertFalse(self.sample(10))
        self.assertFalse(self.sample(14))
        self.live['status'] = 'busy'
        self.assertFalse(self.sample(15))
        self.finish('blocked')
        self.assertFalse(self.sample(16))
        self.assertTrue(self.sample(19))

    def test_reject_stale_or_ambiguous_states(self):
        self.finish()
        for key, val in [('lastTurnCutShort', True), ('lastTurnEdgeAt', 0), ('error', True),
                         ('latestUserFrameAt', 2000), ('lastFocusedAt', 1900),
                         ('isRunning', True), ('hasBackgroundWork', True),
                         ('postTurnSummaryFor', 'earlier'), ('lastAssistantUuid', None),
                         ('postTurnSummary', None)]:
            with self.subTest(key=key):
                self.assertFalse(bell.classify(dict(self.job, **{key: val}), 'idle', 2000).result)
        for diff in [dict(status_category='working'), dict(status_category='failed'),
                     dict(summarizes_uuid='prior'), dict(goes_on=True)]:
            meta = dict(self.job, postTurnSummary=dict(self.job['postTurnSummary'], **diff))
            self.assertFalse(bell.classify(meta, 'idle', 2000).result)
        self.assertFalse(bell.classify(self.job, 'idle', 100000).result)

    def test_no_replay_after_missing_worker_or_index(self):
        self.assertFalse(self.sample(0))
        self.finish()
        self.assertFalse(self.sample(1))
        self.assertFalse(self.watch.sample({}, 2))
        self.assertFalse(self.sample(6))
        self.assertFalse(self.sample(11))
        self.b.write_text('{')
        self.assertFalse(list(bell.rows(self.home, self.proc, 2000)))
        self.b.unlink()
        self.b.symlink_to(self.a)
        self.assertFalse(list(bell.rows(self.home, self.proc, 2000)))

    def test_reject_unrelated_process_archives_and_side_sessions(self):
        self.assertFalse(self.sample(0))
        for diff in [dict(isArchived=True), dict(spawnedFrom={'sideSession': True}),
                     dict(cliSessionId='other'), dict(sessionId='other')]:
            self.b.write_text(json.dumps(dict(self.job, **diff)))
            self.assertFalse(list(bell.rows(self.home, self.proc, 2000)))
        self.b.write_text(json.dumps(self.job))
        for diff in [dict(pid=43), dict(hostSessionId='../'), dict(entrypoint='cli'),
                     dict(kind='background'), dict(status='unrecognized')]:
            self.a.write_text(json.dumps(dict(self.live, **diff)))
            self.assertFalse(list(bell.rows(self.home, self.proc, 2000)))
