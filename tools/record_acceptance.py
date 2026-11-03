#!/usr/bin/env python3
"""Record an explicitly reviewed, recent candidate; never silently refresh hashes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import time

ROOT = Path.home() / 'Library/Application Support/WorkspaceVM/isolated-vm'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reviewed-sha256', required=True, help='Digest printed by check_runtime.py after reviewing its results')
    args = parser.parse_args()
    source = ROOT / 'candidate-ready.json'
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != args.reviewed_sha256:
        parser.error('Candidate changed; review the current report again')
    value = json.loads(data)
    if value.get('passed') is not True or not 0 <= time.time() - value.get('checked_at_epoch', 0) <= 900:
        parser.error('Candidate is incomplete or older than 15 minutes')
    for name, expected in value.get('component_sha256', {}).items():
        p = Path(name)
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != expected:
            parser.error('Component changed after the check: ' + p.name)
    if not value.get('component_sha256'):
        parser.error('Empty component manifest')
    # Keep the previous acceptance as private local evidence, outside Git.
    old = ROOT / 'ready.json'
    if old.exists():
        backup = ROOT / ('ready-before-' + str(time.time_ns()) + '.json')
        backup.write_bytes(old.read_bytes())
        backup.chmod(0o600)
    tmp = ROOT / '.ready-new.json'
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
    os.replace(tmp, old)
    print('Reviewed technical baseline recorded. No account test was marked passed.')


if __name__ == '__main__':
    main()
