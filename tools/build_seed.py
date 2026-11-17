#!/usr/bin/env python3
"""Assemble an account-free guest bootstrap using an explicit source allowlist."""
import argparse
import base64
import json
from pathlib import Path
import uuid

REPO = Path(__file__).resolve().parents[1]


def build(base):
    seed = base / 'isolated-vm/seed'
    seed.mkdir(parents=True, exist_ok=True, mode=0o700)
    content = {}
    def add(path, data, mode=0o644):
        content[path] = (data.encode() if isinstance(data, str) else data, mode)
    for name in ['workspace-socket-proxy.py', 'workspace-console-maintenance.py', 'workspace-guest-check.py',
                 'workspace-input-channel.py', 'workspace-ssh-guest.py', 'install-applications.py', 'install-1password.py']:
        add('/usr/local/lib/' + name, (REPO / 'src/guest' / name).read_bytes(), 0o700 if 'maintenance' in name else 0o755)
    for path in sorted((REPO / 'src/guest/bin').iterdir()):
        add('/usr/local/bin/' + path.name, path.read_bytes(), 0o755)
    for name in ['workspace-input-channel.service', 'workspace-clipboard-agent.service', 'workspace-ssh-agent.service']:
        add('/etc/systemd/system/' + name, (REPO / 'src/guest/systemd' / name).read_bytes())
    add('/etc/systemd/system/spice-vdagentd.service.d/workspace.conf', (REPO / 'src/guest/systemd/workspace-spice-daemon.conf').read_bytes())
    add('/etc/systemd/system/spice-vdagentd.socket.d/workspace.conf', (REPO / 'src/guest/systemd/workspace-spice-socket.conf').read_bytes())
    add('/etc/systemd/system/workspace-proxy.service', '''[Unit]
Description=Workspace fixed virtual-socket proxy
After=local-fs.target systemd-modules-load.service
StartLimitIntervalSec=0
[Service]
ExecStart=/usr/bin/python3 /usr/local/lib/workspace-socket-proxy.py
User=nobody
Restart=on-failure
RestartSec=2
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
RestrictAddressFamilies=AF_INET AF_VSOCK
[Install]
WantedBy=multi-user.target
''')
    add('/etc/systemd/system/workspace-maintenance.service', '''[Unit]
Description=Trusted host-only maintenance console
After=local-fs.target
[Service]
ExecStart=/usr/bin/python3 /usr/local/lib/workspace-console-maintenance.py
Restart=always
RestartSec=2
[Install]
WantedBy=multi-user.target
''')
    add('/usr/local/sbin/workspace-guest-setup', (REPO / 'src/guest/setup.sh').read_bytes(), 0o700)
    add('/etc/apt/apt.conf.d/99workspace-browser-proxy', 'Acquire::http::Proxy "http://127.0.0.1:18791";\nAcquire::https::Proxy "http://127.0.0.1:18791";\nAcquire::Retries "3";\n')
    add('/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg', 'network: {config: disabled}\n')
    add('/etc/modules-load.d/workspace.conf', 'vmw_vsock_virtio_transport\nuinput\n')
    add('/etc/opt/chrome/policies/managed/workspace.json', (REPO / 'src/guest/policies/chrome.json').read_bytes())
    add('/usr/local/share/workspace/input-check.html', (REPO / 'src/guest/pages/input-check.html').read_bytes())
    add('/usr/local/share/workspace/browser-check.html', (REPO / 'src/guest/pages/browser-check.html').read_bytes())
    config = {'hostname': 'workspace', 'preserve_hostname': True, 'manage_etc_hosts': True,
              'timezone': 'Asia/Singapore', 'package_update': False, 'package_upgrade': False,
              'users': [{'name': 'browser', 'uid': 1000, 'shell': '/bin/bash', 'lock_passwd': True,
                         'groups': ['video', 'audio', 'input']}],
              'ssh_pwauth': False, 'disable_root': True, 'write_files': [],
              'runcmd': [['/usr/local/sbin/workspace-guest-setup']]}
    for path, (data, mode) in content.items():
        config['write_files'].append({'path': path, 'encoding': 'b64', 'content': base64.b64encode(data).decode(),
                                      'permissions': f'{mode:04o}'})
        dest = seed / 'bootstrap' / path.lstrip('/')
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(mode)
    (seed / 'user-data').write_text('#cloud-config\n' + json.dumps(config, indent=2) + '\n')
    (seed / 'meta-data').write_text('instance-id: workspace-' + uuid.uuid4().hex + '\nlocal-hostname: workspace\n')
    (seed / 'network-config').write_text('version: 2\nethernets: {}\n')
    return len(content)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir', type=Path, required=True)
    args = parser.parse_args()
    print('Bootstrap template files:', build(args.state_dir.expanduser().resolve()))
