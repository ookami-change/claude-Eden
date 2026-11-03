#!/usr/bin/python3
"""Private local control socket; no LAN listener or inherited proxy environment."""
import argparse
import json
from pathlib import Path
import socket

ROOT = Path.home() / 'Library/Application Support/WorkspaceVM/isolated-vm'

def request(message, timeout=90):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(ROOT / 'control.sock'))
        sock.sendall(json.dumps(message).encode() + b'\n')
        data = bytearray()
        while True:
            block = sock.recv(65536)
            if not block:
                break
            data.extend(block)
        return json.loads(data)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('op', choices=['status', 'stop', 'show', 'guest'])
    parser.add_argument('--timeout', type=int, default=90)
    parser.add_argument('argv', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    message = {'op': args.op}
    if args.op == 'guest':
        message['request'] = {'argv': args.argv, 'timeout': args.timeout}
    print(json.dumps(request(message, args.timeout + 10), ensure_ascii=False, indent=2))

if __name__ == '__main__':
    main()
