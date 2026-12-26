#!/usr/bin/python3
"""Private root-only guest console, accepting maintenance from our host app."""
import json
import os
from pathlib import Path
import subprocess
import time

device = None
for _ in range(150):
    for p in Path('/sys/class/virtio-ports').glob('*/name'):
        if p.read_text().strip() == 'workspace.maint':
            try:
                device = os.open('/dev/' + p.parent.name, os.O_RDWR | os.O_NOCTTY)
            except FileNotFoundError:
                pass
    if device is not None:
        break
    time.sleep(.2)
if device is None:
    raise RuntimeError('Private maintenance console unavailable')
with os.fdopen(device, 'r+b', buffering=0) as stream:
    pending = b''
    while True:
        data = stream.read(4096)
        if not data:
            # Virtio console EOF can be transient when a host transfer resets.
            time.sleep(.1)
            continue
        pending += data
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            reply_id = None
            try:
                request = json.loads(line)
                if isinstance(request, dict) and 'id' in request:
                    reply_id = request['id']
                if type(request.get('protocol')) is not int or request['protocol'] != 2:
                    raise ValueError('Upgrade maintenance')
                if request.get('hello') is True:
                    reply = {'hello': True}
                elif 'host_epoch' in request:
                    epoch = float(request['host_epoch'])
                    if not 1700000000 < epoch < 4100000000:
                        raise ValueError('Invalid host time')
                    offset = epoch - time.time()
                    adjusted = abs(offset) > 2
                    ok = True
                    if adjusted:
                        result = subprocess.run(['/bin/date', '-u', '-s', '@'+format(epoch, '.3f')],
                                                capture_output=True, timeout=5)
                        ok = result.returncode == 0
                    if ok:
                        Path('/run/workspace-host-time-ready').write_text(json.dumps(dict(
                            host_epoch=epoch, offset_seconds=round(offset, 3), adjusted=adjusted)))
                    reply = dict(clock_set=ok, adjusted=adjusted)
                else:
                    argv = request['argv']
                    if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
                        raise ValueError('Invalid argv')
                    result = subprocess.run(argv, capture_output=True, timeout=min(int(request.get('timeout',60)),1200))
                    reply = {'exit_code':result.returncode,'stdout':result.stdout.decode(errors='replace')[-1048576:],'stderr':result.stderr.decode(errors='replace')[-1048576:]}
            except Exception:
                reply = {'error':'Maintenance request failed'}
            reply['protocol'] = 2
            if reply_id is not None:
                reply['id'] = reply_id
            payload = json.dumps(reply).encode() + b'\n'
            while payload:
                written = stream.write(payload)
                payload = payload[written:]
        if len(pending) > 1048576:
            raise RuntimeError('Oversize maintenance message')
