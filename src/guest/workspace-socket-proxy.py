#!/usr/bin/python3
"""No IP networking: guest loopback -> host CID 2, fixed port 18791 only."""
import socket
import socketserver
import threading

def copy_stream(source, dest):
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            dest.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dest.shutdown(socket.SHUT_WR)
        except OSError:
            pass

class Proxy(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as remote:
            try:
                remote.settimeout(10)
                remote.connect((socket.VMADDR_CID_HOST, 18791))
                remote.settimeout(None)
            except OSError:
                return
            worker = threading.Thread(target=copy_stream, args=(self.request, remote), daemon=True)
            worker.start()
            copy_stream(remote, self.request)
            worker.join(timeout=3)

class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

if __name__ == '__main__':
    with Server(('127.0.0.1', 18791), Proxy) as server:
        server.serve_forever()
