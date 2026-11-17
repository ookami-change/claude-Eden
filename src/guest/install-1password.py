#!/usr/bin/env python3
"""Install the official 1Password Linux ARM64 tarball. No account data and no apt package."""
from pathlib import Path
import json, os, shutil, subprocess, time

PROXY = 'http://127.0.0.1:18791'
FINGERPRINT = '3FEF9748469ADBE15DA7CA80AC2D62742012EA22'
ARCHIVE_URL = 'https://downloads.1password.com/linux/tar/stable/aarch64/1password-latest.tar.gz'
KEY_URL = 'https://downloads.1password.com/linux/keys/1password.asc'
WORK = Path('/var/tmp/workspace-1password-install')
LOG = Path('/var/log/workspace-1password-install.log')
STATUS = Path('/var/lib/workspace-1password-install.json')
WRAPPER = Path('/usr/local/bin/workspace-1password')
DESKTOP = Path('/usr/share/applications/com.onepassword.OnePassword.desktop')
env = os.environ.copy()
env['DEBIAN_FRONTEND'] = 'noninteractive'
for name in ['http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY']:
    env[name] = PROXY
for name in ['NO_PROXY', 'no_proxy']:
    env[name] = 'localhost,127.0.0.1,::1'

def run(argv, timeout=600):
    with LOG.open('a') as log:
        log.write('\nRUN ' + repr(argv) + '\n')
        log.flush()
        result = subprocess.run(argv, env=env, stdout=log, stderr=log, timeout=timeout)
    if result.returncode:
        raise RuntimeError('Command failed: ' + repr(argv) + '; see ' + str(LOG))

def download(url, dest):
    run(['/usr/bin/curl', '-fSsL', '--retry', '3', '--max-time', '180', '--proxy', PROXY, '--noproxy', '', '-o', str(dest), url], 240)

def fingerprints(path):
    value = subprocess.check_output(['/usr/bin/gpg', '--batch', '--show-keys', '--with-colons', str(path)], text=True)
    return [line.split(':')[9] for line in value.splitlines() if line.startswith('fpr:')]

def mime_lines(text):
    sections, current = {}, None
    for line in text.splitlines():
        if line.startswith('[') and line.endswith(']'):
            current = line
            sections.setdefault(current, [])
        elif current and line.strip():
            sections[current].append(line)
    return sections

def ensure_mime():
    path = Path('/home/browser/.config/mimeapps.list')
    path.parent.mkdir(parents=True, exist_ok=True)
    sections = mime_lines(path.read_text() if path.exists() else '[Default Applications]\n')
    defaults = sections.setdefault('[Default Applications]', [])
    added = sections.setdefault('[Added Associations]', [])
    for scheme in ['x-scheme-handler/onepassword', 'x-scheme-handler/onepassword8']:
        default = scheme + '=com.onepassword.OnePassword.desktop'
        association = default + ';'
        defaults[:] = [line for line in defaults if not line.startswith(scheme + '=')]
        added[:] = [line for line in added if not line.startswith(scheme + '=')]
        defaults.append(default)
        added.append(association)
    rendered = []
    for name in ['[Default Applications]', '[Added Associations]']:
        rendered.append(name)
        rendered.extend(sections.pop(name))
    for name, lines in sections.items():
        rendered.append(name)
        rendered.extend(lines)
    path.write_text('\n'.join(rendered) + '\n')
    shutil.chown(path, 'browser', 'browser')
    shutil.chown(path.parent, 'browser', 'browser')

report = {'started_at': time.time(), 'phase': 'requirements', 'passed': False}
try:
    if os.geteuid() != 0:
        raise RuntimeError('Run as root inside the guest')
    if os.uname().machine != 'aarch64':
        raise RuntimeError('The published tarball installer supports aarch64 only')
    if not WRAPPER.is_file():
        raise RuntimeError('Missing /usr/local/bin/workspace-1password')
    WORK.mkdir(mode=0o700, exist_ok=True)
    key = WORK / '1password.asc'
    archive = WORK / '1password-latest.tar.gz'
    signature = WORK / '1password-latest.tar.gz.sig'
    report['phase'] = 'key'
    STATUS.write_text(json.dumps(report))
    download(KEY_URL, key)
    if FINGERPRINT not in fingerprints(key):
        raise RuntimeError('1Password signing key fingerprint mismatch')
    report['phase'] = 'download'
    STATUS.write_text(json.dumps(report))
    download(ARCHIVE_URL, archive)
    download(ARCHIVE_URL + '.sig', signature)
    gnupg = WORK / 'gnupg'
    gnupg.mkdir(mode=0o700, exist_ok=True)
    run(['/usr/bin/gpg', '--batch', '--homedir', str(gnupg), '--import', str(key)])
    verified = subprocess.run(['/usr/bin/gpg', '--batch', '--homedir', str(gnupg), '--status-fd', '1', '--verify', str(signature), str(archive)], capture_output=True, text=True)
    if verified.returncode not in (0, 2) or 'VALIDSIG ' + FINGERPRINT not in verified.stdout:
        raise RuntimeError('1Password archive signature was not valid')
    report['phase'] = 'extract'
    STATUS.write_text(json.dumps(report))
    extract = WORK / 'extract'
    if extract.exists():
        shutil.rmtree(extract)
    extract.mkdir(mode=0o700)
    run(['/usr/bin/tar', '-xf', str(archive), '-C', str(extract)])
    unpacked = [path for path in extract.iterdir() if path.is_dir() and path.name.startswith('1password-')]
    if len(unpacked) != 1 or not (unpacked[0] / '1password').is_file():
        raise RuntimeError('Unexpected 1Password archive layout')
    if Path('/opt/1Password').exists():
        shutil.rmtree('/opt/1Password')
    shutil.move(str(unpacked[0]), '/opt/1Password')
    Path('/usr/share/desktop-directories').mkdir(parents=True, exist_ok=True)
    run(['/usr/bin/apt-get', '-o', 'DPkg::Lock::Timeout=300', 'install', '-y', '--no-install-recommends', 'xdg-utils', 'hicolor-icon-theme'])
    install_env = env.copy()
    install_env['XDG_DATA_DIRS'] = '/usr/local/share:/usr/share'
    result = subprocess.run(['/opt/1Password/after-install.sh'], env=install_env, stdout=LOG.open('a'), stderr=subprocess.STDOUT, timeout=180)
    if result.returncode:
        raise RuntimeError('1Password after-install.sh failed')
    DESKTOP.write_text('''[Desktop Entry]
Name=1Password
Exec=/usr/local/bin/workspace-1password %U
Terminal=false
Type=Application
Icon=1password
StartupWMClass=com.onepassword.OnePassword
Comment=Password manager and secure wallet
MimeType=x-scheme-handler/onepassword;x-scheme-handler/onepassword8;
Categories=Office;
''')
    DESKTOP.chmod(0o644)
    link = Path('/usr/bin/1password')
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(WRAPPER)
    ensure_mime()
    report['phase'] = 'installed'
    report['passed'] = True
except Exception as exc:
    report['error'] = str(exc)
finally:
    report['finished_at'] = time.time()
    STATUS.write_text(json.dumps(report, indent=2) + '\n')
    shutil.rmtree(WORK, ignore_errors=True)
print(json.dumps({k: report[k] for k in ['phase', 'passed'] if k in report}, indent=2))
if not report['passed']:
    raise SystemExit(1)
