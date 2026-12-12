#!/usr/bin/env python3
"""Carry UDP datagrams over TCP without choosing their destination.

server BIND PORT DEST_HOST DEST_PORT
    Accept TCP connections. Each connection owns one UDP socket aimed at DEST.
    A closed TCP connection releases that socket instead of leaving a thread behind.

client BIND PORT TCP_HOST TCP_PORT
    Listen for UDP. Each source address gets its own TCP connection.
    Idle flows are closed. The operator supplies both addresses; this program has no node list.
"""

import socket
import struct
import sys
import threading
import time
import time

MAX_DGRAM = 9000


def recvall(sock, size):
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return bytes(buf)


def read_frame(sock):
    header = recvall(sock, 2)
    size = struct.unpack("!H", header)[0]
    if size == 0 or size > MAX_DGRAM:
        raise ConnectionError("bad frame")
    return recvall(sock, size)


def write_frame(sock, payload):
    sock.sendall(struct.pack("!H", len(payload)) + payload)


def handle_server(conn, dest):
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.settimeout(1)
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def tcp_to_udp():
            try:
                while True:
                    udp.sendto(read_frame(conn), dest)
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
                try:
                    udp.close()
                except Exception:
                    pass

        threading.Thread(target=tcp_to_udp, daemon=True).start()
        while True:
            try:
                payload, _addr = udp.recvfrom(MAX_DGRAM)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                write_frame(conn, payload)
            except Exception:
                break
    finally:
        try:
            conn.close()
        except Exception:
            pass
        try:
            udp.close()
        except Exception:
            pass


def serve(bind, port, dest_host, dest_port):
    dest = (dest_host, int(dest_port))
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind((bind, int(port)))
    listener.listen(16)
    while True:
        conn, _addr = listener.accept()
        try:
            threading.Thread(target=handle_server, args=(conn, dest), daemon=True).start()
        except RuntimeError:
            conn.close()


def connect_once(host, port):
    sock = socket.create_connection((host, int(port)), timeout=5)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def client(bind, port, tcp_host, tcp_port):
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp.bind((bind, int(port)))
    udp.settimeout(5)
    flows = {}
    seen = {}
    lock = threading.Lock()

    def downlink(tcp, addr):
        try:
            while True:
                udp.sendto(read_frame(tcp), addr)
        except Exception:
            pass
        finally:
            with lock:
                if flows.get(addr) is tcp:
                    flows.pop(addr, None)
            try:
                tcp.close()
            except Exception:
                pass

    while True:
        try:
            payload, addr = udp.recvfrom(MAX_DGRAM)
        except socket.timeout:
            now = time.monotonic()
            with lock:
                stale = [item for item, when in seen.items() if now - when > 30]
                for item in stale:
                    sock = flows.pop(item, None)
                    seen.pop(item, None)
                    if sock is not None:
                        sock.close()
            continue
        now = time.monotonic()
        with lock:
            seen[addr] = now
            tcp = flows.get(addr)
        if tcp is None:
            try:
                tcp = connect_once(tcp_host, tcp_port)
            except OSError:
                continue
            with lock:
                flows[addr] = tcp
            threading.Thread(target=downlink, args=(tcp, addr), daemon=True).start()
        try:
            write_frame(tcp, payload)
        except Exception:
            with lock:
                if flows.get(addr) is tcp:
                    flows.pop(addr, None)
            try:
                tcp.close()
            except Exception:
                pass


def main():
    mode = sys.argv[1]
    if mode == "server":
        serve(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    elif mode == "client":
        client(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    else:
        raise SystemExit("mode must be server or client")


if __name__ == "__main__":
    main()
