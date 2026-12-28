"""Fixed actions for the native control panel. Only sanitized summaries reach the UI."""
import datetime
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import access
import mac_login
import vmctl
from access import require

VERSION = 2
UNKNOWN = '无法检查'
MODE = {'off': '关闭', 'out': 'Mac → VM', 'in': 'VM → Mac', 'both': '双向'}
UPGRADE = '版本不兼容，请用旧版宿主机更新 Guest，再成套升级并重新验收。'
CAPS = {'ssh': 'SSH 签名', 'clipboard': '剪贴板'}
ERROR = dict(locked='已紧急关闭', policy='权限文件未放行', stale='授权已变化，请重新检查',
             invalid='配置或响应无效', unavailable=UNKNOWN, incompatible=UPGRADE)


def optional(fn, default=UNKNOWN):
    try:
        return fn()
    except Exception:
        return default


def runtime():
    return vmctl.request({'op': 'status'}, 4)


def guest(args, timeout=10):
    require(not access.locked(), 'locked')
    req = dict(argv=args, timeout=timeout, protocol=VERSION)
    r = vmctl.request(dict(op='guest', request=req), timeout+12)
    require(type(r.get('protocol')) is int and r['protocol'] == VERSION, 'incompatible')
    require(r.get('exit_code') == 0, 'unavailable')
    data = json.loads(r['stdout'])
    require(type(data) is dict)
    return data


def compatible(info):
    require(type(info.get('control_version')) is int and info['control_version'] == VERSION, 'incompatible')
    require(not access.locked(), 'locked')
    reply = vmctl.request(dict(op='guest', request=dict(hello=True, protocol=VERSION)), 12)
    require(type(reply.get('protocol')) is int and reply['protocol'] == VERSION
            and reply.get('hello') is True, 'incompatible')


def lease():
    data = json.loads((access.BASE/'isolated-vm/bridge-lease.json').read_bytes())
    if data['allowed'] is not True or data['valid_until_epoch'] <= time.time():
        return None
    verified = data['verification']
    if 'country' not in verified and verified.get('cloudflare_country') == verified.get('country_is'):
        verified['country'] = verified.get('country_is')
    if verified['http_socks_same_exit'] is True:
        return verified


def network(info):
    checks = guest(['/usr/bin/python3', '-IB', '/usr/local/lib/workspace-guest-check.py', '--summary'], 120)
    checks['hardware'] = (info.get('network_devices') == info.get('shared_directories') == 0
                          and info.get('socket_devices') == 1)
    current = optional(lease, None)
    if (current and info.get('lease_live') is True and checks.get('exit') is True and
            re.fullmatch('[a-f0-9]{64}', str(current.get('exit_ip_sha256'))) and
            re.fullmatch('[A-Z]{2}', str(current.get('country')))):
        checks['exit'] = current['country'] == checks.get('country') and (
            current['exit_ip_sha256'] == checks.get('fingerprint'))
    elif checks.get('exit') is True:
        checks['exit'] = None
    labels = dict(hardware='无网卡与共享目录隔离', interfaces='仅回环接口', exit='固定出口与租约',
                  dns='直连 DNS 阻断', direct='直连 TCP / UDP 阻断', private='网关拒绝内网',
                  loopback='网关拒绝回环', host='宿主机端口隔离')
    def display(value):
        return '通过' if value is True else '失败' if value is False else UNKNOWN
    return '\n'.join(title+'   '+display(checks.get(k)) for k, title in labels.items())


def sharing():
    """Small, read-only panel snapshot. No active probes or Guest commands."""
    info = optional(runtime, {})
    cfg = optional(access.policy, {})
    locked = access.locked()
    flags = optional(access.startup, None)
    ssh = '已授权' if access.token('ssh') else '已关闭' if cfg.get('ssh') else '策略未放行'
    login = '已配对当前用户' if mac_login.approved() else '未配对'
    if info.get('lease_live') is False:
        login += '，专用网络未连接'
    clip = MODE.get(info.get('clipboard_mode'), UNKNOWN)
    if info.get('clipboard_reconnecting'):
        clip = '等待连接'
    elif info.get('clipboard_mode') == 'both':
        files = info.get('attachment_version') == info.get('file_copy_version') == 1
        clip += '，文件可双向复制' if files else '，文件组件需要升级'
    elif cfg.get('clipboard') != 'both':
        clip = '策略未放行双向共享'
    rows = ['SSH    '+ssh+'    ·    Mac 登录    '+login, '剪贴板    '+clip]
    if locked:
        rows = ['旧版锁定中，解除后需重新授权。']
    elif not cfg or flags is None:
        rows.append('请检查权限文件和启动设置。')
    return dict(text='\n'.join(rows), startup=flags)


def execute(action, arg=None):
    if action in ('sharing', 'health'):
        return sharing()
    if action == 'autostart':
        require(arg in {key+'-'+state for key in access.STARTUP for state in ('on', 'off')})
        key, state = arg.split('-')
        access.set_startup(key, state == 'on')
        return '启动设置已保存，下次启动生效。'
    at_startup = action == 'startup'
    if at_startup:
        require(arg in access.STARTUP)
        require(not access.locked(), 'locked')
        if not access.startup()[arg]:
            return dict(text='启动时不自动开启', skipped=True)
        action = arg
        arg = 'on' if action == 'ssh' else 'both'
    if action == 'policy':
        if not (access.BASE/'permissions.json').exists():
            raise PermissionError('policy')
        access.policy()
        return '权限文件校验通过'
    if action == 'audit':
        return '\n'.join(f'{datetime.datetime.fromtimestamp(t):%m-%d %H:%M:%S}   {op}   {result}   {reason}'
                         for t, op, result, reason in reversed(access.history())) or '暂无记录'
    if action in ('emergency', 'restore'):
        access.emergency(action == 'restore')
        return '已解除锁定，按需重新授权' if action == 'restore' else '已锁定宿主机集成，外网状态未改变'
    if action in CAPS:
        require(arg in (access.MODES if action == 'clipboard' else ('on', 'off')))
        if arg != 'off':
            require(not access.locked(), 'locked')
            if action == 'ssh':
                require(access.read(access.BASE/'ssh-access.json')['keys'], 'unavailable')
            info = runtime()
            if at_startup:
                expected = dict(panel_ready=True, startup_ready=True, state=1,
                                network_devices=0, shared_directories=0, socket_devices=1)
                require(all(type(info.get(k)) is type(v) and info[k] == v for k, v in expected.items()),
                        'incompatible')
            compatible(info)
        before = (access.BASE/'permissions.json').lstat() if action == 'clipboard' and arg != 'off' else None
        access.change(action, arg if action == 'clipboard' else arg == 'on', at_startup=at_startup)
        if before:
            grant = access.grants()['clipboard']
            require(grant[1] == arg and access.token('clipboard') == grant[0], 'policy')
            stamp = (access.BASE/'permissions.json').lstat()
            require((stamp.st_ino, stamp.st_ctime_ns) == (before.st_ino, before.st_ctime_ns), 'stale')
            return dict(text='剪贴板    '+MODE[arg], stamp=[str(stamp.st_ino), str(stamp.st_ctime_ns), grant])
        label = 'SSH 签名与 Mac 账号登录' if action == 'ssh' and mac_login.approved() else CAPS[action]
        return label+'    '+(MODE[arg] if action == 'clipboard' else '已授权' if arg == 'on' else '已关闭')
    if action == 'network':
        info = runtime()
        compatible(info)
        return network(info)
    raise ValueError()


def perform(action, arg=None):
    op = 'startup' if action == 'autostart' else action
    if action == 'startup' and arg in access.STARTUP:
        op = arg
    try:
        result = execute(action, arg)
        if op in access.OPERATIONS and not (type(result) is dict and result.get('skipped')):
            if action == 'network' and ('失败' in result or UNKNOWN in result):
                access.audit(op, 'failed', 'invalid' if '失败' in result else 'unavailable')
            else:
                access.audit(op, 'ok')
        return dict(ok=True, **(result if type(result) is dict else dict(text=result)))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, PermissionError) and str(exc) in ERROR else 'unavailable'
        if op in access.OPERATIONS:
            optional(lambda: access.audit(op, 'denied' if isinstance(exc, PermissionError) else 'failed', reason))
        return dict(ok=False, text=ERROR[reason]+'。请检查组件版本、权限与当前状态。')


if __name__ == '__main__':
    os.umask(0o077)
    if len(sys.argv) == 5 and sys.argv[1] == 'event':
        access.audit(*sys.argv[2:])
    elif 2 <= len(sys.argv) <= 3:
        print(json.dumps(perform(*sys.argv[1:]), ensure_ascii=False))
