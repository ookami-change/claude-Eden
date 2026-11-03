#!/usr/bin/env python3
"""Create local-only node settings without exposing the credential in argv/history."""
import argparse
import getpass
import importlib.util
import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('controller', REPO / 'src/host/controller.py')
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='Private JSON outside the Git checkout, mode 0600')
    parser.add_argument('--output', type=Path, default=c.BASE, help='Render only; does not start a process')
    args = parser.parse_args()
    dest = args.output.expanduser().resolve()
    if dest == REPO or REPO in dest.parents:
        parser.error('Runtime configuration must be outside the Git checkout')
    if (dest / 'node.local.json').exists():
        parser.error('Existing node settings are preserved; follow docs/operations.md to review a replacement')
    if args.input:
        p = args.input.expanduser().resolve()
        if REPO in p.parents or p.stat().st_mode & 0o077:
            parser.error('Input must be private (0600) and outside the checkout')
        value = json.loads(p.read_text())
    else:
        value = {'server': input('Public node IPv4: ').strip(), 'port': int(input('UDP port: ')),
                 'sni': input('TLS SNI: ').strip(), 'country': input('Expected country [SG]: ').strip() or 'SG',
                 'certificate_sha256': input('Independently checked certificate SHA-256: ').strip().replace(':', ''),
                 'password': getpass.getpass('Node password (not echoed): ')}
    c.settings(value)
    dest.mkdir(parents=True, mode=0o700, exist_ok=True)
    dest.chmod(0o700)
    c.save(dest / 'node.local.json', value)
    c.save(dest / 'runtime/config.json', c.config_for(value, dest))
    for name, body in zip(['core.sb', 'gateway.sb'], c.policies(value)):
        fd = os.open(dest / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(body)
    print('Private configuration created. No proxy, firewall, DNS or route was changed.')


if __name__ == '__main__':
    main()
