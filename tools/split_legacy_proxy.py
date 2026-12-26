"""Stage separate listeners for a reviewed legacy loopback installation. No live writes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def require(value):
    if not value:
        raise ValueError('Incompatible proxy layout')


def changed(text, before, after, count=1):
    require(text.count(before) == count)
    return text.replace(before, after)


def stage(base, target, port, dns, label):
    require(not target.exists() and base.resolve() == base)
    require(re.fullmatch('[A-Za-z][A-Za-z0-9.-]{2,100}', label))
    vm = base/'isolated-vm'
    runtime = base/'runtime'
    pins = json.loads((vm/'ready.json').read_bytes())
    require(pins['passed'] is True)

    def read(name):
        path = base/name
        require(path.resolve() == path)
        data = path.read_bytes()
        require(hashlib.sha256(data).hexdigest() == pins['component_sha256'][str(path)])
        return data

    components = ('bin/mihomo', 'runtime/config.json', 'sg-core-only.sb')
    checks = {name: hashlib.sha256(read(name)).hexdigest() for name in components}
    config = json.loads(read('runtime/config.json'))
    old = config['mixed-port']
    listener = config['dns']['listen']
    require(re.fullmatch(r'127\.0\.0\.1:[0-9]+', listener))
    old_dns = int(listener.split(':')[1])
    gateway = read('isolated-vm/vm-ipv4-proxy.py').decode()
    bind = re.search(r"with Server\(\('127\.0\.0\.1',\s*(\d+)\)", gateway)
    require(bind)
    ports = [port, dns, old, old_dns, int(bind[1]), config['proxies'][0]['port']]
    require(all(type(x) is int and 1024 <= x <= 65535 for x in ports) and len(set(ports)) == len(ports))
    require(config['external-controller-unix'] == str(runtime/'relay.sock'))
    require(config['bind-address'] == '127.0.0.1' and config['allow-lan'] is False
            and config['tun']['enable'] is False and not config.get('external-controller'))
    require(not (runtime/'vm-config.json').exists() and not (runtime/'vm-core.sock').exists())
    config['mixed-port'] = port
    config['dns']['listen'] = '127.0.0.1:'+str(dns)
    config['external-controller-unix'] = str(runtime/'vm-core.sock')
    require(len(os.fsencode(config['external-controller-unix'])) < 104)
    source = read('controller.py').decode()
    source = changed(source, "CONFIG = RUNTIME / 'config.json'", "CONFIG = RUNTIME / 'vm-config.json'")
    source = changed(source, "RUNTIME / 'relay.sock'", "RUNTIME / 'vm-core.sock'")
    source = changed(source, "BASE/'core.log'", "BASE/'vm-core.log'")
    source = changed(source, 'PORT = '+str(old)+'\n', 'PORT = '+str(port)+'\n')
    source = changed(source, 'localhost:'+str(old), 'localhost:'+str(port))
    # A stale VM state file may still contain the host PID. Never signal that process.
    source = changed(source, 'str(CORE) in result.stdout and str(CONFIG) in result.stdout',
                     "result.stdout.strip() == ' '.join([str(CORE), '-d', str(RUNTIME), '-f', str(CONFIG)])")
    source = changed(source, "['/bin/ps', '-p', str(pid)", "['/bin/ps', '-ww', '-p', str(pid)")
    source = changed(source, '    return node\n',
                     "    assert config['external-controller-unix'] == SOCKET and not config.get('external-controller')\n"
                     "    assert config['dns']['listen'] == '127.0.0.1:"+str(dns)+"' and config['allow-lan'] is False\n"
                     "    return node\n")
    guard = changed(read('isolated-vm/vm-guard.py').decode(), '-iTCP:'+str(old), '-iTCP:'+str(port))
    policy = changed(read('browser-only.sb').decode(), 'localhost:'+str(old), 'localhost:'+str(port))
    diag = changed(read('diagnostics.py').decode(), '127.0.0.1:'+str(old_dns), '127.0.0.1:'+str(dns))
    diag = changed(diag, ','+str(old)+',True)', ','+str(port)+',True)')
    gateway = changed(gateway, str(old), str(port), 3)
    supervisor = 'host-sg/host_proxy.py'
    job = dict(Label=label, ProgramArguments=['/usr/bin/python3', '-IB', str(base/supervisor)],
               RunAtLoad=True, KeepAlive=True, ThrottleInterval=5, Umask=0o077)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)/'stage'
        files = {'controller.py': source, 'browser-only.sb': policy, 'diagnostics.py': diag,
                 'isolated-vm/vm-guard.py': guard, 'isolated-vm/vm-ipv4-proxy.py': gateway,
                 'runtime/vm-config.json': json.dumps(config, indent=2),
                 supervisor: (ROOT/'src/host/host_proxy.py').read_text(),
                 'host-sg/checksums.json': json.dumps(checks)}
        for name, text in files.items():
            if name.endswith('.py'):
                compile(text, name, 'exec')
            dest = folder/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
        (folder/(label+'.plist')).write_bytes(plistlib.dumps(job))
        folder.rename(target)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('port', type=int)
    parser.add_argument('dns', type=int)
    parser.add_argument('label')
    args = parser.parse_args()
    stage(args.base, args.target, args.port, args.dns, args.label)
