#!/usr/bin/env python3
"""Host-only guest maintenance; use small verified chunks for file transfers."""
import argparse
import base64
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path.home() / 'Library/Application Support/WorkspaceVM/isolated-vm'
spec = importlib.util.spec_from_file_location('vmctl', ROOT / 'vmctl.py')
vmctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vmctl)


def run(argv, timeout=60):
    result = vmctl.request({'op': 'guest', 'request': {'argv': argv, 'timeout': timeout}}, max(60, timeout + 30))
    if result.get('exit_code') != 0:
        # Output may contain user-supplied secrets: don't print it automatically on errors.
        raise RuntimeError('Guest command failed (exit/error status); inspect locally if needed')
    return result


def put(local, destination, mode=0o600):
    data = Path(local).read_bytes()
    # Stage beside the destination to keep the final rename on one filesystem.
    temporary = destination + '.workspace-upload'
    run(['/usr/bin/python3', '-c', 'import pathlib,os;p=pathlib.Path(' + repr(temporary) + ');p.parent.mkdir(parents=True,exist_ok=True);fd=os.open(p,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600);os.close(fd)'])
    for offset in range(0, len(data), 4096):
        block = base64.b64encode(data[offset:offset + 4096]).decode()
        run(['/usr/bin/python3', '-c', 'import pathlib,base64;p=pathlib.Path(' + repr(temporary) + ');assert p.stat().st_size==' + str(offset) + ';p.open("ab").write(base64.b64decode(' + repr(block) + '))'])
    code = 'import pathlib,hashlib,os;p=pathlib.Path(' + repr(temporary) + ');assert hashlib.sha256(p.read_bytes()).hexdigest()==' + repr(hashlib.sha256(data).hexdigest()) + ';p.chmod(' + str(mode) + ');os.replace(p,' + repr(destination) + ')'
    run(['/usr/bin/python3', '-c', code])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout', type=int, default=60)
    parser.add_argument('argv', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ['--'] else args.argv
    if not argv:
        parser.error('A guest command is required')
    print(json.dumps(run(argv, args.timeout), ensure_ascii=False, indent=2))
