#!/usr/bin/python3 -IB
"""Run an explicit SSH command on the paired Mac. Never use the forwarded agent."""
import os
from pathlib import Path
import select
import socket
import sys

ROOT = Path('/home/browser/.local/share/workspace-mac')


def connect():
    token = Path('/etc/workspace-ssh-token').read_text().strip()
    with socket.create_connection(('127.0.0.1', 18791), timeout=10) as remote:
        remote.sendall(('CONNECT workspace-mac.invalid:22 HTTP/1.1\r\n'
                        'Host: workspace-mac.invalid:22\r\nX-Workspace-Protocol: 2\r\n'
                        'X-Workspace-Agent-Token: '+token+'\r\n\r\n').encode('ascii'))
        response = b''
        while not response.endswith(b'\r\n\r\n'):
            chunk = remote.recv(1)
            if not chunk or len(response) > 1024:
                raise ConnectionError()
            response += chunk
        if not response.startswith(b'HTTP/1.1 200 '):
            raise ConnectionError()
        remote.settimeout(None)
        sources = [0, remote]
        while True:
            for source in select.select(sources, [], [])[0]:
                if source is remote:
                    data = remote.recv(65536)
                    if not data:
                        return
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                else:
                    data = os.read(0, 65536)
                    if data:
                        remote.sendall(data)
                    else:
                        sources.remove(0)
                        remote.shutdown(socket.SHUT_WR)


if __name__ == '__main__':
    if sys.argv[1:] == ['--proxy']:
        try:
            connect()
        except OSError:
            sys.exit('Mac login unavailable. Check the VM channel and SSH switch.')
    elif len(sys.argv) < 2 or sys.argv[1:] == ['--help']:
        print("Usage: workspace-mac 'command'  (executes on the Mac as the paired user)")
    else:
        os.execv('/usr/bin/ssh', ['ssh', '-F', str(ROOT/'config'), '-T', '--', 'workspace-mac', *sys.argv[1:]])
