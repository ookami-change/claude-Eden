#!/usr/bin/python3
"""One-way, best-effort completion bell. Never read a Claude transcript."""
import os
import select
import stat
import sys
import time

PORT = '/dev/virtio-ports/org.workspacevm.completion.v1'
DESKTOP = '/usr/lib/claude-desktop/claude-desktop'
FINISHED = frozenset(('Claude finished a task', 'Claude finished the response', 'Claude finished.',
                      'Claude 已完成任务', 'Claude 已完成回复', 'Claude 完成了任务'))


def ring():
    # A freshly opened Virtio port can return EAGAIN before the host sees it.
    # Never queue events for a missing host or retry a successful write.
    try:
        fd = os.open(PORT, os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
        try:
            if not stat.S_ISCHR(os.fstat(fd).st_mode):
                return False
            deadline = time.monotonic() + .25
            for _ in range(8):
                try:
                    return os.write(fd, b'D') == 1
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                        return False
            return False
        finally:
            os.close(fd)
    except OSError:
        return False


def desktop():
    """Minimal Openbox fallback only on a session bus without a notification provider."""
    from gi.repository import Gio, GLib
    name = 'org.freedesktop.Notifications'
    path = '/org/freedesktop/Notifications'
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    loop = GLib.MainLoop()

    def query(method, args=None):
        value = bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                              method, args, None, Gio.DBusCallFlags.NONE, 1000, None)
        return value.unpack()[0]

    if name in query('ListActivatableNames') or name in query('ListNames'):
        return

    def sender_is_claude(sender):
        pid = query('GetConnectionUnixProcessID', GLib.Variant('(s)', (sender,)))
        return os.readlink('/proc/%d/exe' % pid) == DESKTOP

    serial = 0

    def handle(connection, sender, obj, interface, method, args, reply):
        nonlocal serial
        if method == 'GetCapabilities':
            reply.return_value(GLib.Variant('(as)', (['body'],)))
        elif method == 'GetServerInformation':
            reply.return_value(GLib.Variant('(ssss)', ('Workspace', 'Workspace', '1', '1.2')))
        elif method == 'CloseNotification':
            reply.return_value(None)
        elif method == 'Notify':
            try:
                # Verify the D-Bus sender, never trust an app name supplied in a notification.
                allowed = sender_is_claude(sender)
            except (GLib.Error, OSError):
                allowed = False
            if not allowed:
                reply.return_dbus_error('org.freedesktop.DBus.Error.NotSupported', 'No desktop provider')
                return
            # Match only fixed completion labels. Never unpack action data, images or hints.
            if any(args.get_child_value(i).get_string() in FINISHED for i in (3, 4)):
                ring()
            serial = serial % 0xffffffff + 1
            reply.return_value(GLib.Variant('(u)', (serial,)))

    interface = Gio.DBusNodeInfo.new_for_xml("""
    <node><interface name="org.freedesktop.Notifications">
      <method name="GetCapabilities"><arg type="as" direction="out"/></method>
      <method name="GetServerInformation">
        <arg type="s" direction="out"/><arg type="s" direction="out"/>
        <arg type="s" direction="out"/><arg type="s" direction="out"/>
      </method>
      <method name="Notify">
        <arg type="s"/><arg type="u"/><arg type="s"/><arg type="s"/><arg type="s"/>
        <arg type="as"/><arg type="a{sv}"/><arg type="i"/><arg type="u" direction="out"/>
      </method>
      <method name="CloseNotification"><arg type="u"/></method>
    </interface></node>""").interfaces[0]
    bus.register_object(path, interface, handle, None, None)
    # Do not queue or replace another daemon. Yield to a desktop provider that starts later.
    flags = Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT | Gio.BusNameOwnerFlags.DO_NOT_QUEUE
    owner = Gio.bus_own_name_on_connection(bus, name, flags, None, lambda *_: loop.quit())
    try:
        loop.run()
    finally:
        Gio.bus_unown_name(owner)


if __name__ == '__main__':
    if sys.argv[1:] == ['--stop']:
        # The caller selects Stop only. Do not read stdin, even to identify a session.
        ring()
    elif sys.argv[1:] == ['--desktop']:
        desktop()
