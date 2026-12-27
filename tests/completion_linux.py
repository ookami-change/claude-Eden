"""Exercise real D-Bus delivery on an isolated test bus, with a pseudo terminal."""
import os
import select
import subprocess as sp
import sys
import time

from gi.repository import Gio, GLib

assert os.environ['DBUS_SESSION_BUS_ADDRESS'].startswith('unix:')
name = 'org.freedesktop.Notifications'
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
master, slave = os.openpty()
server = """import runpy,sys
app=runpy.run_path(sys.argv[1])
app['desktop'].__globals__.update(PORT=sys.argv[2],DESKTOP=sys.argv[3])
app['desktop']()"""


def start(exe):
    return sp.Popen(['/usr/bin/python3', '-IB', '-c', server, sys.argv[1], os.ttyname(slave), exe])


def notify(title, body):
    args = GLib.Variant('(susssasa{sv}i)', ('Claude', 0, '', title, body, [], {}, -1))
    return bus.call_sync(name, '/org/freedesktop/Notifications', name, 'Notify', args, None,
                         Gio.DBusCallFlags.NONE, 1500, None).unpack()[0]


for allowed in [False, True]:
    proc = start(os.readlink('/proc/self/exe') if allowed else '/unrelated')
    try:
        for _ in range(80):
            if bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                             'NameHasOwner', GLib.Variant('(s)', (name,)), None,
                             Gio.DBusCallFlags.NONE, 1500, None).unpack()[0]:
                break
            assert proc.poll() is None
            time.sleep(.04)
        else:
            raise RuntimeError('Test service did not start')
        with start('/other') as other:
            assert other.wait(timeout=3) == 0
        if not allowed:
            try:
                notify('Claude finished a task', 'ignored')
            except GLib.Error as e:
                assert 'NotSupported' in str(e)
            else:
                raise AssertionError('untrusted sender')
        else:
            assert notify('Claude is waiting for your input', 'private example') > 0
            assert notify('Update available', 'finished') > 0
        assert not select.select([master], [], [], .15)[0]
        if allowed:
            for msg in [('Claude finished a task', 'example'), ('Claude', 'Claude finished the response')]:
                assert notify(*msg) > 0
                assert select.select([master], [], [], 2)[0]
                assert os.read(master, 4096) == b'D'
    finally:
        proc.terminate()
        proc.wait(timeout=3)
        time.sleep(.1)
print('Isolated bus, existing provider, sender identity, completion and ignored requests passed')
