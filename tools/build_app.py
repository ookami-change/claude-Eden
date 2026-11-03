#!/usr/bin/env python3
"""Build an ad-hoc signed local app, without installing or opening it."""
import argparse
import platform
import plistlib
from pathlib import Path
import shutil
import subprocess

REPO = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=REPO / 'dist/Workspace VM.app')
    args = parser.parse_args()
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        parser.error('This host application requires an Apple Silicon Mac')
    app = args.output.resolve()
    if app.exists():
        parser.error('Output exists; remove only your previous build or choose another output')
    (app / 'Contents/MacOS').mkdir(parents=True)
    subprocess.run(['xcrun', 'clang', '-fobjc-arc', '-fblocks', '-O2', '-Wall', '-Wextra',
                    '-mmacosx-version-min=15.0', '-framework', 'Cocoa', '-framework', 'Virtualization',
                    str(REPO / 'src/macos/main.m'), '-o', str(app / 'Contents/MacOS/workspace-vm')], check=True)
    info = {'CFBundleDisplayName': 'Workspace VM', 'CFBundleName': 'Workspace VM',
            'CFBundleIdentifier': 'org.workspacevm.browser', 'CFBundleExecutable': 'workspace-vm',
            'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': '0.1.0', 'CFBundleVersion': '1',
            'LSMinimumSystemVersion': '15.0', 'NSPrincipalClass': 'WorkspaceApplication', 'NSHighResolutionCapable': True}
    (app / 'Contents/Info.plist').write_bytes(plistlib.dumps(info))
    subprocess.run(['codesign', '--force', '--sign', '-', '--entitlements', str(REPO / 'src/macos/entitlements.plist'), str(app)], check=True)
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    print('Built locally (not installed):', app)


if __name__ == '__main__':
    main()
