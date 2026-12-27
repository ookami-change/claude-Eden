"""Optional isolated Xvfb + Chrome fixture. Run only inside a disposable Guest test directory."""
import base64
import hashlib
import os
import json
import socket
import sys
from pathlib import Path
import runpy
import secrets
import signal
import struct
import subprocess as sp
import time


def test():
    here = Path.cwd()
    assert not os.environ.get('DISPLAY') and here == Path(os.environ['HOME'])
    assert (here/'usr/bin/Xvfb').exists() and os.getuid() != 0
    display = ':'+str(secrets.randbelow(5000)+500)
    auth = here/'test-auth'
    os.environ.update(DISPLAY=display, XAUTHORITY=str(auth))
    fields = [os.uname().nodename.encode(), display[1:].encode(), b'MIT-MAGIC-COOKIE-1', secrets.token_bytes(16)]
    auth.write_bytes(struct.pack('!H', 256)+b''.join(struct.pack('!H', len(v))+v for v in fields))
    with sp.Popen(['usr/bin/Xvfb', display, '-auth', auth, '-nolisten', 'tcp',
                   '-screen', '0', '1024x768x24']) as server:
        try:
            time.sleep(.6)
            assert server.poll() is None
            exercise()
        finally:
            server.terminate()


def exercise():
    service = """import runpy, sys
from pathlib import Path
app = runpy.run_path("workspace-clipboard.py")
serve = app["serve"]
import os
# Split every message, including the grant and the image, in the middle.
# Empty packets alternate with valid fragments; no new delimiter is inserted.
gap = False
remaining = 256
def transient(fd):
    global gap, remaining
    if gap:
        gap = False
        return b""
    if remaining:
        remaining -= 1
        gap = True
        return os.read(fd, 31)
    return os.read(fd, 4096)
serve.__globals__["read_block"] = transient
serve(int(sys.argv[1]), Path.cwd())"""
    local, channel = socket.socketpair()
    with local, channel:
        local.settimeout(5)
        with sp.Popen([sys.executable, '-IB', '-c', service, str(channel.fileno())],
                      pass_fds=[channel.fileno()]) as process:
            try:
                channel.close()
                with local.makefile('rwb') as stream:
                    browser(stream)
            finally:
                process.terminate()


def browser(stream):
    def send(msg):
        stream.write(json.dumps(msg).encode()+b'\n')
        stream.flush()
    def receive():
        return json.loads(stream.readline())
    page = Path.cwd()/'paste.html'
    page.write_text('''<!doctype html><meta charset=utf-8><title>paste-ready</title>
    <div contenteditable autofocus>Paste</div><script>
    document.addEventListener('paste',async e=>{
        e.preventDefault();
        let a=Array.from(e.clipboardData.files);
        let p=await Promise.all(a.map(async f=>f.type==="image/png"?"png":f.name+"="+await f.text()));
        document.title="test-result-"+(p.join("|")||"no-files");
    });</script>''')
    with sp.Popen(['google-chrome', '--user-data-dir='+str(Path.cwd()/'profile'), '--no-first-run',
                   '--no-default-browser-check', '--disable-background-networking', '--disable-sync',
                   '--disable-extensions', '--disable-component-update', '--disable-gpu',
                   '--proxy-server=http://127.0.0.1:1', '--host-resolver-rules=MAP * ~NOTFOUND',
                   page.as_uri()], start_new_session=True) as chrome:
        try:
            def x(*args):
                return sp.run(['xdotool', *args], capture_output=True, text=True).stdout.strip()
            for _ in range(100):
                time.sleep(.08)
                window = x('search', '--onlyvisible', '--name', 'paste-ready')
                if window:
                    break
            assert window.isnumeric(), 'Chrome did not start'
            x('windowfocus', '--sync', window)
            bridge = runpy.run_path('/usr/local/bin/workspace-input-bridge')['Input']()
            data = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
            for kind, names, expected in [
                    ('files', [('a b.txt', b'hello'), ('文#.txt', b'world')], 'a b.txt=hello|文#.txt=world'),
                    ('png', [('image.png', data)], 'png')]:
                send(dict(v=2, id='A'*36, mode='both'))
                assert receive()['attachments'] == 1
                common = dict(v=2, id='A'*36, paste='B'*36)
                blob = b''.join(b for n, b in names)
                if kind == 'png':
                    # Exercise the automatic image before the explicit paste request.
                    send(dict(v=2, id=common['id'], kind='png', data=base64.b64encode(blob).decode()))
                    send(dict(v=2, id=common['id'], mode='both'))
                    assert receive()['ready']
                    copied = sp.check_output(['xclip', '-selection', 'clipboard', '-o', '-t', 'image/png'], timeout=5)
                    assert copied == blob
                send(dict(common, step='begin', kind=kind,
                              items=[dict(name=n, size=len(b)) for n, b in names],
                              sha256=hashlib.sha256(blob).hexdigest()))
                send(dict(common, step='chunk', data=base64.b64encode(blob).decode(), offset=0))
                send(dict(common, step='end'))
                assert receive() == dict(common, staged=True)
                assert bridge.focused_class().lower() == 'google-chrome'
                assert bridge.shortcut('paste')['shortcut_sent']
                for _ in range(45):
                    time.sleep(.08)
                    title = x('getwindowname', window)
                    if title.startswith('test-result-'+expected):
                        break
                print(kind, title[:100], flush=True)
                assert title.startswith('test-result-'+expected)
            stream.write(b'Z'*12000000+b'\n')
            send(dict(v=2, id=common['id'], mode='both'))
            assert receive()['ready']
            bridge.close()
        finally:
            if chrome.poll() is None:
                os.killpg(chrome.pid, signal.SIGTERM)


if __name__ == '__main__':
    test()
