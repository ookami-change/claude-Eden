#!/usr/bin/env python3
"""Start, pause and inspect only the dedicated Workspace environment."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import time

BASE = Path.home() / 'Library/Application Support/WorkspaceVM'
ROOT = BASE / 'isolated-vm'
APP = Path.home() / 'Applications/Workspace VM.app'


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


controller = module('workspace_controller', BASE / 'controller.py')
vmctl = module('workspace_control', ROOT / 'vmctl.py')


def integrity():
    try:
        record = json.loads((ROOT / 'ready.json').read_text())
        hashes = record.get('component_sha256')
        if record.get('passed') is not True or not isinstance(hashes, dict) or not hashes:
            return {'passed': False, 'reason': 'No completed technical acceptance record', 'changed': []}
        changed = [name for name, digest in hashes.items()
                   if not Path(name).is_file() or hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest]
        return {'passed': not changed, 'reason': 'Components changed; review before revalidation' if changed else 'ok',
                'changed': [Path(p).name for p in changed]}
    except (OSError, ValueError, TypeError):
        return {'passed': False, 'reason': 'Technical acceptance record missing or unreadable', 'changed': []}


def readiness():
    return integrity()['passed']


def require_ready():
    check = integrity()
    if not check['passed']:
        raise RuntimeError(check['reason'] + (': ' + ', '.join(check['changed']) if check['changed'] else ''))


def process(name):
    try:
        pid = int((ROOT / (name + '.pid')).read_text())
        row = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'args='], capture_output=True, text=True, timeout=5)
        expected = ROOT / ('vm-ipv4-proxy.py' if name == 'forwarder' else 'vm-guard.py')
        return pid if str(expected) in row.stdout else None
    except (OSError, ValueError):
        return None


def spawn(name, argv):
    (ROOT / 'logs').mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / 'logs' / (name + '.log')).open('a') as log:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    (ROOT / (name + '.pid')).write_text(str(child.pid))
    return child.pid


def prepare():
    verification = controller.start()
    forward = process('forwarder')
    if not forward:
        check = subprocess.run(['/usr/sbin/lsof', '-nP', '-iTCP:18792', '-sTCP:LISTEN', '-t'], capture_output=True, text=True)
        if check.stdout.strip():
            raise RuntimeError('Dedicated gateway port is occupied')
        forward = spawn('forwarder', ['/usr/bin/sandbox-exec', '-f', str(BASE / 'gateway.sb'),
                                     '/usr/bin/python3', str(ROOT / 'vm-ipv4-proxy.py')])
        for _ in range(30):
            check = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(forward), '-iTCP:18792', '-sTCP:LISTEN', '-t'], capture_output=True, text=True)
            if check.stdout.strip() == str(forward):
                break
            time.sleep(.1)
        else:
            raise RuntimeError('Dedicated gateway did not start')
    if not process('guard'):
        spawn('guard', ['/usr/bin/python3', str(ROOT / 'vm-guard.py')])
    controller.save(ROOT / 'bridge-lease.json', {'allowed': True, 'pid': controller.state()['pid'],
                    'forwarder_pid': forward, 'valid_until_epoch': time.time() + 75, 'verification': verification})
    return {'enabled': True, 'country': verification['country']}


def pause():
    controller.save(ROOT / 'bridge-lease.json', {'allowed': False, 'valid_until_epoch': 0, 'reason': 'manually paused'})
    for name in ['guard', 'forwarder']:
        pid = process(name)
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    return controller.stop()


def resume():
    require_ready()
    return prepare()


def boot(headless=False):
    try:
        current = vmctl.request({'op': 'status'}, 3)
    except (OSError, ValueError):
        if headless:
            spawn('vm', [str(APP / 'Contents/MacOS/workspace-vm'), '--headless'])
        else:
            subprocess.run(['/usr/bin/open', '-g', '-a', str(APP)], check=True)
        for _ in range(60):
            try:
                current = vmctl.request({'op': 'status'}, 2)
                if current.get('state') == 1:
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.2)
        else:
            raise RuntimeError('VM is still starting; inspect status before retrying')
    if current.get('network_devices') != 0 or current.get('shared_directories') != 0 or current.get('socket_devices') != 1:
        pause()
        raise RuntimeError('Unexpected virtual hardware; dedicated channel paused')
    return current


def launch(headless=False):
    resume()
    boot(headless)
    if not headless:
        vmctl.request({'op': 'show'}, 5)
    return {'launched': True}


def bootstrap(headless=False):
    # Explicit one-time empty-machine provisioning, never an update bypass.
    if (ROOT / 'ready.json').exists() or (ROOT / 'os-installed.json').exists():
        raise RuntimeError('Bootstrap is only for an unprovisioned VM; use normal launch/revalidation')
    prepare()
    boot(headless)
    return {'bootstrapping': True, 'account_acceptance': 'not_performed'}


def status():
    try:
        runtime = vmctl.request({'op': 'status'}, 2)
    except (OSError, ValueError):
        runtime = None
    try:
        lease = json.loads((ROOT / 'bridge-lease.json').read_text())
    except (OSError, ValueError):
        lease = {}
    return {'integrity': integrity(), 'running': bool(runtime and runtime.get('state') == 1),
            'gateway_allowed': bool(lease.get('allowed') and lease.get('valid_until_epoch', 0) > time.time()
                                    and controller.ours(lease.get('pid')) and process('forwarder')),
            'runtime': runtime}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['launch', 'resume', 'pause', 'status', 'bootstrap', 'stop'])
    parser.add_argument('--headless', action='store_true')
    args = parser.parse_args()
    try:
        if args.action in ['launch', 'bootstrap']:
            result = globals()[args.action](args.headless)
        elif args.action == 'stop':
            result = vmctl.request({'op': 'stop'}, 5)
        else:
            result = globals()[args.action]()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False))
        raise SystemExit(1)
