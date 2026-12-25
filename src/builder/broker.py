"""Host pulls SSH frames from a single fixed guest program over workspace.maint."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import stat
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from snapshot import check, load, publish
from worker import build
if not (HERE/'access.py').is_file():
    sys.path.insert(0, str(HERE.parent/'host'))
import access

BASE = Path.home()/'Library/Application Support/WorkspaceVM'
ROOT = BASE/'builder'
CONTROL = BASE/'isolated-vm/control.sock'
CLIENT = '/home/browser/.local/bin/workspace-build'
GUEST = ['/usr/bin/setpriv', '--reuid=1000', '--regid=1000', '--clear-groups']


def guest(argv):
    info = CONTROL.lstat()
    check(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
          'Unexpected VM control socket')
    msg = dict(op='guest', request=dict(argv=GUEST+argv, timeout=10, protocol=2, channel="builder"))
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(20)
        sock.connect(str(CONTROL))
        sock.sendall(json.dumps(msg).encode()+b'\n')
        with sock.makefile('rb') as stream:
            raw = stream.read(32769)
    check(len(raw) <= 32768, 'Oversize response')
    reply = json.loads(raw)
    check(reply.get('protocol') == 2 and reply.get('exit_code') == 0, 'Guest call failed')
    return reply['stdout'].strip()


def exchange(ticket, offset, data, done):
    # Idle polls avoid starting an interpreter. The script never evaluates frame data.
    line = guest(['/bin/sh', '-c',
                  'test -s /home/browser/.local/share/workspace-builder/active || exit 0; exec "$@"',
                  'poll', '/usr/bin/python3', '-IB', CLIENT, '--exchange', ticket, str(offset),
                  base64.b64encode(data).decode(), str(int(done))])
    if not line:
        return '', b''
    version, nonce, encoded = json.loads(line)
    check(type(version) is int and version == 2, 'Upgrade Guest builder')
    check(re.fullmatch('[a-f0-9]{24}', nonce) and len(encoded) <= 10924, 'Invalid frame')
    return nonce, base64.b64decode(encoded, validate=True)


def receipt(result, lock):
    """Reconstruct every reply from allowed fields, including after a restart."""
    state = result['state']
    check(state in ('idle', 'building', 'success', 'failed'), 'Invalid state')
    data = dict(state=state)
    if state != 'idle':
        check(re.fullmatch('[a-f0-9]{16}', result['job']), 'Invalid job')
        data['job'] = result['job']
    if state == 'success':
        name = lock['profile']['name']+'-'+lock['commit'][:12]+'.zip'
        check(result['commit'] == lock['commit'] and result['artifact'] == name
              and result['network'] == 'denied' and result['signature'] == 'adhoc-verified'
              and type(result['bytes']) is int and 0 < result['bytes'] <= 2**31
              and re.fullmatch('[0-9a-f]{64}', result['sha256']), 'Invalid artifact')
        data.update({k: result[k] for k in ('commit', 'artifact', 'bytes', 'sha256', 'network', 'signature')})
    return json.dumps(data, sort_keys=True).encode()+b'\n'


class Jobs:
    def __init__(self, root, control):
        self.root, self.control = root, control
        self.key, self.lock = load(root)
        self.task = self.lock['profile']['name']
        self.path = root/('result-'+self.key+'.json')
        self.ticket = access.token('build', self.task)
        self.worker = None
        self.last = float('-inf')
        if self.path.exists():
            previous = json.loads(self.path.read_bytes())
            if previous['state'] == 'building':
                publish(self.path, receipt(dict(state='failed', job=previous['job']), self.lock))
            self.last = time.monotonic()-max(0, time.time()-self.path.stat().st_mtime)

    def active(self):
        return bool(self.ticket and access.token('build', self.task) == self.ticket)

    def execute(self, job):
        try:
            data = receipt(dict(job=job, **build(self.root, self.key, self.lock, self.control, self.active)), self.lock)
            check(self.active(), 'Revoked')
            access.audit('build', 'ok')
        except Exception:
            data = receipt(dict(state='failed', job=job), self.lock)
            access.audit('build', 'failed', 'unavailable' if self.active() else 'cancelled')
        publish(self.path, data)

    def dispatch(self, code):
        if not self.active() or code not in (b'B', b'S'):
            access.audit('build', 'denied', 'policy' if not self.active() else 'invalid')
            raise ValueError('Unsupported request')
        if (code == b'B' and (not self.worker or not self.worker.is_alive())
                and time.monotonic()-self.last >= 60):
            access.audit('build', 'started')
            self.last = time.monotonic()
            job = secrets.token_hex(8)
            publish(self.path, receipt(dict(state='building', job=job), self.lock))
            self.worker = threading.Thread(target=self.execute, args=(job,))
            self.worker.start()
        else:
            access.audit('status', 'ok')
        result = json.loads(self.path.read_bytes()) if self.path.exists() else dict(state='idle')
        return receipt(result, self.lock)


def endpoint(keys, task):
    check(sys.prefix != sys.base_prefix, 'Use the private virtual environment')
    return ['/usr/bin/arch', '-arm64', '/usr/bin/sandbox-exec',
            '-D', 'KEYS='+str(keys), '-D', 'SCRIPT='+str(HERE/'endpoint.py'),
            '-D', 'RUNTIME='+str(Path(sys.base_prefix).resolve()),
            '-D', 'ENV='+str(Path(sys.prefix).resolve()), '-f', HERE/'ssh.sb',
            sys.executable, '-IB', HERE/'endpoint.py', task]


def session(jobs, ticket, incoming):
    client, stream = socket.socketpair()
    api, channel = socket.socketpair()
    keys = jobs.root/'keys'
    with client, stream, api, channel:
        with subprocess.Popen(endpoint(keys, jobs.task), cwd=keys,
                              env={'PATH': '/usr/bin:/bin', 'HOME': '/var/empty'},
                              stdin=stream, stdout=channel, stderr=subprocess.DEVNULL) as proc:
            stream.close()
            channel.close()
            try:
                offset, sent, used, requested = 0, 0, False, False
                client.settimeout(1)
                api.settimeout(1)
                until = time.monotonic()+60
                while time.monotonic() < until and jobs.active():
                    if incoming:
                        offset += len(incoming)
                        check(offset <= 65536, 'Input limit')
                        client.sendall(incoming)
                    ready = select.select([client] if used else [client, api], [], [], .08)[0]
                    if api in ready:
                        used = True
                        code = api.recv(2)
                        if code:
                            requested = True
                            api.sendall(jobs.dispatch(code))
                    data = client.recv(8192) if client in ready else b''
                    done = client in ready and not data
                    sent += len(data)
                    check(sent <= 65536, 'Output limit')
                    if not jobs.active():
                        return
                    new, incoming = exchange(ticket, offset, data, done)
                    if done or new != ticket:
                        return
            finally:
                if not requested:
                    access.audit('session', 'denied', 'invalid')
                if proc.poll() is None:
                    proc.kill()


def main():
    import fcntl
    os.umask(0o077)
    with (ROOT/'service.lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs = Jobs(ROOT, CONTROL)
        while True:
            try:
                if not jobs.active():
                    if not (jobs.worker and jobs.worker.is_alive()):
                        jobs.ticket = access.token('build', jobs.task)
                    if not jobs.active():
                        time.sleep(.5)
                        continue
                ticket, data = exchange('', 0, b'', False)
                if ticket and jobs.active():
                    session(jobs, ticket, data)
                    continue
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                # VM stopped, busy console, stale frame or rejected connection.
                pass
            time.sleep(4)


if __name__ == '__main__':
    main()
