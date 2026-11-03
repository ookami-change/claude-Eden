#!/usr/bin/python3
"""Selected public identities and signing only; never expose agent mutation APIs."""
import base64
import hmac
import json
import os
from pathlib import Path
import socket
import struct

BASE=Path.home()/'Library/Application Support/WorkspaceVM'
CONFIG=BASE/'ssh-access.json'
STATE=BASE/'ssh-access-state.json'
SOCKET=BASE/'ssh.sock'
MAX_FRAME=262144
FAILURE=b'\x05'

def exact(sock,n):
    data=bytearray()
    while len(data)<n:
        block=sock.recv(n-len(data))
        if not block:raise ConnectionError('Truncated frame')
        data.extend(block)
    return bytes(data)

def frame(body):return struct.pack('!I',len(body))+body
def string(body):return struct.pack('!I',len(body))+body

def take_string(data,offset):
    if offset+4>len(data):raise ValueError('Truncated string')
    n=struct.unpack('!I',data[offset:offset+4])[0];offset+=4
    if n>MAX_FRAME or offset+n>len(data):raise ValueError('Invalid string size')
    return data[offset:offset+n],offset+n

def exchange(body):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(10);sock.connect(str(SOCKET));sock.sendall(frame(body))
        n=struct.unpack('!I',exact(sock,4))[0]
        if not 1<=n<=MAX_FRAME:raise ValueError('Invalid host response')
        return exact(sock,n)

def selected():
    cfg=json.loads(CONFIG.read_text())
    if json.loads(STATE.read_text()).get('enabled') is not True:raise PermissionError('SSH access is paused')
    rows={}
    for i,row in enumerate(cfg['keys'],1):
        fields=Path(row['public_path']).expanduser().read_text().split()
        blob=base64.b64decode(fields[1],validate=True)
        rows[blob]=('Workspace key '+str(i)).encode()
    return rows

def authorize_http(lines):
    values=[line.partition(':')[2].strip() for line in lines[1:]
            if line.partition(':')[0].lower()=='x-workspace-agent-token']
    expected=json.loads(CONFIG.read_text())['bridge_token']
    if len(values)!=1 or len(expected)<32 or not hmac.compare_digest(values[0],expected):
        raise PermissionError('Agent capability is required')
    selected()

def process(body):
    allowed=selected()
    if body==b'\x0b':
        response=exchange(body)
        if len(response)<5 or response[0]!=12:return FAILURE
        n=struct.unpack('!I',response[1:5])[0]
        if n>64:return FAILURE
        pos=5;rows=[]
        for _ in range(n):
            key,pos=take_string(response,pos);comment,pos=take_string(response,pos)
            if key in allowed:rows.append(string(key)+string(allowed[key]))
        if pos!=len(response):return FAILURE
        return b'\x0c'+struct.pack('!I',len(rows))+b''.join(rows)
    if body[:1]==b'\x0d':
        key,pos=take_string(body,1);data,pos=take_string(body,pos)
        if key not in allowed or not data or len(data)>65536 or len(body)!=pos+4:return FAILURE
        flags=struct.unpack('!I',body[pos:pos+4])[0]
        # The approved keys are Ed25519, which require no RSA signature flags.
        if flags!=0:return FAILURE
        response=exchange(body)
        if response[:1] not in [b'\x0e',FAILURE]:return FAILURE
        return response
    # Includes add/delete, lock/unlock, PKCS#11/FIDO providers and all extensions.
    return FAILURE

def serve(sock):
    sock.settimeout(60)
    try:
        while True:
            n=struct.unpack('!I',exact(sock,4))[0]
            if not 1<=n<=MAX_FRAME:return
            request=exact(sock,n)
            try:response=process(request)
            except (OSError,ValueError,KeyError,IndexError,PermissionError):response=FAILURE
            sock.sendall(frame(response))
    except (OSError,ValueError,ConnectionError):pass
