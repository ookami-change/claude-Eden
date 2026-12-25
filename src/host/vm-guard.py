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
RETRY_DELAYS = (1, 2)
PROBE_DELAYS = (1, 3, 8, 15)
active = True


def check_local(controller):
    node = controller.validate_config()
    current = controller.state()
    pid = current.get('pid')
    if not current.get('enabled') or not controller.ours(pid):
        raise RuntimeError('SG private core is paused')
    listener = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(pid), '-iTCP:18791', '-sTCP:LISTEN', '-t'], capture_output=True, text=True, timeout=5)
    if listener.returncode or listener.stdout.strip() != str(pid):
        raise RuntimeError('Dedicated port does not belong to the verified SG core')
    forward = int((ROOT / 'forwarder.pid').read_text())
    args = subprocess.run(['/bin/ps', '-p', str(forward), '-o', 'args='], capture_output=True, text=True, timeout=5)
    listener = subprocess.run(['/usr/sbin/lsof', '-nP', '-a', '-p', str(forward), '-iTCP:18792', '-sTCP:LISTEN', '-t'], capture_output=True, text=True, timeout=5)
    if args.returncode or listener.returncode or str(ROOT / 'vm-ipv4-proxy.py') not in args.stdout or listener.stdout.strip() != str(forward):
        raise RuntimeError('IPv4 gateway is unavailable')
    live = controller.api('/configs')
    groups = controller.api('/proxies')['proxies']
    if live['mode'] != 'rule' or groups['WORKSPACE-EXIT']['all'] != ['fixed-exit'] or groups['WORKSPACE-EXIT']['now'] != 'fixed-exit':
        raise RuntimeError('Live SG selector changed')
    return pid, forward


def check_bridge(controller, last=None):
    pid, forward = check_local(controller)
    try:
        verified = controller.verify_exit()
    except controller.ExitProbeTimeout:
        # Only this monitor's last successful check can cover a transient timeout.
        # Never write it back: the relay enforces its deadline and any revocation.
        if (last and (last['pid'], last['forwarder_pid']) == (pid, forward)
                and check_local(controller) == (pid, forward)
                and json.loads((ROOT / 'bridge-lease.json').read_bytes()) == last
                and time.time() < last['valid_until_epoch']):
            return None
        raise
    return {'allowed': True, 'pid': pid, 'forwarder_pid': forward, 'valid_until_epoch': time.time() + 75, 'verification': verified}


def stop(*unused):
    global active
    active = False


def monitor(controller):
    previous = None
    last = None
    retries = 0
    timeouts = 0
    while active:
        delay = None
        timeout = False
        try:
            status = check_bridge(controller, last)
            timeout = status is None
        except controller.ExitProbeTimeout:
            timeout = True
            status = {'allowed': False, 'valid_until_epoch': 0, 'reason': 'Exit probe timed out'}
        except Exception as exc:
            reason = str(exc)
            if isinstance(exc, subprocess.TimeoutExpired) and exc.cmd[0] in ('/usr/sbin/lsof', '/bin/ps'):
                reason = '代理进程检查超时，通道已暂停'
                if retries < len(RETRY_DELAYS):
                    delay = RETRY_DELAYS[retries]
                    reason += f'，{delay} 秒后重新检查'
            status = {'allowed': False, 'valid_until_epoch': 0, 'reason': reason}
        if not active:
            break
        if status is not None:
            status['updated_at_utc'] = datetime.now(timezone.utc).isoformat()
            controller.save(ROOT / 'bridge-lease.json', status)
            last = status if status['allowed'] else None
        event = status if status is not None else {
            'allowed': True, 'reason': 'Exit probe timed out; original deadline unchanged',
            'valid_until_epoch': last['valid_until_epoch'],
            'updated_at_utc': datetime.now(timezone.utc).isoformat()}
        key = (event['allowed'], event.get('reason'))
        if key != previous:
            print(json.dumps(event, ensure_ascii=False), flush=True)
            previous = key
        retries = retries + 1 if delay is not None else 0
        if timeout:
            delay = PROBE_DELAYS[min(timeouts, len(PROBE_DELAYS) - 1)]
            timeouts += 1
        else:
            timeouts = 0
        for _ in range(delay or 30):
            if not active:
                break
            time.sleep(1)


if __name__ == '__main__':
    spec = importlib.util.spec_from_file_location('sg_controller', BASE / 'controller.py')
    controller = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(controller)
    def close_lease(*unused):
        stop()
        controller.save(ROOT / 'bridge-lease.json', {'allowed': False, 'valid_until_epoch': 0, 'reason': 'guard stopped'})

    signal.signal(signal.SIGTERM, close_lease)
    signal.signal(signal.SIGINT, close_lease)
    try:
        monitor(controller)
    finally:
        close_lease()
