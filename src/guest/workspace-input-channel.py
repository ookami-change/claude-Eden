#!/usr/bin/python3
"""Bounded host input on a private Virtio console; no network or clipboard API."""
import ctypes as C
import fcntl
import json
import math
import os
import pathlib
import runpy
import select
import struct
import time

PORT = '/dev/virtio-ports/org.workspacevm.input'

class InputID(C.Structure):
    _fields_ = [('bus', C.c_ushort), ('vendor', C.c_ushort),
                ('product', C.c_ushort), ('version', C.c_ushort)]

class Device(C.Structure):
    _fields_ = [('name', C.c_char * 80), ('id', InputID), ('ff', C.c_uint),
                ('absmax', C.c_int * 64), ('absmin', C.c_int * 64),
                ('absfuzz', C.c_int * 64), ('absflat', C.c_int * 64)]

def ioctl_code(direction, number, size=0):
    return direction << 30 | size << 16 | ord('U') << 8 | number

class Scroll:
    def __init__(self):
        self.fd = os.open('/dev/uinput', os.O_WRONLY | os.O_NONBLOCK)
        # A relative mouse with high-resolution wheel axes, never pointer moves.
        for ev in [1, 2]:
            fcntl.ioctl(self.fd, ioctl_code(1, 100, 4), ev)
        fcntl.ioctl(self.fd, ioctl_code(1, 101, 4), 0x110)
        for axis in [0, 1, 6, 8, 11, 12]:
            fcntl.ioctl(self.fd, ioctl_code(1, 102, 4), axis)
        description = Device()
        description.name = b'Workspace Scroll'
        description.id = InputID(3, 0x1209, 0x5753, 1)
        os.write(self.fd, bytes(description))
        fcntl.ioctl(self.fd, ioctl_code(0, 1))
        self.fraction = [0.0, 0.0]
        self.notches = [0, 0]
        self.total = [0, 0]

    def move(self, x, y):
        events = []
        for i, (pixels, hi_axis, lo_axis) in enumerate([(x, 12, 6), (y, 11, 8)]):
            # 120 high-resolution units = one notch, nominally 40 pixels.
            value = self.fraction[i] + pixels * 3.0
            units = math.trunc(value)
            self.fraction[i] = value - units
            if not units:
                continue
            self.total[i] += units
            self.notches[i] += units
            events.append((2, hi_axis, units))
            whole = math.trunc(self.notches[i] / 120)
            if whole:
                events.append((2, lo_axis, whole))
                self.notches[i] -= whole * 120
        if events:
            events.append((0, 0, 0))
            os.write(self.fd, b''.join(struct.pack('@llHHi', 0, 0, *e) for e in events))
        return {'wheel_x_units': self.total[0], 'wheel_y_units': self.total[1]}

    def close(self):
        fcntl.ioctl(self.fd, ioctl_code(0, 2))
        os.close(self.fd)

def main():
    # Open the two device FDs as root, then permanently run as the desktop user.
    port = os.open(PORT, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    scroll = Scroll()
    core = runpy.run_path('/usr/local/bin/workspace-input-bridge')
    core['browser_identity']()
    def send(data):
        payload = (json.dumps(data, separators=(',', ':')) + '\n').encode()
        while payload:
            try:
                count = os.write(port, payload)
                payload = payload[count:]
            except BlockingIOError:
                select.select([], [port], [], 1)
    def record(action, result):
        path = pathlib.Path('/run/user/1000/workspace-channel-last.json')
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(json.dumps({'action': action, 'time': time.time(), 'result': result}))
        tmp.chmod(0o600)
        os.replace(tmp, path)
    send({'ready': True, 'protocol': 1, 'high_resolution_wheel': True})
    buffer = b''
    pointer_session = None
    while True:
        if not select.select([port], [], [], 2)[0]:
            continue
        block = os.read(port, 4096)
        if not block:
            time.sleep(.1)
            continue
        buffer += block
        if len(buffer) > 8192:
            buffer = b''
            send({'error': 'oversize_input'})
            continue
        while b'\n' in buffer:
            line, buffer = buffer.split(b'\n', 1)
            seq = None
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError()
                seq = request.get('seq')
                if type(seq) is not int or not 0 <= seq < 2**53:
                    raise ValueError()
                op = request.get('op')
                if op == 'scroll':
                    values = [request.get(k) for k in ['x', 'y']]
                    if any(type(v) not in [int, float] or not math.isfinite(v) or abs(v) > 4096 for v in values):
                        raise ValueError()
                    if 'mx' in request or 'my' in request:
                        mx, my = request.get('mx'), request.get('my')
                        if type(mx) is not int or type(my) is not int or not 0 <= mx < 1440 or not 0 <= my < 900:
                            raise ValueError()
                        if pointer_session is None:
                            pointer_session = core['Input']()
                            pointer_session.xt.XTestFakeMotionEvent.argtypes = [C.c_void_p, C.c_int, C.c_int, C.c_int, C.c_ulong]
                            pointer_session.x.XDefaultRootWindow.argtypes = [C.c_void_p]
                            pointer_session.x.XDefaultRootWindow.restype = C.c_ulong
                            pointer_session.x.XQueryPointer.argtypes = [C.c_void_p, C.c_ulong, C.POINTER(C.c_ulong), C.POINTER(C.c_ulong), C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_uint)]
                        root = pointer_session.x.XDefaultRootWindow(pointer_session.display)
                        root_return, child_return = C.c_ulong(), C.c_ulong()
                        rx, ry, wx, wy, mask = C.c_int(), C.c_int(), C.c_int(), C.c_int(), C.c_uint()
                        valid = pointer_session.x.XQueryPointer(pointer_session.display, root, C.byref(root_return), C.byref(child_return), C.byref(rx), C.byref(ry), C.byref(wx), C.byref(wy), C.byref(mask))
                        warped = not valid or abs(rx.value - mx) > 1 or abs(ry.value - my) > 1
                        if warped:
                            if not pointer_session.xt.XTestFakeMotionEvent(pointer_session.display, 0, mx, my, 0):
                                raise RuntimeError()
                            # Repeated XTEST motion changes the master pointer's
                            # source, invalidating application scroll baselines.
                            pointer_session.x.XSync(pointer_session.display, False)
                    result = scroll.move(*values)
                    result['pointer_positioned'] = 'mx' in request
                    result['pointer_warped'] = warped if 'mx' in request else False
                elif op in ['copy', 'paste', 'shortcut']:
                    if op == 'shortcut':
                        key, shifted = request.get('key'), request.get('shifted')
                        if type(key) is not str or len(key) != 1 or key not in 'abcdefghijklmnopqrstuvwxyz0123456789=-[]' or type(shifted) is not bool:
                            raise ValueError()
                    with open('/run/user/1000/workspace-input.lock', 'a') as lock:
                        os.fchmod(lock.fileno(), 0o600)
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        session = core['Input']()
                        try:
                            result = session.control_shortcut(key, shifted) if op == 'shortcut' else session.shortcut(op)
                        finally:
                            session.close()
                    record(op, result)
                else:
                    raise ValueError()
                send({'seq': seq, 'op': op, 'ok': True, **result})
            except Exception:
                # Never include keyboard text, clipboard contents or window names.
                result = {'seq': seq, 'ok': False, 'error': 'input_rejected_or_unavailable'}
                record('error', result)
                send(result)

if __name__ == '__main__':
    main()
