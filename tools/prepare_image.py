#!/usr/bin/env python3
"""Build fresh boot artifacts. Only Linux inside the VM formats its blank disk."""
import argparse
import gzip
import hashlib
import importlib.util
import json
import lzma
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
from image_lib import TarRoot, elf_dependencies, cpio, unpack_initrd, deb_modules, has_driver


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def validate_artifacts(manifest):
    required = {'rootfs', 'kernel', 'initrd', 'kernel_modules'}
    if set(manifest) != required:
        raise ValueError('Supply rootfs, kernel, initrd and matching kernel_modules')
    paths = {}
    for name, entry in manifest.items():
        value = entry['sha256']
        if not re.fullmatch(r'[a-f0-9]{64}', value) or len(set(value)) == 1:
            raise ValueError('Replace the example checksum with a vendor-verified digest: ' + name)
        path = Path(entry['path']).expanduser().resolve()
        if not path.is_file() or digest(path) != value:
            raise ValueError('Artifact SHA-256 mismatch: ' + name)
        paths[name] = path
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--state-dir', type=Path, default=Path.home() / 'Library/Application Support/WorkspaceVM')
    args = parser.parse_args()
    base = args.state_dir.expanduser().resolve()
    if REPO == base or REPO in base.parents:
        parser.error('Place runtime state outside the Git checkout')
    root = base / 'isolated-vm'
    if (root / 'images/root.raw').exists() or (root / 'os-installed.json').exists():
        parser.error('Refusing to overwrite an existing VM')
    manifest = json.loads(args.manifest.read_text())
    paths = validate_artifacts(manifest)
    spec = importlib.util.spec_from_file_location('controller', REPO / 'src/host/controller.py')
    controller = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(controller)
    node = controller.settings(json.loads((base / 'node.local.json').read_text()))
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    images = root / 'images'
    images.mkdir(mode=0o700, exist_ok=True)
    (root / 'logs').mkdir(mode=0o700, exist_ok=True)
    seed = root / 'seed'
    seed.mkdir(mode=0o700, exist_ok=False)
    kernel = paths['kernel'].read_bytes()
    if kernel.startswith(b'\x1f\x8b'):
        kernel = gzip.decompress(kernel)
    if kernel[0x38:0x3c] != b'ARM\x64':
        raise ValueError('Expected an ARM64 Linux Image')
    initrd = paths['initrd'].read_bytes()
    init_files = unpack_initrd(initrd)
    if 'init' not in init_files:
        raise ValueError('Vendor initrd has no init')
    modules = deb_modules(paths['kernel_modules'])
    init_versions = {p.split('lib/modules/', 1)[1].split('/')[0] for p in init_files if 'lib/modules/' in p}
    module_versions = {p.split('lib/modules/', 1)[1].split('/')[0] for p in modules}
    if len(init_versions) != 1 or init_versions != module_versions:
        raise ValueError('Kernel modules and initrd must use the same kernel version')
    for driver in ['vmw_vsock_virtio_transport.ko', 'uinput.ko']:
        if not has_driver(modules, driver):
            raise ValueError('Missing required kernel driver: ' + driver)
    files = {'init.original': init_files['init'],
             'init': (stat.S_IFREG | 0o755, (REPO / 'src/guest/installer-init.sh').read_bytes())}
    archive = TarRoot(paths['rootfs'])
    def add_elf(name):
        target = name.lstrip('/')
        if target.startswith(('lib/', 'bin/', 'sbin/')):
            target = 'usr/' + target
        if target in files:
            return
        data = archive.read(name)
        files[target] = (stat.S_IFREG | 0o755, data)
        needed, interpreter = elf_dependencies(data)
        if interpreter:
            add_elf(interpreter)
        for library in needed:
            add_elf('/usr/lib/aarch64-linux-gnu/' + library)
    for path in ['/usr/sbin/mke2fs', '/usr/bin/tar', '/usr/bin/sha256sum']:
        add_elf(path)
    # Standard usr-merged initramfs paths already provide the /lib aliases.
    files['etc/mke2fs.conf'] = (stat.S_IFREG | 0o644, archive.read('etc/mke2fs.conf'))
    archive.archive.close()
    (images / 'kernel').write_bytes(kernel)
    (images / 'initrd').write_bytes(initrd)
    (images / 'installer-initrd').write_bytes(initrd + b'\0' * (-len(initrd) % 4) + gzip.compress(cpio(files), mtime=0))
    with lzma.open(paths['rootfs'], 'rb') as src, (seed / 'ubuntu-root.tar').open('xb') as dst:
        shutil.copyfileobj(src, dst)
    (seed / 'root-tar.sha256').write_text(digest(seed / 'ubuntu-root.tar') + '  ubuntu-root.tar\n')
    # Only repository templates enter the seed; no browser profile, key, credential or personal file is read.
    subprocess.run([sys.executable, str(REPO / 'tools/build_seed.py'), '--state-dir', str(base)], check=True)
    for name, (mode, data) in modules.items():
        target = seed / 'bootstrap' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode & 0o777)
    (seed / 'bootstrap/etc/workspace-country').write_text(node['country'] + '\n')
    subprocess.run(['/usr/bin/hdiutil', 'makehybrid', '-iso', '-joliet', '-default-volume-name', 'cidata',
                    '-o', str(root / 'seed.iso'), str(seed)], check=True)
    with (images / 'root.raw').open('xb') as stream:
        stream.truncate(32 * 1024 ** 3)
    controller.save(root / 'artifact-checks.json', {'sha256': {name: row['sha256'] for name, row in manifest.items()},
                                                    'kernel_version': sorted(module_versions), 'private_state_copied': False})
    print('Fresh blank disk and installer prepared. No host disk was mounted or formatted.')


if __name__ == '__main__':
    main()
