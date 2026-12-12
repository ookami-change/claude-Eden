import socket
import threading
import time
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from test_boundaries import load, scan_text


class HostAdditionTests(unittest.TestCase):
    def test_new_sources_have_no_personal_paths(self):
        for name in ('src/host/vm-home-export.py', 'src/host/udp_tcp_bridge.py'):
            findings = scan_text(name, (ROOT / name).read_bytes())
            self.assertEqual(findings, [], name)

    def test_udp_over_tcp_roundtrip(self):
        bridge = load('src/host/udp_tcp_bridge.py', 'udp_tcp_bridge_test')
        echo = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        echo.bind(('127.0.0.1', 0))
        echo_port = echo.getsockname()[1]

        def echo_loop():
            while True:
                try:
                    payload, addr = echo.recvfrom(9000)
                except OSError:
                    return
                echo.sendto(b'ok:' + payload, addr)

        threading.Thread(target=echo_loop, daemon=True).start()
        tcp = socket.socket()
        tcp.bind(('127.0.0.1', 0))
        tcp_port = tcp.getsockname()[1]
        tcp.close()
        threading.Thread(target=bridge.serve, args=('127.0.0.1', tcp_port, '127.0.0.1', echo_port), daemon=True).start()
        time.sleep(0.05)
        client = socket.create_connection(('127.0.0.1', tcp_port), timeout=2)
        bridge.write_frame(client, b'ping')
        self.assertEqual(bridge.read_frame(client), b'ok:ping')
        client.close()
        echo.close()


if __name__ == '__main__':
    unittest.main()
