"""Optional launchd entry point for an existing host-only loopback proxy.

Wait for the original instance without restarting it. After it exits, launchd
supervises a new sandboxed process. No VM control commands or shared PID files.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import sys

FILES = ('bin/mihomo', 'runtime/config.json', 'sg-core-only.sb')


def checked(base):
    pins = json.loads((base/'host-sg/checksums.json').read_bytes())
    if set(pins) != set(FILES):
        raise ValueError('Unexpected components')
    for name in FILES:
        path = base/name
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022 or path.resolve() != path
                or hashlib.sha256(path.read_bytes()).hexdigest() != pins[name]):
            raise ValueError('Host component changed')
    config = json.loads((base/FILES[1]).read_bytes())
    port = config['mixed-port']
    if (type(port) is not int or not 1024 <= port <= 65535
            or config['bind-address'] != '127.0.0.1' or config['allow-lan'] is not False
            or config['tun']['enable'] is not False or config.get('external-controller')
            or config['external-controller-unix'] != str(base/'runtime/relay.sock')
            or config['mode'] != 'rule' or len(config['proxies']) != 1
            or len(config['proxy-groups']) != 1
            or config['proxy-groups'][0]['proxies'] != [config['proxies'][0]['name']]
            or config['rules'] != ['MATCH,' + config['proxy-groups'][0]['name']]):
        raise ValueError('Unexpected host proxy settings')
    return port, [str(base/FILES[0]), '-d', str(base/'runtime'), '-f', str(base/FILES[1])]


def existing(port, command):
    result = subprocess.run(['/usr/sbin/lsof', '-nP', '-iTCP:'+str(port), '-sTCP:LISTEN', '-t'],
                            capture_output=True, text=True, timeout=10)
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return None
    if result.returncode or not result.stdout.strip().isdecimal():
        raise RuntimeError('Listener not identified')
    pid = int(result.stdout.strip())
    actual = subprocess.check_output(['/bin/ps', '-ww', '-p', str(pid), '-o', 'args='],
                                     text=True, timeout=5).strip()
    if actual != ' '.join(command):
        raise RuntimeError('Foreign listener')
    return pid


def run(base):
    port, command = checked(base)
    pid = existing(port, command)
    if pid:
        # Observe only. A PID race or a foreign listener causes a bounded launchd retry.
        with closing(select.kqueue()) as queue:
            event = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                  flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                  fflags=select.KQ_NOTE_EXIT)
            queue.control([event], 0, 0)
            if existing(port, command) == pid:
                queue.control(None, 1, None)
        return
    os.execv('/usr/bin/sandbox-exec', ['sandbox-exec', '-f', str(base/FILES[2]), *command])


if __name__ == '__main__':
    os.umask(0o077)
    try:
        run(Path(__file__).resolve().parents[1])
    except Exception:
        sys.exit('Host proxy unavailable')
