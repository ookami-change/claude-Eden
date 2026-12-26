"""Optional, separately paired Mac account login over an existing leased VM connection."""
import hashlib
import json
import os
import pwd
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import access

SLOTS = threading.BoundedSemaphore(4)


def root():
    return access.BASE/'mac-login'


def user():
    name = pwd.getpwuid(os.getuid()).pw_name
    access.require(os.getuid() != 0 and re.fullmatch('[a-zA-Z_][a-zA-Z0-9_.-]{0,63}', name))
    return name


def config():
    folder = root()
    access.require(not any(c in str(folder) for c in '\n\r"%\\'))
    return f'''HostKey "{folder}/server"
AuthorizedKeysFile "{folder}/authorized_keys"
AllowUsers {user()}
PermitRootLogin no
StrictModes yes
UsePAM no
UseDNS no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
PubkeyAcceptedAlgorithms ssh-ed25519
DisableForwarding yes
PermitTunnel no
PermitTTY no
PermitUserRC no
PermitUserEnvironment no
MaxAuthTries 2
LoginGraceTime 20
MaxSessions 1
ClientAliveInterval 30
ClientAliveCountMax 2
LogLevel ERROR
'''


def approved():
    folder = root()
    try:
        access.require(folder.resolve() == folder)
        for path in (folder, folder/'server', folder/'authorized_keys', folder/'sshd_config'):
            s = path.lstat()
            access.require(s.st_uid == os.getuid() and not s.st_mode & 0o077 and (
                stat.S_ISDIR(s.st_mode) if path == folder else
                stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 8192))
        key = (folder/'authorized_keys').read_bytes()
        access.require(re.fullmatch(rb'restrict ssh-ed25519 [A-Za-z0-9+/]{68}\n', key))
        grant = access.read(folder/'approval.json')
        return (type(grant) is dict and type(grant.get('version')) is int and grant ==
                dict(version=1, account=user(), key_sha256=hashlib.sha256(key).hexdigest())
                and (folder/'sshd_config').read_text() == config())
    except (ValueError, OSError, KeyError):
        return False


def allowed(ticket):
    if not ticket or access.token('ssh') != ticket or not approved():
        return False
    try:
        lease = json.loads((access.BASE/'isolated-vm/bridge-lease.json').read_bytes())
        return (lease['allowed'] is True and lease['forwarder_pid'] == os.getpid()
                and lease['valid_until_epoch'] > time.time())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def serve(sock, ticket):
    if not allowed(ticket):
        access.audit('login', 'denied', 'policy')
        raise PermissionError('Login disabled')
    if not SLOTS.acquire(blocking=False):
        access.audit('login', 'denied', 'busy')
        raise PermissionError('Session limit')
    try:
        access.audit('login', 'started')
        sock.sendall(b'HTTP/1.1 200 Connection established\r\n\r\n')
        sock.settimeout(None)
        # inetd mode consumes only this connected socket. No TCP listener or system service.
        cmd = ['/usr/sbin/sshd', '-i', '-e', '-f', str(root()/'sshd_config')]
        with subprocess.Popen(cmd, stdin=sock, stdout=sock, stderr=subprocess.DEVNULL,
                              cwd='/', env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'},
                              start_new_session=True) as proc:
            try:
                while proc.poll() is None:
                    if not allowed(ticket):
                        access.audit('login', 'denied', 'cancelled')
                        return
                    time.sleep(.3)
                access.audit('login', 'ok' if proc.returncode == 0 else 'failed',
                             'none' if proc.returncode == 0 else 'unavailable')
            finally:
                if proc.poll() is None:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=2)
                    except ProcessLookupError:
                        pass
                    except subprocess.TimeoutExpired:
                        proc.kill()
    finally:
        SLOTS.release()
