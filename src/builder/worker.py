"""Runs only the operator's pinned build, never a command from SSH."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import socket
import json
import errno

from snapshot import check, digest, materialize

HERE = Path(__file__).resolve().parent


def run_offline(work, developer, log, *args, capture=False, authorised=None):
    check(authorised is None or authorised(), 'Revoked')
    tools = developer + '/Toolchains/XcodeDefault.xctoolchain/usr/bin'
    env = dict(PATH=f'{tools}:/usr/bin:/bin', HOME=str(work), TMPDIR=str(work),
               LANG='en_US.UTF-8', DEVELOPER_DIR=developer)
    cmd = ['/usr/bin/arch', '-arm64', '/usr/bin/sandbox-exec', '-D', 'WORK='+str(work),
           '-D', 'DEVELOPER='+developer, '-f', HERE/'offline.sb', *args]
    with subprocess.Popen(cmd, env=env, cwd=work, stdin=subprocess.DEVNULL, start_new_session=True,
                          stdout=subprocess.PIPE if capture else log, stderr=subprocess.STDOUT) as proc:
        try:
            end = time.monotonic()+300
            while True:
                check(authorised is None or authorised(), 'Revoked')
                try:
                    output, _ = proc.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= end:
                        raise
        finally:
            # Do not leave recipe helpers running during artifact checks.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        check(proc.returncode == 0, 'Offline step failed')
        return output


def self_test(developer):
    # Both canaries live outside WORK. Never touch an actual VM socket or snapshot.
    with tempfile.TemporaryDirectory(dir='/private/tmp') as tmp, socket.socket(socket.AF_UNIX) as sock:
        folder = Path(tmp).resolve()
        work = folder/'work'
        work.mkdir()
        shutil.copyfile(HERE/'probe.py', work/'probe.py')
        (folder/'file').write_bytes(b'test')
        sock.bind(str(folder/'socket'))
        sock.listen()
        result = run_offline(work, str(developer), subprocess.DEVNULL, '/usr/bin/python3', '-IB',
                             'probe.py', folder/'file', folder/'socket', capture=True)
        return verify_probes(result)


def verify_probes(result):
    rows = [json.loads(line) for line in result.splitlines()]
    expected = {'loopback', 'loopback6', 'private', 'testnet', 'dns_udp', 'udp6',
                'host_socket', 'host_file', 'bind'}
    check(len(rows) == 2 and all(set(r) == expected and all(
        type(v) is int and v in (errno.EPERM, errno.EACCES) for v in r.values()) for r in rows),
        'Incomplete probes')
    return {'parent': 'passed', 'child': 'passed'}


def build(root, key, lock, control, authorised=None):
    profile = lock['profile']
    with tempfile.TemporaryDirectory(dir='/private/tmp', prefix='workspace-job-') as d, \
            (root/'latest.log').open('wb') as log:
        work = Path(d).resolve()
        materialize(root, key, lock, work)
        (work/'out').mkdir()
        shutil.copyfile(HERE/'probe.py', work/'probe.py')

        def run(*args, **opts):
            return run_offline(work, lock['developer'], log, *args, authorised=authorised, **opts)

        run('/usr/bin/python3', '-IB', 'probe.py', root/'snapshot.json', control)
        run('/bin/sh', profile['recipe'])
        product = profile['product']

        def verify(path):
            target = work/path
            check(target.resolve() == target and target.exists(), 'Bad product')
            run('/usr/bin/codesign', '--verify', '--deep', '--strict', path)
            info = run('/usr/bin/codesign', '--display', '--verbose=2', path, capture=True)
            check(b'Signature=adhoc' in info, 'Expected ad hoc signature')

        verify('out/'+product)
        check(not os.path.lexists(work/'product.zip') and not os.path.lexists(work/'verify'),
              'Reserved output')
        check(list((work/'out').iterdir()) == [work/'out'/product], 'Unexpected output')
        run('/usr/bin/ditto', '-c', '-k', '--norsrc', 'out', 'product.zip')
        run('/usr/bin/ditto', '-x', '-k', 'product.zip', 'verify')
        verify('verify/'+product)
        archive = work/'product.zip'
        check(not archive.is_symlink() and archive.is_file() and 0 < archive.stat().st_size <= 2**31,
              'Invalid archive')
        name = profile['name']+'-'+lock['commit'][:12]+'.zip'
        outdir = root/'artifacts'
        outdir.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=outdir, delete=False) as out:
            with archive.open('rb') as src:
                shutil.copyfileobj(src, out)
        copied = Path(out.name)
        checksum = digest(copied)
        check(digest(archive) == checksum, 'Copy mismatch')
        if authorised is not None and not authorised():
            copied.unlink()
            raise ValueError('Revoked')
        copied.replace(outdir/name)
        return dict(state='success', commit=lock['commit'], artifact=name, sha256=checksum,
                    bytes=archive.stat().st_size, network='denied', signature='adhoc-verified')
