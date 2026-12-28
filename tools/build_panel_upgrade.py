#!/usr/bin/env python3
"""Stage v2 for a reviewed installation with fixed non-default ports. Never start or install."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO/'tools'))
from build_relay_update import BINARY, compile_host


def validate(profile):
    fields = {'directory', 'input', 'proxy', 'gateway', 'country', 'file_receiver'}
    if not isinstance(profile, dict) or set(profile) not in (fields, fields | {'vm_core'}):
        raise ValueError('Unexpected profile fields')
    for field, pattern in [('directory', '[A-Za-z][A-Za-z0-9_-]{0,39}'),
                           ('input', '[A-Za-z][A-Za-z0-9.-]{2,90}'),
                           ('country', '[A-Z]{2}')]:
        if not isinstance(profile[field], str) or not re.fullmatch(pattern, profile[field]):
            raise ValueError(field)
    ports = [profile['proxy'], profile['gateway']]
    if 'vm_core' in profile:
        ports.append(profile['vm_core'])
    if not all(type(v) is int and 1024 <= v <= 65535 for v in ports) or len(set(ports)) != len(ports):
        raise ValueError('Expected distinct unprivileged TCP ports')
    if type(profile['file_receiver']) is not bool or profile['input'] in (
            'workspace.maint', 'org.workspacevm.clipboard.v2', 'org.workspacevm.completion.v1'):
        raise ValueError('Invalid integration')


def render(path, profile):
    validate(profile)
    source = (REPO/'src'/path).read_text()
    # Replace only fixed installation constants. No host paths, shell or arbitrary code in the profile.
    ports = {'18791': str(profile['proxy']), '18792': str(profile['gateway'])}
    # The Guest proxy and host VSock port stay unchanged when splitting an existing listener.
    if path == 'host/vm-ipv4-proxy.py' and 'vm_core' in profile:
        ports['18791'] = str(profile['vm_core'])
    source = re.sub(r'\b(18791|18792)\b', lambda m: ports[m[0]], source)
    source = source.replace('Library/Application Support/WorkspaceVM',
                            'Library/Application Support/'+profile['directory'])
    if path == 'macos/main.m':
        source = source.replace('"org.workspacevm.input"', '"'+profile['input']+'"')
        if profile['file_receiver']:
            source = '#define WORKSPACE_FILE_RECEIVER 1\n'+source
    if path == 'guest/workspace-guest-check.py':
        source = source.replace("Path('/etc/workspace-country').read_text().strip()", repr(profile['country']))
    if path == 'host/dashboard.py':
        source = source.replace('/usr/local/lib/workspace-guest-check.py', '/usr/local/lib/workspace-panel-check.py')
    if path.endswith('.py'):
        compile(source, path, 'exec')
    return source


def stage_startup(root):
    """Prepare an opt-in for unrevoked installations. Never edit the installed settings."""
    target = root/'startup.json'
    with target.open('x') as settings:
        os.fchmod(settings.fileno(), 0o600)
        json.dump(dict(version=1, generation='initial', ssh=True, clipboard=True), settings)
        settings.write('\n')


def stage(profile, installed, output, *, startup_sharing=False):
    validate(profile)
    if output.exists() or installed.is_symlink() or not (installed/BINARY).is_file():
        raise ValueError('Expected a signed VM app and a new destination')
    subprocess.run(['codesign', '--verify', '--deep', '--strict', installed], check=True)
    plist = Path('Contents/Info.plist')
    info = plistlib.loads((installed/plist).read_bytes())
    if info['CFBundleExecutable'] != BINARY.name or info['NSPrincipalClass'] != 'WorkspaceApplication':
        raise ValueError('Incompatible app')
    info['CFBundleVersion'] = str(max(15, int(info['CFBundleVersion'])+1))
    info['CFBundleShortVersionString'] = '1.9.0'
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        temp = Path(folder)
        root = temp/'stage'
        host, guest = root/'host', root/'guest'
        host.mkdir(parents=True)
        guest.mkdir()
        if startup_sharing:
            stage_startup(root)
        for name in ('access.py', 'dashboard.py', 'mac_login.py', 'vm-ipv4-proxy.py',
                     'workspace-ssh-agent.py', 'workspace-ssh-filter.py'):
            (host/name).write_text(render('host/'+name, profile))
        for name in ('workspace-console-maintenance.py', 'workspace-ssh-guest.py',
                     'workspace-clipboard.py', 'workspace-guest-check.py'):
            target = 'workspace-panel-check.py' if name == 'workspace-guest-check.py' else name
            (guest/target).write_text(render('guest/'+name, profile))
        # Optional pairing material stays outside the normal Guest upgrade set.
        (root/'workspace-mac').write_text(render('guest/workspace-mac.py', profile))
        service = 'workspace-clipboard-agent.service'
        shutil.copyfile(REPO/'src/guest/systemd'/service, guest/service)
        # Optional Desktop session watcher. No hooks or notification provider.
        completion = root/'completion'
        completion.mkdir()
        for name in ('workspace-completion.py', '80-workspace-completion.rules',
                     'workspace-completion.service'):
            shutil.copyfile(REPO/'src/guest/completion'/name, completion/name)
        app = root/installed.name
        # Rebuild only from release sources. Preserve the local identifier, name and reviewed icon.
        (app/BINARY.parent).mkdir(parents=True)
        (app/plist).write_bytes(plistlib.dumps(info))
        icon = Path('Contents/Resources/AppIcon.icns')
        (app/icon.parent).mkdir()
        shutil.copyfile(installed/icon, app/icon)
        for header in (REPO/'src/macos').glob('*.h'):
            shutil.copyfile(header, temp/header.name)
        main = temp/'main.m'
        main.write_text(render('macos/main.m', profile))
        compile_host(main, app/BINARY)
        subprocess.run(['codesign', '--force', '--sign', '-', '--entitlements',
                        REPO/'src/macos/entitlements.plist', app], check=True)
        subprocess.run(['codesign', '--verify', '--deep', '--strict', app], check=True)
        root.rename(output)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', type=Path)
    parser.add_argument('installed', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--startup-sharing', action='store_true',
                        help='Stage opt-in SSH and bidirectional clipboard startup settings separately')
    args = parser.parse_args()
    stage(json.loads(args.profile.read_bytes()), args.installed, args.output, startup_sharing=args.startup_sharing)
