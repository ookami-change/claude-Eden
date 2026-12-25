"""Opt-in macOS test. No VM, login item, host SSH configuration or TCP listener."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from test_builder import Fixture, broker, snapshot
import manage


@unittest.skipUnless(sys.platform == 'darwin' and os.environ.get('WORKSPACE_BUILDER_TEST') == '1',
                     'macOS, sandbox-exec and private venv required')
class OfflineTest(Fixture):
    def test_ssh_build_and_refusals(self):
        self.developer = Path(subprocess.check_output(['/usr/bin/xcode-select', '-p'], text=True).strip())
        self.pin()
        keys = self.root/'keys'
        fake = self.root/'guest/bin/workspace-build'
        guest = self.root/'guest/share/workspace-builder'

        def console(argv):
            # Replace only the VM boundary, not the SSH endpoint or the build.
            args = [str(x).replace(broker.CLIENT, str(fake)).replace(
                '/home/browser/.local/share/workspace-builder', str(guest)) for x in argv]
            return subprocess.check_output(args, timeout=10, text=True).strip()

        with patch.object(broker, 'guest', console), patch.object(manage, 'guest', console), \
                patch.object(manage, 'KEYS', keys), socket.socket(socket.AF_UNIX) as canary:
            manage.pair()
            address = self.root/'canary'
            canary.bind(str(address))
            canary.listen()
            jobs = broker.Jobs(self.root, address)
            stop = threading.Event()

            def pump():
                while not stop.wait(.05):
                    ticket, incoming = broker.exchange('', 0, b'', False)
                    if ticket:
                        try:
                            broker.session(jobs, ticket, incoming)
                        except (ConnectionResetError, BrokenPipeError, FileNotFoundError):
                            pass

            thread = threading.Thread(target=pump, daemon=True)
            thread.start()
            try:
                ssh = ['/usr/bin/ssh', '-F', guest/'config', '-oConnectTimeout=8']
                def run(*args):
                    return subprocess.run(args, capture_output=True, text=True,
                                          timeout=120, stdin=subprocess.DEVNULL)
                initial = run(*ssh, 'workspace-builder', 'status')
                self.assertEqual(initial.returncode, 0, initial.stderr)
                self.assertEqual(json.loads(initial.stdout), dict(state='idle'))
                for options in [
                        ['workspace-builder', 'build hello; id'],
                        ['workspace-builder', 'build other'],
                        ['workspace-builder'], ['-s', 'workspace-builder', 'sftp'],
                        ['-oClearAllForwardings=no', '-W', '127.0.0.1:1', 'workspace-builder'],
                        ['-oClearAllForwardings=no', '-oExitOnForwardFailure=yes',
                         '-R', '0:localhost:1', 'workspace-builder', 'status']]:
                    result = run(*ssh, *options)
                    self.assertNotEqual(result.returncode, 0, options)
                    self.assertFalse(result.stdout)
                pin = keys/'client.pub'
                original = pin.read_bytes()
                pin.write_bytes((keys/'server.pub').read_bytes())
                self.assertIn('Permission denied', run(*ssh, 'workspace-builder', 'status').stderr)
                pin.write_bytes(original)
                self.assertFalse(jobs.path.exists())
                result = run('/usr/bin/python3', '-IB', fake, 'build', 'hello')
                log = (self.root/'latest.log').read_text() if (self.root/'latest.log').exists() else ''
                self.assertEqual(result.returncode, 0, result.stderr+log[-1000:])
                receipt = json.loads(result.stdout)
                self.assertEqual(receipt['commit'], self.commit)
                self.assertEqual(receipt['signature'], 'adhoc-verified')
                self.assertEqual(receipt['network'], 'denied')
                archive = self.root/'artifacts'/receipt['artifact']
                self.assertEqual(snapshot.digest(archive), receipt['sha256'])
                self.assertEqual(archive.stat().st_size, receipt['bytes'])
                self.assertNotIn(str(self.root), result.stdout)
                for line in log.splitlines()[:2]:
                    self.assertEqual(len(json.loads(line)), 9)
                self.assertEqual(receipt, json.loads(run(*ssh, 'workspace-builder', 'build hello').stdout))
            finally:
                stop.set()
                thread.join(5)
                if jobs.worker:
                    jobs.worker.join(10)
