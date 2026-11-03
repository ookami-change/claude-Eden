#!/usr/bin/env python3
"""Explicitly select existing host keys; transfer only public keys and a new capability."""
import argparse
import base64
import json
import os
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--key', action='append', type=Path, required=True, help='One specifically selected existing Ed25519 key')
    args = parser.parse_args()
    import guest
    base = guest.ROOT.parent
    old = json.loads((base / 'ssh-access.json').read_text())
    if old.get('keys'):
        parser.error('An SSH selection already exists; review/update it explicitly rather than overwriting it')
    rows = []
    pubs = []
    for index, key in enumerate(args.key, 1):
        key = key.expanduser().resolve()
        if not key.is_file() or key.stat().st_uid != os.getuid() or key.stat().st_mode & 0o077:
            parser.error('Selected private key must be owned by you, mode 0600 or stricter')
        pub = Path(str(key) + '.pub')
        fields = pub.read_text().split()
        if fields[0] != 'ssh-ed25519':
            parser.error('This reference filter supports Ed25519 only')
        base64.b64decode(fields[1], validate=True)
        pubs.append(' '.join(fields[:2]) + ' Workspace-key-' + str(index) + '\n')
        rows.append({'label': 'Workspace key ' + str(index), 'private_path': str(key), 'public_path': str(pub)})
    token = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory() as temporary:
        p = Path(temporary) / 'capability'
        p.write_text(token + '\n')
        p.chmod(0o600)
        # Guest service is unprivileged; root owns the file, browser group may read it.
        guest.put(p, '/etc/workspace-ssh-token', 0o640)
        guest.run(['/bin/chown', 'root:browser', '/etc/workspace-ssh-token'])
        for index, text in enumerate(pubs, 1):
            p.write_text(text)
            guest.put(p, '/home/browser/.ssh/workspace-key-' + str(index) + '.pub', 0o644)
        config = 'Host *\n    IdentityAgent /run/workspace-ssh/agent.sock\n    IdentitiesOnly yes\n'
        config += ''.join('    IdentityFile ~/.ssh/workspace-key-' + str(i) + '.pub\n' for i in range(1, len(rows) + 1))
        config += '    ForwardAgent no\n    ProxyCommand /usr/bin/python3 /usr/local/bin/workspace-ssh-connect %h %p\n'
        p.write_text(config)
        guest.run(['/usr/bin/test', '!', '-e', '/home/browser/.ssh/config'])
        guest.put(p, '/home/browser/.ssh/config', 0o600)
        guest.run(['/bin/chown', '-R', 'browser:browser', '/home/browser/.ssh'])
    (base / 'ssh-access.json').write_text(json.dumps({'keys': rows, 'bridge_token': token}, indent=2) + '\n')
    (base / 'ssh-access.json').chmod(0o600)
    launch = {'Label': 'org.workspacevm.ssh-agent',
              'ProgramArguments': ['/usr/bin/python3', str(guest.ROOT / 'workspace-ssh-agent.py'), 'run'],
              'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 5,
              'StandardOutPath': str(base / 'ssh-agent.log'), 'StandardErrorPath': str(base / 'ssh-agent.log')}
    target = Path.home() / 'Library/LaunchAgents/org.workspacevm.ssh-agent.plist'
    if target.exists():
        parser.error('LaunchAgent already exists; not replacing it')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(plistlib.dumps(launch))
    target.chmod(0o600)
    subprocess.run(['launchctl', 'bootstrap', 'gui/' + str(os.getuid()), str(target)], check=True)
    guest.run(['/bin/systemctl', 'enable', '--now', 'workspace-ssh-agent.service'])
    print('Selected public keys configured. Sharing remains disabled; enable it explicitly using workspace-ssh-agent.py enable.')


if __name__ == '__main__':
    main()
