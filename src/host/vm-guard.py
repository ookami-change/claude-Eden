#!/usr/bin/python3
"""Renews only this VM's SG bridge; never changes host firewall, DNS, or routes."""
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import signal
import subprocess
import time

BASE = Path.home() / 'Library/Application Support/WorkspaceVM'
ROOT = BASE / 'isolated-vm'
spec = importlib.util.spec_from_file_location('sg_controller', BASE / 'controller.py')
controller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(controller)
active = True

def close_lease(*unused):
    global active
    active = False
    controller.save(ROOT / 'bridge-lease.json', {'valid_until_epoch': 0, 'reason': 'guard stopped'})

signal.signal(signal.SIGTERM, close_lease)
signal.signal(signal.SIGINT, close_lease)
previous = None
while active:
    try:
        node = controller.validate_config()
        current = controller.state()
        pid = current.get('pid')
        if not current.get('enabled') or not controller.ours(pid):
            raise RuntimeError('SG private core is paused')
        listener = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(pid), '-iTCP:18791', '-sTCP:LISTEN', '-t'], capture_output=True, text=True, timeout=5)
        if listener.stdout.strip() != str(pid):
            raise RuntimeError('Dedicated port does not belong to the verified SG core')
        forward = int((ROOT / 'forwarder.pid').read_text())
        args = subprocess.run(['/bin/ps', '-p', str(forward), '-o', 'args='], capture_output=True, text=True, timeout=5)
        listener = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(forward), '-iTCP:18792', '-sTCP:LISTEN', '-t'], capture_output=True, text=True, timeout=5)
        if str(ROOT / 'vm-ipv4-proxy.py') not in args.stdout or listener.stdout.strip() != str(forward):
            raise RuntimeError('IPv4 gateway is unavailable')
        live = controller.api('/configs')
        groups = controller.api('/proxies')['proxies']
        if live['mode'] != 'rule' or groups['WORKSPACE-EXIT']['all'] != ['fixed-exit'] or groups['WORKSPACE-EXIT']['now'] != 'fixed-exit':
            raise RuntimeError('Live SG selector changed')
        verified = controller.verify_exit()
        status = {'allowed': True, 'pid': pid, 'forwarder_pid': forward, 'valid_until_epoch': time.time() + 75, 'verification': verified}
    except Exception as exc:
        status = {'allowed': False, 'valid_until_epoch': 0, 'reason': str(exc)}
    status['updated_at_utc'] = datetime.now(timezone.utc).isoformat()
    if not active:
        break
    controller.save(ROOT / 'bridge-lease.json', status)
    key = (status['allowed'], status.get('reason'))
    if key != previous:
        print(json.dumps(status, ensure_ascii=False), flush=True)
        previous = key
    for _ in range(30):
        if not active:
            break
        time.sleep(1)
