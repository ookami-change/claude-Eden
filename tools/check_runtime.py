#!/usr/bin/env python3
"""Check a provisioned VM; optionally exercise only its dedicated Pause switch."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
import guest

BASE = guest.ROOT.parent
ROOT = guest.ROOT
spec = importlib.util.spec_from_file_location('manager', ROOT / 'vm-manager.py')
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


def network():
    return json.loads(guest.run(['/usr/bin/python3', '/usr/local/lib/workspace-guest-check.py'], 110)['stdout'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pause-test', action='store_true', help='Interrupts ONLY this VM network, then restores it')
    args = parser.parse_args()
    runtime = guest.vmctl.request({'op': 'status'}, 5)
    if runtime.get('state') != 1 or runtime.get('network_devices') != 0 or runtime.get('shared_directories') != 0 or runtime.get('socket_devices') != 1:
        raise RuntimeError('Unexpected VM hardware/state')
    guest.run(['/usr/bin/test', '-f', '/var/lib/workspace-setup-complete'])
    manager.controller.validate_config()
    mismatches = []
    for path in (REPO / 'src/host').glob('*.py'):
        installed = (BASE if path.name == 'controller.py' else ROOT) / path.name
        if not installed.is_file() or installed.read_bytes() != path.read_bytes():
            mismatches.append(path.name)
    probes = ['worker.py', 'snapshot.py', 'probe.py', 'offline.sb']
    for name in probes:
        if (ROOT/name).read_bytes() != (REPO/'src/builder'/name).read_bytes():
            mismatches.append(name)
    if runtime.get('control_version') != 2:
        mismatches.append('native control')
    if mismatches:
        raise RuntimeError('Installed host sources differ from this checkout: ' + ', '.join(mismatches))
    expected = {}
    for path in (REPO / 'src/guest').glob('*.py'):
        expected['/usr/local/lib/' + path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for path in (REPO / 'src/guest/systemd').glob('*.service'):
        expected['/etc/systemd/system/' + path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for path in (REPO / 'src/guest/bin').iterdir():
        expected['/usr/local/bin/' + path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    expected['/etc/opt/chrome/policies/managed/workspace.json'] = hashlib.sha256((REPO / 'src/guest/policies/chrome.json').read_bytes()).hexdigest()
    code = 'import pathlib,hashlib,json; expected=' + repr(expected) + '; print(json.dumps({p:hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest() for p in expected}))'
    actual = json.loads(guest.run(['/usr/bin/python3', '-c', code])['stdout'])
    if actual != expected:
        raise RuntimeError('Guest source/policy differs from the reviewed checkout')
    baseline = network()
    if not baseline['network_boundary_passed'] or not baseline['exit_proxy_passed']:
        raise RuntimeError('Baseline network acceptance failed; no ready record written')
    pause = None
    if args.pause_test:
        try:
            manager.pause()
            blocked = network()
            pause = {'direct_still_blocked': blocked['network_boundary_passed'],
                     'all_proxy_probes_failed': all(blocked['proxy'][k] != 0 for k in ['http_exit_code', 'socks_exit_code', 'country_exit_code'])}
        finally:
            manager.prepare()
        recovered = network()
        pause['recovered'] = recovered['exit_proxy_passed'] and recovered['network_boundary_passed']
        if not all(pause.values()):
            raise RuntimeError('Pause/recovery test failed; no ready record written')
    report = {'checked_at_utc': datetime.now(timezone.utc).isoformat(), 'checked_at_epoch': time.time(),
              'hardware': {k: runtime[k] for k in ['network_devices', 'shared_directories', 'socket_devices']},
              'network': baseline, 'pause': pause, 'guest_components': actual,
              'technical_passed': bool(pause and all(pause.values())),
              'account_acceptance': 'not_performed', 'physical_input_acceptance': 'not_performed',
              'core_crash_active_stream_test': 'not_performed', 'host_daily_network_modified': False}
    manager.controller.save(ROOT / 'latest-check.json', report)
    manager.controller.save(ROOT / 'os-installed.json', {'installed': True})
    manager.controller.save(ROOT / 'browser-provisioned.json', {'seed_no_longer_needed': True})
    if report['technical_passed']:
        paths = [BASE / name for name in ['controller.py', 'node.local.json', 'core.sb', 'gateway.sb', 'runtime/config.json', 'bin/mihomo', 'ssh-access.json']]
        paths += [ROOT / p.name for p in (REPO / 'src/host').glob('*.py') if p.name != 'controller.py']
        paths += [ROOT/name for name in probes]
        paths += [manager.APP / 'Contents/MacOS/workspace-vm', manager.APP / 'Contents/Info.plist', ROOT / 'latest-check.json']
        candidate = {'passed': True, 'scope': 'Technical network baseline and pause/recovery; accounts remain separate',
                     'checked_at_epoch': report['checked_at_epoch'],
                     'component_sha256': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}}
        manager.controller.save(ROOT / 'candidate-ready.json', candidate)
        print('Candidate SHA-256:', hashlib.sha256((ROOT / 'candidate-ready.json').read_bytes()).hexdigest())
        print('Review latest-check.json and changed components before running record_acceptance.py.')
    print(json.dumps({'technical_passed': report['technical_passed'], 'pause_test': pause,
                      'account_acceptance': 'not_performed', 'runtime_report': str(ROOT / 'latest-check.json')}, indent=2))


if __name__ == '__main__':
    main()
