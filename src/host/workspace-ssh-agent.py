#!/usr/bin/python3
"""Host-only dedicated agent, exposing only explicitly selected existing keys."""
import base64
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import time
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
import access

BASE = Path.home() / 'Library/Application Support/WorkspaceVM'
CONFIG = BASE / 'ssh-access.json'
SOCKET = BASE / 'ssh.sock'
PID = BASE / 'ssh-agent.pid'

def read_config():
    cfg=json.loads(CONFIG.read_text())
    cfg['enabled']=bool(access.token('ssh'))
    return cfg

def exact(sock,n):
    data=bytearray()
    while len(data)<n:
        block=sock.recv(n-len(data))
        if not block:raise ConnectionError('Truncated agent frame')
        data.extend(block)
    return bytes(data)

def list_count():
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(2);sock.connect(str(SOCKET));sock.sendall(struct.pack('!I',1)+b'\x0b')
            n=struct.unpack('!I',exact(sock,4))[0]
            if n>262144:raise ValueError('Oversize response')
            body=exact(sock,n)
            return struct.unpack('!I',body[1:5])[0] if body[:1]==b'\x0c' else 0
    except (OSError,ValueError,ConnectionError):return 0

def status():
    cfg=read_config()
    return {'enabled':cfg.get('enabled') is True,'selected_keys':[x['label'] for x in cfg['keys']],
            'loaded_key_count':list_count(),'private_keys_copied_to_guest':False,
            'guest_operations':['list_public_keys_without_original_comments','sign_with_selected_key'],
            'remote_agent_forwarding_default':False}

def print_status():
    value=status()
    if '--human' in sys.argv:
        print('Workspace SSH 共享：'+('开启' if value['enabled'] else '关闭')+'\n'
              +'已加载密钥：'+str(value['loaded_key_count'])+' 把（仅限已选择的密钥）\n'
              +'私钥留在 Mac 本机，虚拟机只能请求签名。\n'
              +'虚拟机使用时，还需要 Workspace 通道处于开启状态。\n'
              +'此开关不改变 Workspace 的 SG 通道或日常网络。')
    else:print(json.dumps(value,ensure_ascii=False))

def run():
    import mac_login
    child=None
    login=None
    shutdown=threading.Event()
    stopped=False
    def stop(*_):
        nonlocal stopped
        stopped=True
    signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
    try:
        while not stopped:
            cfg=read_config()
            enabled=cfg.get('enabled') is True
            if enabled and (login is None or not login.is_alive()) and mac_login.approved():
                login=threading.Thread(target=mac_login.listen,args=(shutdown,),daemon=True)
                login.start()
            if child and (not enabled or child.poll() is not None):
                if child.poll() is None:
                    child.terminate()
                    try:child.wait(timeout=5)
                    except subprocess.TimeoutExpired:child.kill();child.wait()
                child=None
                SOCKET.unlink(missing_ok=True);PID.unlink(missing_ok=True)
            if enabled and child is None:
                SOCKET.unlink(missing_ok=True)
                child=subprocess.Popen(['/usr/bin/ssh-agent','-D','-a',str(SOCKET)],
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                PID.write_text(str(child.pid));PID.chmod(0o600)
                for _ in range(100):
                    if SOCKET.exists() or child.poll() is not None:break
                    time.sleep(.05)
                if not SOCKET.exists():raise RuntimeError('Dedicated agent did not start')
                SOCKET.chmod(0o600)
                env=os.environ.copy();env['SSH_AUTH_SOCK']=str(SOCKET)
                env['SSH_ASKPASS_REQUIRE']='never';env.pop('SSH_ASKPASS',None)
                for row in cfg['keys']:
                    if not access.token('ssh'):break
                    # Only paths are passed to ssh-add. No private key bytes leave ssh-add/ssh-agent.
                    p=Path(row['private_path']).expanduser()
                    if not p.is_file() or p.stat().st_uid!=os.getuid() or p.stat().st_mode&0o077:
                        raise RuntimeError('Selected key ownership or permissions invalid')
                    result=subprocess.run(['/usr/bin/ssh-add',str(p)],env=env,stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10)
                    if result.returncode:raise RuntimeError('Unable to load selected key; use the host control to retry')
                if list_count()!=len(cfg['keys']):raise RuntimeError('Dedicated agent identity count mismatch')
            time.sleep(.5)
    finally:
        shutdown.set()
        if login:login.join(timeout=1)
        if child and child.poll() is None:
            child.terminate()
            try:child.wait(timeout=5)
            except subprocess.TimeoutExpired:child.kill();child.wait()
        SOCKET.unlink(missing_ok=True);PID.unlink(missing_ok=True)

if __name__=='__main__':
    op=sys.argv[1] if len(sys.argv)>1 else 'status'
    if op=='run':run()
    elif op in ['enable','disable']:
        try:
            cfg=read_config()
            access.require(op=='disable' or cfg['keys'], 'unavailable')
            access.change('ssh', op=='enable')
            access.audit('ssh','ok')
        except Exception:
            access.audit('ssh','denied','policy')
            raise SystemExit('SSH unavailable or denied by policy')
        for _ in range(50):
            count=list_count()
            if (op=='enable' and count==len(cfg['keys'])) or (op=='disable' and not SOCKET.exists()):break
            time.sleep(.1)
        print_status()
    elif op=='status':print_status()
    else:raise SystemExit('Usage: workspace-ssh-agent.py enable|disable|status')
