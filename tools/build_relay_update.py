#!/usr/bin/env python3
"""Build a signed upgrade for a legacy host with the same bridge lease validator.

Keep the installed variant's private ports, console protocol, input and file
transfer support. Refuse a baseline that cannot reproduce the installed code.
The source app is never modified.
"""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

REPO = Path(__file__).resolve().parents[1]
BINARY = Path('Contents/MacOS/workspace-vm')


def compile_host(source, output):
    subprocess.run(['xcrun', 'clang', '-arch', 'arm64', '-mmacosx-version-min=15.0',
                    '-fobjc-arc', '-fblocks', '-O2', '-framework', 'Cocoa',
                    '-framework', 'Virtualization', str(source), '-o', str(output)], check=True)


def section(binary, name):
    rows = subprocess.check_output(['otool', '-s', '__TEXT', name, str(binary)]).splitlines()[2:]
    if not rows:
        raise ValueError(f'Missing section {name}')
    return rows


def build(source, installed, output):
    if output.exists():
        raise FileExistsError(output)
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(installed)], check=True)
    release = (REPO / 'src/macos/main.m').read_text()
    start = release.index('static BOOL CheckBridgeLease(')
    wrapper = release.index('static BOOL BridgeAllowed(', start)
    end = release.index('static BOOL WriteAll(', wrapper)
    original = release[start:wrapper].replace('CheckBridgeLease(', 'BridgeAllowed(', 1)
    legacy = source.read_text()
    if legacy.count(original) != 1:
        raise ValueError('Incompatible legacy lease validator')
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        directory = Path(tmp)
        host = directory / 'main.m'
        shutil.copyfile(source.with_name('workspace-input.h'), directory / 'workspace-input.h')
        host.write_text(legacy)
        baseline = directory / 'baseline'
        compile_host(host, baseline)
        for name in ('__text', '__cstring', '__ustring'):
            if section(baseline, name) != section(installed / BINARY, name):
                raise ValueError(f'Legacy build mismatch in {name}')
        app = directory / output.name
        shutil.copytree(installed, app)
        host.write_text(legacy.replace(original, release[start:end], 1))
        compile_host(host, app / BINARY)
        subprocess.run(['codesign', '--force', '--sign', '-', '--entitlements',
                        str(REPO / 'src/macos/entitlements.plist'), str(app)], check=True)
        subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
        app.rename(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('installed', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.source, args.installed, args.output)
