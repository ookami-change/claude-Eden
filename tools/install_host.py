#!/usr/bin/env python3
"""Install this source into a fresh, separate per-user directory. No root needed."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

REPO = Path(__file__).resolve().parents[1]
BASE = Path.home() / 'Library/Application Support/WorkspaceVM'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mihomo', type=Path, required=True, help='Separately obtained official arm64 executable')
    parser.add_argument('--mihomo-sha256', required=True, help='Independently verified SHA-256 of that executable')
    args = parser.parse_args()
    binary = args.mihomo.expanduser().resolve()
    if not binary.is_file() or hashlib.sha256(binary.read_bytes()).hexdigest() != args.mihomo_sha256:
        parser.error('Mihomo checksum mismatch')
    app = REPO / 'dist/Workspace VM.app'
    dest = Path.home() / 'Applications/Workspace VM.app'
    if (BASE / 'controller.py').exists() or dest.exists():
        parser.error('Existing installation preserved; use the reviewed update procedure')
    if not app.is_dir():
        parser.error('Build the host app first')
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    BASE.chmod(0o700)
    root = BASE / 'isolated-vm'
    for path in [root, root / 'logs', BASE / 'bin', BASE / 'runtime']:
        path.mkdir(mode=0o700, exist_ok=True)
    for src in sorted((REPO / 'src/host').glob('*.py')):
        target = (BASE if src.name == 'controller.py' else root) / src.name
        target.write_bytes(src.read_bytes())
        target.chmod(0o700)
    shutil.copyfile(binary, BASE / 'bin/mihomo')
    (BASE / 'bin/mihomo').chmod(0o700)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(app, dest)
    # Store empty, disabled SSH configuration, never import the user's existing agent.
    import secrets
    (BASE / 'ssh-access.json').write_text(json.dumps({'keys': [], 'bridge_token': secrets.token_urlsafe(32)}, indent=2))
    (BASE / 'ssh-access.json').chmod(0o600)
    with (BASE/'permissions.json').open('xb') as config:
        (BASE/'permissions.json').chmod(0o600)
        config.write((REPO/'examples/permissions.example.json').read_bytes())
    # Ship only the independent probe, never install a builder service here.
    for name in ('worker.py', 'snapshot.py', 'probe.py', 'offline.sb'):
        shutil.copyfile(REPO/'src/builder'/name, root/name)
    for name, action in [('Workspace Manager', None), ('Workspace Pause', 'pause')]:
        command = 'set rootPath to (POSIX path of (path to home folder)) & "Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py"\n'
        if action:
            command += 'do shell script "/usr/bin/python3 " & quoted form of rootPath & " pause"\n'
        else:
            command += '''set selected to choose from list {"launch", "resume", "pause", "status", "stop"} with title "Workspace Manager" with prompt "Only Workspace networking is controlled here." default items {"status"}
if selected is false then return
try
  set resultText to do shell script "/usr/bin/python3 " & quoted form of rootPath & " " & quoted form of (item 1 of selected)
  if (item 1 of selected) is not "launch" then display dialog resultText buttons {"OK"} default button "OK"
on error errText
  display dialog errText buttons {"OK"} default button "OK"
end try
'''
        output = dest.parent / (name + '.app')
        if output.exists():
            # Never overwrite another environment's similarly named app.
            output = dest.parent / (name + ' VM.app')
        if output.exists():
            raise RuntimeError('Control app destination already exists')
        subprocess.run(['osacompile', '-o', str(output), '-'], input=command, text=True, check=True)
        subprocess.run(['codesign', '--force', '--sign', '-', str(output)], check=True)
    print('Installed. No VM, network process or SSH sharing was started.')


if __name__ == '__main__':
    main()
