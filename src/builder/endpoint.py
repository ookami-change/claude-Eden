"""One sandboxed SSH session. Only B or S can cross the broker boundary."""
import logging
import os
from pathlib import Path
import socket
import sys
import threading
import time

import paramiko as ssh


class Gate(ssh.ServerInterface):
    # All other request types retain Paramiko's deny defaults.
    def __init__(self, task):
        self.key = Path('client.pub').read_text().split()[1]
        self.actions = {b'status': b'S', b'build '+task.encode('ascii'): b'B'}
        self.ready = threading.Event()
        self.opened = False

    def get_allowed_auths(self, username):
        return 'publickey'

    def check_auth_publickey(self, username, key):
        if (username == 'builder' and key.get_name() == 'ssh-ed25519'
                and key.get_base64() == self.key):
            return ssh.AUTH_SUCCESSFUL
        return ssh.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == 'session' and not self.opened:
            self.opened = True
            return ssh.OPEN_SUCCEEDED
        return ssh.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        if self.ready.is_set() or command not in self.actions:
            return False
        self.action = self.actions[command]
        self.ready.set()
        return True


def serve(task):
    gate = Gate(task)
    transport = ssh.Transport(socket.socket(fileno=0))
    transport.local_version = 'SSH-2.0-Workspace'
    transport.add_server_key(ssh.Ed25519Key.from_private_key_file('server'))
    try:
        transport.start_server(server=gate)
        channel = transport.accept(15)
        if channel is None or not gate.ready.wait(5):
            return
        os.write(1, gate.action)
        with socket.socket(fileno=1) as api:
            with api.makefile('rb') as stream:
                reply = stream.readline(2048)
        channel.sendall(reply)
        channel.send_exit_status(1 if b'"failed"' in reply or not reply else 0)
        channel.close()
        time.sleep(.2)
    finally:
        transport.close()


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    serve(sys.argv[1])
