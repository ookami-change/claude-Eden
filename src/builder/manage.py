#!/usr/bin/env python3
"""Explicit operator actions. Not installed in the guest or exposed by SSH."""
import argparse
import base64
import fcntl
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from broker import CLIENT, ROOT, guest, access
from snapshot import check, load, prepare, publish, select_project

LABEL = 'org.workspacevm.offline-builder'
DOMAIN = f'gui/{os.getuid()}'
PLIST = Path.home()/'Library/LaunchAgents'/(LABEL+'.plist')
KEYS = ROOT/'keys'
INSTALL = """import base64,os,pathlib,sys,tempfile
os.umask(0o077)
path=pathlib.Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
if path.exists() and b'Guest client and bounded OpenSSH ProxyCommand' not in path.read_bytes():
    sys.exit('Guest command already exists')
with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
    out.write(base64.b64decode(sys.argv[2],validate=True))
os.chmod(out.name,0o700)
os.replace(out.name,path)
os.execv('/usr/bin/python3',['python3','-IB',str(path),'--pair',sys.argv[3]])
"""


def pair():
    KEYS.mkdir(mode=0o700, exist_ok=True)
    if not (KEYS/'server').exists():
        subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', LABEL,
                        '-f', KEYS/'server'], check=True)
    public = ' '.join((KEYS/'server.pub').read_text().split()[:2])
    client = base64.b64encode((HERE/'guest.py').read_bytes()).decode()
    key = guest(['/usr/bin/python3', '-IB', '-c', INSTALL, CLIENT, client, public])
    check(re.fullmatch('ssh-ed25519 [A-Za-z0-9+/]{68}', key), 'Guest key unavailable')
    pin = KEYS/'client.pub'
    check(not pin.exists() or pin.read_text().strip() == key, 'Guest key changed')
    publish(pin, (key+'\n').encode())


def start():
    import paramiko  # fail before loading a broken service
    check(paramiko.__version__ == '5.1.0' and sys.prefix != sys.base_prefix,
          'Use the documented Python environment')
    load(ROOT)
    check(all((KEYS/name).is_file() for name in ['client.pub', 'server']), 'Pair first')
    check((ROOT/'env/bin/python').samefile(sys.executable)
          and Path(sys.prefix).resolve() == (ROOT/'env').resolve(), 'Use the dedicated venv')
    runtime = ROOT/'runtime'
    runtime.mkdir(mode=0o700, exist_ok=True)
    for name in ('broker.py', 'endpoint.py', 'worker.py', 'snapshot.py', 'probe.py', 'offline.sb', 'ssh.sb'):
        publish(runtime/name, (HERE/name).read_bytes())
    publish(runtime/'access.py', (HERE.parent/'host/access.py').read_bytes())
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    cfg = dict(Label=LABEL, ProgramArguments=[sys.executable, '-IB', str(runtime/'broker.py')],
               KeepAlive=True, RunAtLoad=True, Umask=0o077, ThrottleInterval=30,
               StandardErrorPath=str(ROOT/'service.log'))
    publish(PLIST, plistlib.dumps(cfg))
    subprocess.run(['/bin/launchctl', 'bootstrap', DOMAIN, PLIST], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    pin = commands.add_parser('prepare')
    pin.add_argument('--repo', type=Path, required=True)
    pin.add_argument('--profile', type=Path, required=True)
    pin.add_argument('--commit', required=True)
    pin.add_argument('--assets', type=Path)
    pin.add_argument('--developer', type=Path)
    commands.add_parser('select').add_argument('name')
    for cmd in ('self-test', 'pair', 'start', 'stop', 'status'):
        commands.add_parser(cmd)
    args = parser.parse_args()
    os.umask(0o077)
    check(sys.platform == 'darwin' and os.getuid() != 0, 'Run as the signed-in Mac user')
    if args.action == 'self-test':
        from worker import self_test
        developer = subprocess.check_output(['/usr/bin/xcode-select', '-p'], text=True).strip()
        print(json.dumps(self_test(developer)))
        return
    loaded = subprocess.run(['/bin/launchctl', 'print', DOMAIN+'/'+LABEL], capture_output=True).returncode == 0
    if args.action == 'status':
        print('loaded' if loaded else 'stopped')
        print('projects:', *sorted(p.stem for p in (ROOT/'projects').glob('*.json')))
        if (ROOT/'snapshot.json').exists():
            key, data = load(ROOT)
            print(data['profile']['name'], data['commit'])
            result = ROOT/('result-'+key+'.json')
            if result.exists():
                print(result.read_text().strip())
        return
    if args.action == 'stop':
        access.change('build', False)
        if loaded:
            subprocess.run(['/bin/launchctl', 'bootout', DOMAIN+'/'+LABEL], check=True)
        PLIST.unlink(missing_ok=True)
        return
    check(not loaded, 'Stop the service before changing the snapshot or pairing')
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    check(not ROOT.is_symlink() and ROOT.stat().st_uid == os.getuid()
          and not ROOT.stat().st_mode & 0o077, 'Unsafe builder directory')
    with (ROOT/'service.lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action in ('select', 'prepare', 'start'):
            access.change('build', False)
        if args.action == 'select':
            print(select_project(ROOT, args.name))
        elif args.action == 'prepare':
            profile = json.loads(args.profile.read_text(), object_pairs_hook=access.unique)
            check(not profile['assets'] or args.assets, 'Specify the verified asset directory')
            developer = args.developer or Path(subprocess.check_output(
                ['/usr/bin/xcode-select', '-p'], text=True).strip())
            print(prepare(ROOT, args.repo, args.commit, profile, args.assets, developer))
        elif args.action == 'pair':
            pair()
        else:
            # launchd now owns the single-instance lock.
            fcntl.flock(guard, fcntl.LOCK_UN)
            start()


if __name__ == '__main__':
    main()
