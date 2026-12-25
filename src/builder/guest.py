#!/usr/bin/python3 -IB
"""Guest client and bounded OpenSSH ProxyCommand. No IP endpoint or shared disk."""
import base64
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import select
import shlex
import subprocess
import sys
import time

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parent.parent/'share/workspace-builder'
ALIAS = 'workspace-builder'
HOST = 'workspace-builder.invalid'


def write(path, data):
    temp = path.with_name('.'+secrets.token_hex(12))
    with temp.open('x') as f:
        f.write(data)
    temp.replace(path)


def pair(public):
    if not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]{68}', public):
        raise ValueError('Bad server key')
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    line = HOST+' '+public+'\n'
    known = ROOT/'known_hosts'
    if known.exists() and known.read_text() != line:
        raise ValueError('Server key changed')
    if not (ROOT/'client').exists():
        subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', ALIAS,
                        '-f', ROOT/'client'], check=True)
    write(known, line)
    write(ROOT/'config', f"""Host {ALIAS}
    HostName {HOST}
    User builder
    IdentityFile "{ROOT}/client"
    IdentitiesOnly yes
    IdentityAgent none
    BatchMode yes
    StrictHostKeyChecking yes
    CheckHostIP no
    UpdateHostKeys no
    UserKnownHostsFile "{known}"
    GlobalKnownHostsFile /dev/null
    ForwardAgent no
    ForwardX11 no
    ClearAllForwardings yes
    ControlMaster no
    ControlPath none
    RequestTTY no
    ConnectTimeout 40
    ProxyCommand /usr/bin/python3 -IB {shlex.quote(str(SCRIPT))} --proxy
""")
    print(' '.join((ROOT/'client.pub').read_text().split()[:2]))


def proxy():
    with (ROOT/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        token = ROOT/'active'
        ticket = secrets.token_hex(12)
        token.unlink(missing_ok=True)
        with (ROOT/'tx').open('wb', buffering=0) as tx, (ROOT/'rx').open('w+b', buffering=0) as rx:
            write(token, ticket)
            try:
                end = time.monotonic()+75
                while time.monotonic() < end:
                    if select.select([0], [], [], .025)[0]:
                        data = os.read(0, 8192)
                        if not data or tx.tell()+len(data) > 65536:
                            return
                        tx.write(data)
                    data = rx.read(8192)
                    if data:
                        sys.stdout.buffer.write(data)
                        sys.stdout.buffer.flush()
                    elif not token.exists():
                        # Drain a final packet written between read and unlink.
                        sys.stdout.buffer.write(rx.read(65536))
                        sys.stdout.buffer.flush()
                        return
            finally:
                for item in (token, ROOT/'tx', ROOT/'rx'):
                    item.unlink(missing_ok=True)


def exchange(ticket, offset, encoded, done):
    token = ROOT/'active'
    if not token.exists():
        return
    current = token.read_text()
    if current != ticket:
        offset = 0
    else:
        if encoded:
            with (ROOT/'rx').open('ab') as out:
                out.write(base64.b64decode(encoded, validate=True))
        if done == '1':
            token.unlink(missing_ok=True)
            return
    with (ROOT/'tx').open('rb') as stream:
        stream.seek(int(offset))
        print(json.dumps([2, current, base64.b64encode(stream.read(8192)).decode()]))


def request(command):
    result = subprocess.run(['/usr/bin/ssh', '-F', ROOT/'config', ALIAS, command],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    return json.loads(result.stdout)


def client(args):
    if args == ['status']:
        reply = request('status')
    elif len(args) == 2 and args[0] == 'build' and re.fullmatch('[a-z][a-z0-9-]{0,39}', args[1]):
        reply = request('build '+args[1])
        job = reply['job']
        end = time.monotonic()+1800
        while reply['state'] == 'building' and time.monotonic() < end:
            time.sleep(5)
            reply = request('status')
            if reply.get('job') != job:
                raise ValueError('Changed job')
    else:
        sys.exit('Usage: workspace-build status | workspace-build build <task>')
    print(json.dumps(reply, sort_keys=True))
    return 0 if reply['state'] == 'success' or args == ['status'] else 1


if __name__ == '__main__':
    os.umask(0o077)
    args = sys.argv[1:]
    if args == ['--proxy']:
        proxy()
    elif len(args) == 5 and args[0] == '--exchange':
        exchange(*args[1:])
    elif len(args) == 2 and args[0] == '--pair':
        pair(args[1])
    else:
        try:
            sys.exit(client(args))
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            sys.exit('No valid build receipt. Check workspace-build status.')
