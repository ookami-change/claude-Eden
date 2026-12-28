"""Host authority. Only local operators can change policy and issue new grants."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time

BASE = Path.home()/'Library/Application Support/WorkspaceVM'
DEFAULT = dict(version=2, ssh=False, clipboard='off')
LEGACY = dict(version=1, ssh=False, tasks=[], clipboard='off', cleanup=False, templates=False, extension=False)
MODES = ('off', 'out', 'in', 'both')
OPERATIONS = frozenset('ssh sign list clipboard send receive emergency restore login network '
                       'policy session maintenance startup'.split())
RESULTS = frozenset('ok denied failed started'.split())
REASONS = frozenset('none policy locked unavailable invalid sensitive stale busy incompatible capability cancelled'.split())


def require(condition, reason='invalid'):
    if not condition:
        raise PermissionError(reason)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        s = os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077
                and s.st_size <= 65536 and s.st_nlink == 1)
        return json.loads(f.read(65537), object_pairs_hook=unique)


def write(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        json.dump(value, f, separators=(',', ':'))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


@contextlib.contextmanager
def mutex(name):
    with os.fdopen(os.open(BASE/name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def policy():
    data = read(BASE/'permissions.json')
    require(type(data) is dict and type(data.get('version')) is int)
    schema = {1: LEGACY, 2: DEFAULT}.get(data['version'])
    require(schema and data.keys() == schema.keys() and
            all(type(data[k]) is type(v) for k, v in schema.items()) and data['clipboard'] in MODES)
    if schema is LEGACY:
        # Validate the entire old record, then discard every retired permission.
        tasks = data['tasks']
        require(len(tasks) <= 32 and all(type(t) is str and re.fullmatch('[a-z][a-z0-9-]{0,39}', t)
                                        for t in tasks) and len(set(tasks)) == len(tasks))
    return dict(DEFAULT, ssh=data['ssh'], clipboard=data['clipboard'])


def locked():
    try:
        (BASE/'emergency.lock').lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def generation():
    try:
        epoch = read(BASE/'generation.json')
        require(type(epoch) is str and re.fullmatch('[a-f0-9]{32}', epoch))
        return epoch
    except FileNotFoundError:
        return 'initial'


def grants():
    try:
        state = read(BASE/'grants.json')
    except FileNotFoundError:
        return {}
    require(type(state) is dict and set(state) <= {'ssh', 'build', 'clipboard'})
    for key, grant in state.items():
        require(type(grant) is list and len(grant) == 2 and type(grant[0]) is str
                and re.fullmatch('[a-f0-9]{32}', grant[0]))
        require(grant[1] in MODES[1:] if key == 'clipboard' else grant[1] is True)
    state.pop('build', None)  # Accept old records without reviving a removed grant.
    return state


def permits(cfg, name, value=True):
    if name == 'clipboard':
        return value in MODES[1:] and cfg[name] in (value, 'both')
    return name == 'ssh' and value is True and cfg['ssh']


def token(name):
    try:
        cfg = policy()
        key, value = grants()[name]
        if not locked() and permits(cfg, name, value):
            return key
    except (OSError, ValueError, KeyError, RecursionError):
        pass
    return None


STARTUP = {'ssh': True, 'clipboard': 'both'}


def startup():
    """The local opt-in is separate from permissions and expires on a legacy lock."""
    disabled = dict.fromkeys(STARTUP, False)
    if locked():
        return disabled
    try:
        data = read(BASE/'startup.json')
    except FileNotFoundError:
        return disabled
    require(type(data) is dict and data.keys() == {'version', 'generation', *STARTUP}
            and type(data['version']) is int and data['version'] == 1
            and type(data['generation']) is str and all(type(data[k]) is bool for k in STARTUP))
    if data['generation'] != generation():
        return disabled
    return {k: data[k] for k in STARTUP}


def set_startup(name, enabled):
    require(name in STARTUP and type(enabled) is bool)
    with mutex('permissions.lock'):
        require(not locked(), 'locked')
        if enabled:
            require(permits(policy(), name, STARTUP[name]), 'policy')
        flags = startup()
        flags[name] = enabled
        write(BASE/'startup.json', dict(version=1, generation=generation(), **flags))


def change(name, value, *, at_startup=False):
    with mutex('permissions.lock'):
        state = grants()
        require(name in STARTUP)
        if at_startup:
            require(name in STARTUP and type(value) is type(STARTUP[name])
                    and value == STARTUP[name] and startup()[name], 'stale')
        if value is False or value == 'off':
            state.pop(name, None)
        else:
            require(not locked(), 'locked')
            require(permits(policy(), name, value), 'policy')
            if at_startup and name in state and state[name][1] == value:
                return  # Keep any live SSH session and the original grant.
            state[name] = [secrets.token_hex(16), value]
        write(BASE/'grants.json', state)


def emergency(restore=False):
    with mutex('permissions.lock'):
        marker = BASE/'emergency.lock'
        if not restore:
            write(marker, True)
        else:
            require(locked())
        write(BASE/'grants.json', {})
        write(BASE/'generation.json', secrets.token_hex(16))
        if restore:
            marker.unlink()


def history():
    try:
        rows = read(BASE/'audit.json')
    except FileNotFoundError:
        return []
    require(type(rows) is list)
    return [r for r in rows[-256:] if type(r) is list and len(r) == 4 and type(r[0]) is int
            and 0 <= r[0] < 4102444800 and all(type(x) is str for x in r[1:])
            and r[1] in OPERATIONS and r[2] in RESULTS and r[3] in REASONS]


def audit(op, result, reason='none'):
    require(op in OPERATIONS and result in RESULTS and reason in REASONS)
    with mutex('audit.lock'):
        rows = history()
        write(BASE/'audit.json', rows[-255:] + [[int(time.time()), op, result, reason]])
