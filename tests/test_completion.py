"""No live app, real clipboard or session bus. Test the same Guest script used by the hook."""
import importlib.util
import json
import os
from pathlib import Path
import select
import shutil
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
    def test_code_stops_only(self):
        config = json.loads((GUEST/'80-workspace-completion.json').read_bytes())
        self.assertEqual(set(config), {'hooks'})
        self.assertEqual(set(config['hooks']), {'Stop'})
        hook, = config['hooks']['Stop'][0]['hooks']
        self.assertEqual(hook['command'], '/usr/bin/python3 -IB /usr/local/lib/workspace-completion.py --stop </dev/null')
        self.assertTrue(hook['async'])
        self.assertLessEqual(hook['timeout'], 3)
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
        result = subprocess.run([sys.executable, '-IB', SCRIPT, '--stop', 'unexpected'],
                                input=b'private session', capture_output=True, timeout=4)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'', b''))

    @unittest.skipUnless(sys.platform == 'linux', 'Isolated Linux session bus')
    def test_desktop(self):
        if not shutil.which('dbus-run-session') or not Path('/usr/bin/python3').exists() or subprocess.run(
                ['/usr/bin/python3', '-IB', '-c', 'from gi.repository import Gio, GLib'],
                capture_output=True).returncode:
            self.skipTest('Needs a Linux desktop with python3-gi and dbus-run-session')
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, XDG_DATA_DIRS=tmp, XDG_RUNTIME_DIR=tmp, HOME=tmp)
            subprocess.run(['dbus-run-session', '--', '/usr/bin/python3', '-IB',
                            Path(__file__).with_name('completion_linux.py'), SCRIPT],
                           timeout=15, check=True, env=env)
