#!/usr/bin/python3
"""Guest Unix-agent bridge via the existing leased Workspace transport."""
import os
from pathlib import Path
import select
import socket
import socketserver

SOCKET=Path('/run/workspace-ssh/agent.sock')

def relay(a,b):
    peers=[a,b]
    while True:
        ready,_,_=select.select(peers,[],[],60)
        if not ready:return
        for src in ready:
            data=src.recv(65536)
            if not data:return
            peers[1-peers.index(src)].sendall(data)

class Agent(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.create_connection(('127.0.0.1',18791),timeout=10) as remote:
                token=Path('/etc/workspace-ssh-token').read_text().strip()
                remote.sendall(('CONNECT workspace-agent.invalid:22 HTTP/1.1\r\nHost: workspace-agent.invalid:22\r\nX-Workspace-Protocol: 2\r\nX-Workspace-Agent-Token: '+token+'\r\n\r\n').encode('ascii'))
                response=b''
                while not response.endswith(b'\r\n\r\n'):
                    if len(response)>1024:raise ValueError('Invalid bridge response')
                    data=remote.recv(1)
                    if not data:raise ConnectionError('Bridge unavailable')
                    response+=data
                if not response.startswith(b'HTTP/1.1 200 '):return
                remote.settimeout(60);self.request.settimeout(60)
                relay(self.request,remote)
        except (OSError,ValueError,ConnectionError):pass

class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads=True

if __name__=='__main__':
    os.umask(0o077)
    SOCKET.unlink(missing_ok=True)
    with Server(str(SOCKET),Agent) as server:
        SOCKET.chmod(0o600)
        server.serve_forever()
