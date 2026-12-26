"""Fixed Guest operations. No user paths or command fragments on the wire."""
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import sys
import tempfile
import time

HOME = Path('/home/browser')
APT = Path('/var/cache/apt/archives')
TEMPLATES = {
    '.workspace-starter-v1': 'Managed starter v1\n',
    '.claude/skills/workspace-review/SKILL.md': '''---
name: workspace-review
description: Review a small change in the current project
disable-model-invocation: true
---
Summarize the selected diff, identify risks and suggest offline tests.
Never include credential values. Ask before running commands.
''',
    '.mcp.json.example': '''{
  "mcpServers": {
    "local-example": {
      "type": "stdio",
      "command": "/opt/example/reviewed-mcp-server",
      "args": []
    }
  }
}
''',
    '.claude/settings.json.example': '''{
  "hooks": {
    "SessionStart": [
      {"hooks": [{"type": "command", "command": "/usr/bin/printf 'Review offline policy first'"}]}
    ]
  }
}
'''
}


def check(value):
    if not value:
        raise ValueError('Rejected')


def exclusive_move(src, dest):
    # Linux renameat2(RENAME_NOREPLACE), including empty destinations.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(src), -100, os.fsencode(dest), 1):
        raise OSError(ctypes.get_errno(), 'Cannot move')


def unchanged(folder):
    expected = set(TEMPLATES)
    for path in TEMPLATES:
        expected.update(str(p) for p in Path(path).parents if str(p) != '.')
    if folder.resolve() != folder or not folder.is_dir():
        return False
    items = list(folder.rglob('*'))
    if set(str(p.relative_to(folder)) for p in items) != expected or any(p.is_symlink() for p in items):
        return False
    return all((folder/name).is_file() and (folder/name).stat().st_nlink == 1 and
               (folder/name).stat().st_size == len(text.encode()) and
               (folder/name).read_bytes() == text.encode() for name, text in TEMPLATES.items())


def templates(action, home=HOME):
    parent = home/'Workspace'
    target = parent/'claude-starter'
    check(parent.resolve() == parent and parent.is_dir() and parent.stat().st_uid == os.getuid())
    if action == 'preview':
        return {'available': not os.path.lexists(target), 'files': TEMPLATES}
    check(action in ('install', 'undo'))
    stage = Path(tempfile.mkdtemp(dir=parent))
    try:
        if action == 'install':
            for name, data in TEMPLATES.items():
                path = stage/name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open('x') as f:
                    f.write(data)
            exclusive_move(stage, target)
        else:
            check(unchanged(target))
            private = stage/'old'
            exclusive_move(target, private)
            try:
                check(unchanged(private))
            except Exception:
                exclusive_move(private, target)
                raise
            shutil.rmtree(private)
    finally:
        if stage.exists() and not (stage/'old').exists():
            shutil.rmtree(stage)
    return {'ok': True}


def size(folder):
    if folder.resolve() != folder or not folder.is_dir():
        return None
    total = 0
    for root, dirs, files in os.walk(folder, onerror=raise_error):
        for name in files:
            info = (Path(root)/name).lstat()
            if stat.S_ISREG(info.st_mode):
                total += info.st_blocks*512
    return total


def raise_error(error):
    raise error


def usage(home=HOME, apt=APT):
    total, used, free = shutil.disk_usage(home)
    result = dict(total=total, used=used, free=free)
    for k, path in {'packages': apt, 'browser': home/'.cache/google-chrome',
                    'python': home/'.cache/pip', 'go': home/'.cache/go-build'}.items():
        try:
            result[k] = size(path)
        except (OSError, RuntimeError):
            result[k] = None
    return result


@contextlib.contextmanager
def idle_file(fd):
    # Linux refuses a write lease when ANY process has the file open or mapped.
    # Do not substitute an advisory flock or an incomplete /proc listing.
    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    try:
        yield
    finally:
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)


def packages(confirm=None, folder=APT, idle=idle_file, *, estimate=False):
    check(not estimate or confirm is None)
    check(folder.resolve() == folder)
    for ancestor in (folder, *folder.parents):
        check(not any(os.path.lexists(ancestor/k) for k in ('.git', '.hg', '.svn')))
    with contextlib.ExitStack() as stack:
        directory = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, directory)
        meta = os.fstat(directory)
        check(meta.st_uid == os.getuid() and not meta.st_mode & 0o022)
        if not estimate:
            lock = os.open('lock', os.O_RDWR | os.O_NOFOLLOW, dir_fd=directory)
            stack.callback(os.close, lock)
            fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = []
        handles = stack.enter_context(contextlib.ExitStack())
        for name in sorted(os.listdir(directory)):
            if not re.fullmatch(r'[a-z0-9][a-z0-9.+-]+_[A-Za-z0-9.%+:~-]+_(arm64|all)\.deb', name):
                continue
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or info.st_mode & 0o022 or info.st_mtime > time.time()-30*86400):
                continue
            if estimate:
                # Metadata only. Never open a package, take a lease or issue a confirmation digest.
                rows.append(info.st_size)
                if len(rows) >= 128:
                    break
                continue
            fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                stack.enter_context(idle(fd))
            except BlockingIOError:
                os.close(fd)
                continue
            except Exception:
                os.close(fd)
                raise
            handles.callback(os.close, fd)
            opened = os.fstat(fd)
            check(os.path.samestat(info, opened))
            if os.pread(fd, 8, 0) == b'!<arch>\n':
                rows.append([name, info.st_dev, info.st_ino, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns, fd])
            if len(rows) >= 128:
                break
        if estimate:
            return dict(estimate=True, count=len(rows), bytes=sum(rows))
        digest = hashlib.sha256(json.dumps([r[:-1] for r in rows]).encode()).hexdigest()
        if confirm is not None:
            check(confirm == digest)
            for name, dev, inode, length, mtime, ctime, fd in rows:
                new = os.stat(name, dir_fd=directory, follow_symlinks=False)
                check(os.path.samestat(new, os.fstat(fd)) and new.st_ctime_ns == ctime)
                if idle is idle_file:
                    check(fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK)
                os.unlink(name, dir_fd=directory)
        return dict(count=len(rows), bytes=sum(r[3] for r in rows), digest=digest)


def run(args):
    if args == ['version']:
        return {'care': 2}
    if args == ['disk']:
        return usage()
    if args == ['package-estimate']:
        return packages(estimate=True)
    if args in (['preview'], ['install'], ['undo']):
        check(os.getuid() == 1000)
        return templates(args[0])
    if args == ['packages'] or (len(args) == 2 and args[0] == 'cleanup'):
        signal.signal(signal.SIGIO, signal.SIG_IGN)
        return packages(args[1] if len(args) == 2 else None)
    raise ValueError('Unknown action')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        print(json.dumps(run(sys.argv[1:])))
    except Exception:
        sys.exit(1)
