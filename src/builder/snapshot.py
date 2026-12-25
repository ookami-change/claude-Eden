"""Host-only input selection. Never invoked by the guest or the running broker."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for data in iter(lambda: f.read(1024 * 1024), b''):
            h.update(data)
    return h.hexdigest()


def relative(name):
    check(isinstance(name, str) and 0 < len(name) <= 240 and
          all(re.fullmatch(r'[A-Za-z0-9_.+-]+', p) and p not in ('.', '..', '.git')
              for p in name.split('/')), 'Invalid relative path')
    return name


def validate(profile):
    check(set(profile) == {'name', 'files', 'recipe', 'recipe_sha256', 'assets', 'product'},
          'Unexpected profile fields')
    check(re.fullmatch('[a-z][a-z0-9-]{0,39}', profile['name']), 'Invalid task name')
    files, assets = profile['files'], profile['assets']
    check(isinstance(files, list) and isinstance(assets, dict) and profile['recipe'] in files,
          'The recipe must be a selected Git file')
    names = [relative(p).lower() for p in files + list(assets)]
    check(len(names) == len(set(names)) and not any(
        n.split('/')[0] in ('out', 'probe.py', 'verify', 'product.zip') for n in names),
        'Overlapping or reserved input')
    check(re.fullmatch('[A-Za-z][A-Za-z0-9_.-]{0,79}', profile['product']), 'Invalid product')
    for h in [profile['recipe_sha256'], *assets.values()]:
        check(re.fullmatch('[0-9a-f]{64}', h), 'Invalid SHA-256')


def publish(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        fp.write(data)
    os.replace(fp.name, path)


def prepare(root, repo, revision, profile, assets, developer):
    validate(profile)
    check(re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}', revision), 'Pin a full Git object ID')
    developer = developer.resolve(strict=True)
    check(developer.name in ('Developer', 'CommandLineTools') and (developer/'usr/bin').is_dir(),
          'Choose an Apple developer directory')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def git(*args):
        # No fetching missing objects, checkout filters, worktree files or replace refs.
        return subprocess.check_output(['/usr/bin/git', '--no-replace-objects', '-C', repo, *args],
                                       env={'PATH': '/usr/bin:/bin', 'GIT_NO_LAZY_FETCH': '1',
                                            'GIT_TERMINAL_PROMPT': '0', 'GIT_ALLOW_PROTOCOL': ''})

    check(git('cat-file', '-t', revision) == b'commit\n', 'Not a commit')
    with tempfile.TemporaryDirectory(dir=root) as folder:
        stage = Path(folder)/'inputs'
        stage.mkdir()
        manifest = {}
        for name in [*profile['files'], *profile['assets']]:
            dest = stage/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if name in profile['assets']:
                source = assets/name
                check(source.resolve().is_relative_to(assets.resolve()) and source.is_file()
                      and not source.is_symlink(), 'Unsafe asset')
                shutil.copyfile(source, dest)
                check(digest(dest) == profile['assets'][name], 'Dependency mismatch')
            else:
                entry = git('ls-tree', '-z', revision, '--', name)
                meta, path = entry.split(b'\t', 1)
                mode, kind, oid = meta.split()
                check(path == name.encode()+b'\0' and mode in (b'100644', b'100755')
                      and kind == b'blob', 'Only regular Git blobs are supported')
                dest.write_bytes(git('cat-file', 'blob', oid.decode()))
            manifest[name] = digest(dest)
        check(manifest[profile['recipe']] == profile['recipe_sha256'], 'Review the changed recipe')
        lock = dict(profile=profile, commit=revision, files=manifest, developer=str(developer))
        data = json.dumps(lock, sort_keys=True).encode()
        key = hashlib.sha256(data).hexdigest()
        target = root/key
        if not target.exists():
            stage.rename(target)
        # Idempotent preparation must not silently reapprove a modified cache.
        check(all(digest(target/n) == sha for n, sha in manifest.items()), 'Snapshot damaged')
        catalog = root/'projects'
        catalog.mkdir(mode=0o700, exist_ok=True)
        publish(catalog/(profile['name']+'.json'), data)
        publish(root/'snapshot.json', data)
        return key


def load(root):
    raw = (root/'snapshot.json').read_bytes()
    lock = json.loads(raw)
    profile = lock['profile']
    validate(profile)
    check(re.fullmatch('[0-9a-f]{40}|[0-9a-f]{64}', lock['commit']), 'Bad revision')
    check(set(lock['files']) == set(profile['files']) | set(profile['assets']), 'Bad manifest')
    return hashlib.sha256(raw).hexdigest(), lock


def materialize(root, key, lock, work):
    for name, expected in lock['files'].items():
        relative(name)
        source = root/key/name
        check(source.resolve() == source and source.is_file(), 'Unsafe input')
        copied = work/name
        copied.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, copied)
        check(digest(copied) == expected, 'Snapshot drift')


def select_project(root, name):
    check(isinstance(name, str) and re.fullmatch('[a-z][a-z0-9-]{0,39}', name), 'Invalid task')
    path = root/'projects'/(name+'.json')
    check(path.resolve() == path, 'Unexpected project link')
    raw = path.read_bytes()
    lock = json.loads(raw)
    validate(lock['profile'])
    check(lock['profile']['name'] == name, 'Wrong task')
    key = hashlib.sha256(raw).hexdigest()
    check(set(lock['files']) == set(lock['profile']['files']) | set(lock['profile']['assets']),
          'Bad manifest')
    for file, expected in lock['files'].items():
        source = root/key/file
        check(source.resolve() == source and digest(source) == expected, 'Snapshot drift')
    publish(root/'snapshot.json', raw)
    return key
