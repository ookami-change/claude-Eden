"""Runs only the operator's pinned build, never a command from SSH."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

from snapshot import check, digest, materialize

HERE = Path(__file__).resolve().parent


def run_offline(work, developer, log, *args, capture=False):
    tools = developer + '/Toolchains/XcodeDefault.xctoolchain/usr/bin'
    env = dict(PATH=f'{tools}:/usr/bin:/bin', HOME=str(work), TMPDIR=str(work),
               LANG='en_US.UTF-8', DEVELOPER_DIR=developer)
    cmd = ['/usr/bin/arch', '-arm64', '/usr/bin/sandbox-exec', '-D', 'WORK='+str(work),
           '-D', 'DEVELOPER='+developer, '-f', HERE/'offline.sb', *args]
    with subprocess.Popen(cmd, env=env, cwd=work, stdin=subprocess.DEVNULL, start_new_session=True,
                          stdout=subprocess.PIPE if capture else log, stderr=subprocess.STDOUT) as proc:
        try:
            output, _ = proc.communicate(timeout=300)
        finally:
            # Do not leave recipe helpers running during artifact checks.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        check(proc.returncode == 0, 'Offline step failed')
        return output


def build(root, key, lock, control):
    profile = lock['profile']
    with tempfile.TemporaryDirectory(dir='/private/tmp', prefix='workspace-job-') as d, \
            (root/'latest.log').open('wb') as log:
        work = Path(d).resolve()
        materialize(root, key, lock, work)
        (work/'out').mkdir()
        shutil.copyfile(HERE/'probe.py', work/'probe.py')

        def run(*args, **opts):
            return run_offline(work, lock['developer'], log, *args, **opts)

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
        copied.replace(outdir/name)
        return dict(state='success', commit=lock['commit'], artifact=name, sha256=checksum,
                    bytes=archive.stat().st_size, network='denied', signature='adhoc-verified')
