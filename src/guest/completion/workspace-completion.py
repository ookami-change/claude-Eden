#!/usr/bin/python3
"""Watch local Desktop Code task transitions. Never open conversation transcripts."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import select
import stat
import sys
import time

PORT = '/dev/virtio-ports/org.workspacevm.completion.v1'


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


UUID = r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}'
SETTLE = 3  # seconds of consistent state, never a substitute for a result
MAX_AGE = 60_000  # do not replay results after sleep or reconnect


def integer(value):
    return value if type(value) is int and value >= 0 else 0


def record(path, limit):
    # Both indices are owned by the desktop user. No symlinks, devices or large files.
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
    with os.fdopen(os.open(path, flags), 'rb') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or not 0 < s.st_size <= limit:
            return {}
        raw = f.read(limit+1)
        if len(raw) != s.st_size:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}


@dataclass(frozen=True)
class Row:
    status: str
    turns: int
    edge: int
    result: str = ''


def classify(meta, status, now):
    """Require a verdict for this exact assistant result, not an earlier turn."""
    turns = integer(meta.get('completedTurns'))
    edge = integer(meta.get('lastTurnEdgeAt'))
    row = Row(status, turns, edge)
    if status != 'idle' or not edge or not 0 <= now-edge <= MAX_AGE:
        return row
    if (meta.get('lastTurnCutShort') or meta.get('error') or
            integer(meta.get('lastFocusedAt')) >= edge or integer(meta.get('latestUserFrameAt')) > edge):
        return row
    result = meta.get('postTurnSummary')
    last = meta.get('lastAssistantUuid')
    if (not isinstance(result, dict) or not isinstance(last, str) or not re.fullmatch(UUID, last) or
            result.get('summarizes_uuid') != last or meta.get('postTurnSummaryFor') != last or
            result.get('goes_on') or meta.get('isRunning') or meta.get('hasBackgroundWork')):
        return row
    category = result.get('status_category')
    if category in ('blocked', 'need_input') or result.get('asks_user') is True:
        return Row(status, turns, edge, 'yellow')
    if category in ('completed', 'review_ready'):
        return Row(status, turns, edge, 'blue')
    return row


def rows(home, proc, now):
    # Use only live local Desktop process indices. Match both directions before
    # reading any verdict. Do not walk the user's projects, chats or history.
    directory = home/'.claude/sessions'
    desktop = home/'.config/Claude/claude-code-sessions'
    if directory.resolve() != directory or desktop.resolve() != desktop:
        return
    for f in directory.glob('*.json'):
        if not re.fullmatch('[1-9][0-9]{0,8}', f.stem):
            continue
        try:
            process = proc/f.stem
            if process.stat().st_uid != os.getuid() or (process/'comm').read_text().strip() != 'claude':
                continue
            live = record(f, 65536)
            host = live.get('hostSessionId')
            status = live.get('status')
            if (integer(live.get('pid')) != int(f.stem) or live.get('entrypoint') != 'claude-desktop'
                    or live.get('kind') != 'interactive' or status not in ('busy', 'idle', 'waiting')
                    or not isinstance(host, str) or not re.fullmatch('local_'+UUID, host)):
                continue
            cli = live.get('sessionId')
            if not isinstance(cli, str) or not re.fullmatch(UUID, cli):
                continue
            for p in desktop.glob('*/*/'+host+'.json'):
                if (not all(re.fullmatch(UUID, x) for x in p.relative_to(desktop).parts[:2])
                        or p.resolve() != p):
                    continue
                meta = record(p, 2*1024*1024)
                if (meta.get('sessionId') != host or meta.get('cliSessionId') != cli or
                        meta.get('isArchived') is not False or meta.get('deleted') or
                        (meta.get('spawnedFrom') or {}).get('sideSession')):
                    continue
                if not process.exists():
                    break
                yield (host, cli, f.stem), classify(meta, status, now)
                break
        except (OSError, ValueError, AttributeError, RuntimeError):
            # The app may rotate or rewrite either file between observations.
            continue


class Watch:
    """Arm only while working. Once notified, require new work to rearm."""
    def __init__(self):
        self.active = {}

    def sample(self, current, now):
        due = False
        for key in self.active.keys() - current.keys():
            del self.active[key]
        for key, row in current.items():
            if row.status == 'busy':
                # The Desktop index can commit a result just before the worker
                # changes from busy to idle. Keep the start of this busy period.
                if key not in self.active or self.active[key][2] != 'busy':
                    self.active[key] = (row.turns, row.edge, 'busy', now)
                continue
            if key not in self.active:
                continue
            turns, edge, candidate, since = self.active[key]
            if row.status == 'waiting':
                mark = 'yellow'
            elif row.status == 'idle' and row.result and row.turns > turns and row.edge > edge:
                mark = row
            else:
                mark = None
            if mark is None or mark != candidate:
                self.active[key] = (turns, edge, mark, now)
            elif now-since >= SETTLE:
                del self.active[key]
                due = True
        return due


def desktop():
    home = Path.home()
    watch = Watch()
    while True:
        try:
            current = dict(rows(home, Path('/proc'), int(time.time()*1000)))
            if watch.sample(current, time.monotonic()):
                ring()
        except (OSError, RuntimeError, ValueError):
            watch = Watch()
        time.sleep(1)


if __name__ == '__main__' and sys.argv[1:] == ['--desktop']:
    desktop()
