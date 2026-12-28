#!/usr/bin/env python3
"""Build an ad-hoc signed local app, without installing or opening it."""
import argparse
import platform
import plistlib
import struct
import zlib
from pathlib import Path
import shutil
import subprocess

REPO = Path(__file__).resolve().parents[1]
ICON_SIZES = {
    'icon_16x16.png': 16, 'icon_16x16@2x.png': 32,
    'icon_32x32.png': 32, 'icon_32x32@2x.png': 64,
    'icon_128x128.png': 128, 'icon_128x128@2x.png': 256,
    'icon_256x256.png': 256, 'icon_256x256@2x.png': 512,
    'icon_512x512.png': 512, 'icon_512x512@2x.png': 1024,
}


def png_chunk(kind, payload):
    return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)


def read_png(path):
    data = Path(path).read_bytes()
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('Dock icon is not a PNG')
    pos, width, height, idat = 8, None, None, b''
    while pos + 8 <= len(data):
        length = struct.unpack('>I', data[pos:pos + 4])[0]
        kind, chunk = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b'IHDR':
            width, height, depth, color, compression, filtering, interlace = struct.unpack('>IIBBBBB', chunk)
            if (depth, color, compression, filtering, interlace) != (8, 6, 0, 0, 0):
                raise ValueError('Dock icon must be a non-interlaced 8-bit RGBA PNG')
        elif kind == b'IDAT':
            idat += chunk
        elif kind == b'IEND':
            break
    raw, stride, rows, prev = zlib.decompress(idat), width * 4, [], bytearray(width * 4)
    offset = 0
    for _ in range(height):
        filter_type, scan = raw[offset], bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        for x in range(stride):
            left = scan[x - 4] if x >= 4 else 0
            up, up_left = prev[x], prev[x - 4] if x >= 4 else 0
            if filter_type == 1:
                predictor = left
            elif filter_type == 2:
                predictor = up
            elif filter_type == 3:
                predictor = (left + up) // 2
            elif filter_type == 4:
                estimate = left + up - up_left
                distances = (abs(estimate - left), abs(estimate - up), abs(estimate - up_left))
                predictor = (left, up, up_left)[distances.index(min(distances))]
            elif filter_type != 0:
                raise ValueError('Unsupported PNG filter')
            else:
                predictor = 0
            scan[x] = (scan[x] + predictor) & 255
        rows.append(bytes(scan))
        prev = scan
    return width, height, rows


def write_png(path, width, height, rows):
    raw = b''.join(b'\x00' + row for row in rows)
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + png_chunk(b'IHDR', ihdr) + png_chunk(b'IDAT', zlib.compress(raw, 9)) + png_chunk(b'IEND', b''))


def square_png(source, dest):
    width, height, rows = read_png(source)
    side = max(width, height)
    dx, dy = (side - width) // 2, (side - height) // 2
    blank = bytes(side * 4)
    padded = []
    for y in range(side):
        if dy <= y < dy + height:
            row = rows[y - dy]
            padded.append(bytes(dx * 4) + row + bytes((side - width - dx) * 4))
        else:
            padded.append(blank)
    write_png(dest, side, side, padded)


def install_icon(app):
    resources = app / 'Contents/Resources'
    resources.mkdir(exist_ok=True)
    iconset = resources / 'AppIcon.iconset'
    iconset.mkdir()
    square = resources / 'AppIcon-square.png'
    square_png(REPO / 'src/macos/AppIcon.png', square)
    for name, pixels in ICON_SIZES.items():
        subprocess.run(['sips', '-z', str(pixels), str(pixels), str(square), '--out', str(iconset / name)], check=True)
    subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(resources / 'AppIcon.icns')], check=True)
    shutil.rmtree(iconset)
    square.unlink()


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
    subprocess.run(['xcrun', 'clang', '-arch', 'arm64', '-fobjc-arc', '-fblocks', '-O2', '-Wall', '-Wextra',
                    '-mmacosx-version-min=15.0', '-framework', 'Cocoa', '-framework', 'Virtualization',
                    str(REPO / 'src/macos/main.m'), '-o', str(app / 'Contents/MacOS/workspace-vm')], check=True)
    install_icon(app)
    info = {'CFBundleDisplayName': 'Workspace VM', 'CFBundleName': 'Workspace VM',
            'CFBundleIdentifier': 'org.workspacevm.browser', 'CFBundleExecutable': 'workspace-vm',
            'CFBundleIconFile': 'AppIcon', 'CFBundlePackageType': 'APPL',
            'CFBundleShortVersionString': '0.5.0', 'CFBundleVersion': '7',
            'LSMinimumSystemVersion': '15.0', 'NSPrincipalClass': 'WorkspaceApplication', 'NSHighResolutionCapable': True}
    (app / 'Contents/Info.plist').write_bytes(plistlib.dumps(info))
    subprocess.run(['codesign', '--force', '--sign', '-', '--entitlements', str(REPO / 'src/macos/entitlements.plist'), str(app)], check=True)
    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    print('Built locally (not installed):', app)


if __name__ == '__main__':
    main()
