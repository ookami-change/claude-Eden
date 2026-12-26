#!/usr/bin/env python3
"""Explicit pairing for current-account login. Requires an already reviewed Guest and signing bridge."""
import argparse
import base64
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# Both ends generate their own private key. Only public keys cross the existing maintenance channel.
PAIR = """import os,sys,pathlib,subprocess,tempfile,json
from pathlib import Path
os.umask(0o077)
root=Path('/home/browser/.local/share/workspace-mac')
if os.getuid()!=1000 or os.path.lexists(root) or root.parent.resolve()!=root.parent:
    sys.exit('Incompatible client directory')
root.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
with tempfile.TemporaryDirectory(dir=root.parent) as temp:
    p=Path(temp)/'pair'
    p.mkdir(mode=0o700)
    subprocess.run(['/usr/bin/ssh-keygen','-q','-t','ed25519','-N','','-C','workspace-mac','-f',p/'client'],check=True)
    (p/'known_hosts').write_text('workspace-mac.invalid '+sys.argv[1]+chr(10))
    (p/'config').write_text(sys.argv[2])
    p.rename(root)
print(' '.join((root/'client.pub').read_text().split()[:2]))
"""


def public(line):
    if not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]{68}', line):
        raise ValueError('Invalid public key')
    if not base64.b64decode(line.split()[1], validate=True).startswith(b'\0\0\0\x0bssh-ed25519\0\0\0 '):
        raise ValueError('Invalid key type')
    return line


def client_config(account):
    return f"""Host workspace-mac
    HostName workspace-mac.invalid
    User {account}
    IdentityFile /home/browser/.local/share/workspace-mac/client
    IdentityAgent none
    IdentitiesOnly yes
    BatchMode yes
    StrictHostKeyChecking yes
    UserKnownHostsFile /home/browser/.local/share/workspace-mac/known_hosts
    GlobalKnownHostsFile /dev/null
    CheckHostIP no
    UpdateHostKeys no
    ForwardAgent no
    ForwardX11 no
    ClearAllForwardings yes
    ControlMaster no
    ControlPath none
    RequestTTY no
    ConnectTimeout 15
    ProxyCommand /usr/bin/python3 -IB /usr/local/bin/workspace-mac --proxy
"""


def pair(login, vmctl):
    root = login.root()
    if os.path.lexists(root):
        raise FileExistsError('Pairing directory already exists. Refusing to replace it.')
    account = login.user()
    def guest(args):
        argv = ['/usr/bin/setpriv', '--reuid=1000', '--regid=1000', '--clear-groups', *args]
        reply = vmctl.request(dict(op='guest', request=dict(protocol=2, timeout=15, argv=argv)), 35)
        if reply.get('protocol') != 2 or reply.get('exit_code') != 0:
            raise ValueError('Guest check failed. No login granted.')
        return reply['stdout'].strip()

    guest(['/usr/bin/test', '-x', '/usr/local/bin/workspace-mac'])
    guest(['/usr/bin/test', '-r', '/etc/workspace-ssh-token'])
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        stage = Path(tmp)/'pair'
        stage.mkdir(mode=0o700)
        subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'workspace-mac',
                        '-f', stage/'server'], check=True)
        pub = public(' '.join((stage/'server.pub').read_text().split()[:2]))
        key = public(guest(['/usr/bin/python3', '-IB', '-c', PAIR, pub, client_config(account)]))
        (stage/'sshd_config').write_text(login.config())
        authorized = ('restrict '+key+'\n').encode()
        (stage/'authorized_keys').write_bytes(authorized)
        stage.rename(root)
    subprocess.run(['/usr/sbin/sshd', '-t', '-f', root/'sshd_config'], check=True)
    login.access.write(root/'approval.json', dict(version=1, account=account,
                       key_sha256=hashlib.sha256(authorized).hexdigest()))
    if not login.approved():
        (root/'approval.json').unlink()
        raise ValueError('Pairing rejected')


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path,
                        default=Path.home()/'Library/Application Support/WorkspaceVM/isolated-vm')
    args = parser.add_mutually_exclusive_group(required=True)
    args.add_argument('--allow-current-user', action='store_true')
    args.add_argument('--revoke', action='store_true')
    options = parser.parse_args()
    sys.path.insert(0, str(options.runtime.resolve(strict=True)))
    import mac_login
    import vmctl
    if options.runtime != mac_login.access.BASE/'isolated-vm':
        sys.exit('Wrong installation')
    with mac_login.access.mutex('login.lock'):
        if options.revoke:
            (mac_login.root()/'approval.json').unlink(missing_ok=True)
            print('Mac login revoked. Pairing files retained.')
            return
        if not mac_login.access.policy()['ssh'] or mac_login.access.locked():
            sys.exit('SSH permission is unavailable')
        pair(mac_login, vmctl)
        print('Paired for current Mac user. Login requires SSH enabled and a live VM lease.')


if __name__ == '__main__':
    main()
