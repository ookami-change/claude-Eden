"""Fixed actions for the native control panel. Only sanitized summaries reach the UI."""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import access
import mac_login
import vmctl
from access import require

CARE = ['/usr/bin/python3', '-IB', '/usr/local/lib/workspace-care.py']
USER = ['/usr/bin/setpriv', '--reuid=1000', '--regid=1000', '--clear-groups']
VERSION = 2
UNKNOWN = '无法检查'
MISSING = '未配置'
MODE = {'off': '关闭', 'out': 'Mac → VM', 'in': 'VM → Mac', 'both': '双向'}
UPGRADE = '版本不兼容，请用旧版宿主机更新 Guest，再成套升级并重新验收。'
CAPS = {'ssh': 'SSH 签名', 'build': '离线构建', 'clipboard': '剪贴板'}
ERROR = dict(locked='已紧急关闭', policy='权限文件未放行', stale='预览已失效，请重新检查',
             invalid='配置或响应无效', unavailable=UNKNOWN, incompatible=UPGRADE)


class SetupError(PermissionError):
    """Allow only static guidance in the panel. Keep audit reasons bounded."""
    def __init__(self, reason, hint):
        super().__init__(reason)
        self.hint = hint


def require_builder():
    tasks = access.policy()['tasks']
    task = selected()
    if not task:
        hint = ('离线构建尚未配置受信快照。请在 Mac 上先选择已审核的项目，'
                '将任务名加入 permissions.json 的 tasks，再配对并启动构建服务。')
        if mac_login.approved():
            hint += '\n已单独配置 Mac 账号登录。开启 SSH 并联网后，可在虚拟机运行 workspace-mac \'pwd\'，无需开启构建。'
        raise SetupError('policy', hint)
    if task not in tasks:
        raise SetupError('policy', '所选快照的任务未获准。请在 Mac 上核对 permissions.json 的 tasks。')
    if not service_running():
        raise SetupError('unavailable', '未检测到离线构建服务。请在 Mac 上核对配对并启动服务。')


def optional(fn, default=UNKNOWN):
    try:
        return fn()
    except Exception:
        return default


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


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
    data = guest(CARE+['version'])
    require(type(data.get('care')) is int and data['care'] == VERSION, 'incompatible')
    return True


def amount(value):
    if value is None:
        return UNKNOWN
    require(type(value) is int and 0 <= value < 2**60)
    return f'{value/1048576:.1f} MiB'


def disk():
    data = guest(CARE+['disk'], 30)
    return '\n'.join(k+'   '+amount(data[key]) for k, key in [
        ('总计', 'total'), ('已用', 'used'), ('可用', 'free'), ('APT 安装包', 'packages'),
        ('Chrome 缓存', 'browser'), ('pip 缓存', 'python'), ('Go 缓存', 'go')])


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


def tool_versions(roots):
    # Read manifests only. Even a --version invocation may download an SDK or launch a JVM installer.
    results = {}
    for label, candidates in roots.items():
        results[label] = '未检测到'
        for root, binary, manifest in candidates:
            if not (root/binary).is_file() or not os.access(root/binary, os.X_OK):
                continue
            results[label] = '已检测，版本未知'
            try:
                with (root/manifest).open('rb') as f:
                    raw = f.read(65536)
                if label == 'Xcode':
                    value = plistlib.loads(raw)['CFBundleShortVersionString']
                elif label == 'Java':
                    value = re.search(r'^JAVA_VERSION="([^"]+)"', raw.decode(), re.M)[1]
                elif label == 'Flutter':
                    value = json.loads(raw)['frameworkVersion']
                else:
                    value = raw.decode().splitlines()[0].removeprefix('go')
                if re.fullmatch(r'[0-9]{1,4}(?:[.][0-9]{1,5}){0,3}(?:[-+][0-9.]+)?', value):
                    results[label] = '已检测 '+value
                    break
            except Exception:
                pass
    return results


def tools():
    libs = (Path('/Library'), Path.home()/'Library')
    roots = [Path('/opt/homebrew'), Path('/usr/local')]
    versions = tool_versions({
        'Xcode': [(Path('/Applications/Xcode.app/Contents'), 'Developer/usr/bin/xcodebuild', 'version.plist')],
        'Go': [(r, 'bin/go', 'VERSION') for p in roots for r in (p/'go', p/'opt/go/libexec')],
        'Flutter': [(r, 'bin/flutter', 'bin/cache/flutter.version.json') for r in
                    [Path.home()/'development/flutter', *[p/'share/flutter' for p in roots],
                     *[r for p in roots for r in (p/'Caskroom/flutter').glob('*/flutter')]]],
        'Java': [(j/'Contents/Home', 'bin/java', 'release') for lib in libs
                 for j in (lib/'Java/JavaVirtualMachines').glob('*.jdk')]})
    return '\n'.join(k+'   '+v for k, v in versions.items())+'\n探测不授予工具执行权。构建仅允许选定快照及原沙箱内的工具。'


def selected():
    p = access.BASE/'builder/snapshot.json'
    if not p.exists():
        return None
    name = json.loads(p.read_bytes())['profile']['name']
    require(re.fullmatch('[a-z][a-z0-9-]{0,39}', name))
    return name


def extension():
    if not access.policy()['extension']:
        return MISSING
    data = access.read(access.BASE/'extension-status.json')
    require(set(data) == {'version', 'time', 'ready'} and type(data['version']) is int and
            data['version'] == 1 and type(data['time']) is int and 0 <= time.time()-data['time'] < 60
            and type(data['ready']) is bool)
    return '已就绪（服务自报）' if data['ready'] else '未就绪'


def credentials():
    keys = access.read(access.BASE/'ssh-access.json')['keys']
    if not keys:
        return MISSING
    if not access.token('ssh'):
        return '已选择，未授权'
    agent = module('agent', HERE/'workspace-ssh-agent.py')
    return '已加载' if agent.list_count() == len(keys) else '未加载'


def health():
    info = optional(runtime, {})
    locked = access.locked()
    cfg = optional(access.policy, {})
    task = optional(selected, UNKNOWN)
    compatible_now = optional(lambda: compatible(info), False) if not locked else False
    version = ('匹配 v2' if compatible_now else UNKNOWN if not info or locked else '未确认，请检查 Guest v2')
    allowed = '已授权' if access.token('build', task) and task else '未授权'
    ssh_active = bool(access.token('ssh'))
    ssh = '已授权' if ssh_active else '未授权'
    clip = info.get('clipboard_mode')
    task_status = ('服务运行中' if service_running() else '服务未确认') if task else MISSING
    rows = [
        '宿主机集成    '+('紧急锁定' if locked else '可管理')+'    ·    权限文件 '+(
            '有效' if cfg else MISSING if not (access.BASE/'permissions.json').exists() else '无效，拒绝授权'),
        '面板 0.3.0    ·    Guest 维护 / 管理 '+version,
        '输入协议 v1    ·    剪贴板 / 签名 / 构建要求 v2，连接时分别校验',
        'SSH 签名    '+ssh+'    ·    凭据 '+optional(credentials),
        'Mac 账号登录    '+(('已授权' if ssh_active else '已关闭')+
                       '    ·    使用当前 Mac 用户，受 SSH 开关和专用网络控制'
                       if mac_login.approved() else '未授权'),
        '离线构建    '+(task or MISSING)+'    ·    '+allowed+'    ·    '+task_status,
        '剪贴板    '+('正在重连，传输暂停' if info.get('clipboard_reconnecting') else MODE.get(clip, UNKNOWN))+'    ·    策略上限 '+MODE.get(cfg.get('clipboard'), UNKNOWN),
        '粘贴附件    '+('可用    ·    ⌘V 直接粘贴图片或文件' if info.get('attachment_version') == 1
                         else '需更新 Guest 剪贴板组件' if 'attachment_version' in info else UNKNOWN)
        if clip in ('out', 'both') else '粘贴附件    等待重连' if info.get('clipboard_reconnecting') else '粘贴附件    未启用 Mac → VM',
        '复制到 Mac    '+('在虚拟机选中文件按 ⌘C，回到 Mac 按 ⌘V    ·    双向不筛查正文'
                        if info.get('file_copy_version') == 1 else '文件复制需配套升级 Mac 与 Guest 剪贴板')
        if clip == 'both' else '复制文件到 Mac    需开启双向共享',
        '协作服务    '+optional(extension),
        '输入通道    '+('已停用' if locked else '就绪' if info.get('private_input_channel_ready') is True else UNKNOWN),
        '专用网络    '+('租约有效' if info.get('lease_live') and optional(lease, None) else '未确认有效租约'),
        'Guest 磁盘    '+(optional(lambda: '可用 '+amount(guest(CARE+['disk'], 30)['free'])) if compatible_now else UNKNOWN)]
    return '\n'.join(rows)


def service_running():
    import fcntl
    try:
        with (access.BASE/'builder/service.lock').open('r') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except OSError:
        pass
    return False


def execute(action, arg=None):
    if action == 'health':
        return health()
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
    if action == 'tools':
        return tools()
    if action == 'sandbox':
        from worker import self_test
        developer = subprocess.check_output(['/usr/bin/xcode-select', '-p'], text=True, timeout=5).strip()
        self_test(developer)
        return '沙箱验证通过，父子进程各 9 项均被策略拒绝'
    if action in CAPS:
        require(arg in (access.MODES if action == 'clipboard' else ('on', 'off')))
        if arg != 'off':
            require(not access.locked(), 'locked')
            if action == 'ssh':
                require(access.read(access.BASE/'ssh-access.json')['keys'], 'unavailable')
            elif action == 'build':
                require_builder()
            compatible(runtime())
        before = (access.BASE/'permissions.json').lstat() if action == 'clipboard' and arg != 'off' else None
        access.change(action, arg if action == 'clipboard' else arg == 'on')
        if before:
            grant = access.grants()['clipboard']
            require(grant[1] == arg and access.token('clipboard') == grant[0], 'policy')
            stamp = (access.BASE/'permissions.json').lstat()
            require((stamp.st_ino, stamp.st_ctime_ns) == (before.st_ino, before.st_ctime_ns), 'stale')
            return dict(text='剪贴板    '+MODE[arg], stamp=[str(stamp.st_ino), str(stamp.st_ctime_ns), grant])
        label = 'SSH 签名与 Mac 账号登录' if action == 'ssh' and mac_login.approved() else CAPS[action]
        return label+'    '+(MODE[arg] if action == 'clipboard' else '已授权' if arg == 'on' else '已关闭')
    require(not access.locked(), 'locked')
    info = runtime()
    compatible(info)
    if action == 'network':
        return network(info)
    if action == 'disk':
        return disk()
    if action in ('packages', 'cleanup'):
        if not access.policy()['cleanup']:
            if action == 'cleanup':
                raise SetupError('policy', '删除权限未开启，未删除任何文件。')
            data = guest(CARE+['package-estimate'], 30)
            count = data['count']
            require(data.get('estimate') is True and type(count) is int and 0 <= count <= 128)
            return (f"只读预览    超过 30 天的 APT 候选包    {count} 个    "+amount(data['bytes'])+
                    '\n删除权限未开启。仅按文件信息估算，尚未检查归档头及占用状态。')
        if action == 'cleanup':
            require(type(arg) is str and re.fullmatch('[0-9a-f]{64}', arg), 'stale')
        data = guest(CARE+[action]+([arg] if action == 'cleanup' else []), 30)
        count = data['count']
        require(type(count) is int and 0 <= count <= 128 and re.fullmatch('[a-f0-9]{64}', data['digest']))
        summary = f"超过 30 天的闲置 APT 包    {count} 个    "+amount(data['bytes'])
        if action == 'packages' and count:
            return dict(text=summary, confirm=data['digest'])
        if action == 'packages':
            return summary+'\n没有可安全清理的安装包，未删除任何文件。'
        return summary
    if action in ('preview', 'install', 'undo'):
        if action != 'preview':
            require(access.policy()['templates'], 'policy')
        data = guest(USER+CARE+[action])
        if action == 'preview':
            require(type(data['available']) is bool)
            heading = '~/Workspace/claude-starter    '+('可新建' if data['available'] else '已存在，禁止覆盖')
            return heading+'\n\n'+'\n\n'.join(name+'\n'+content for name, content in data['files'].items())[:4096]
        require(data.get('ok') is True)
        return '模板已安装，MCP 和 Hook 示例未启用' if action == 'install' else '已撤销未改动的模板'
    raise ValueError()


def perform(action, arg=None):
    op = {'packages': 'disk', 'preview': 'templates'}.get(action, action)
    try:
        result = execute(action, arg)
        if op in access.OPERATIONS:
            if action == 'network' and ('失败' in result or UNKNOWN in result):
                access.audit(op, 'failed', 'invalid' if '失败' in result else 'unavailable')
            else:
                access.audit(op, 'ok')
        return dict(ok=True, **(result if type(result) is dict else dict(text=result)))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, PermissionError) and str(exc) in ERROR else 'unavailable'
        if op in access.OPERATIONS:
            optional(lambda: access.audit(op, 'denied' if isinstance(exc, PermissionError) else 'failed', reason))
        if isinstance(exc, SetupError):
            return dict(ok=False, text=exc.hint)
        return dict(ok=False, text=ERROR[reason]+'。请检查组件版本、权限与当前状态。')


if __name__ == '__main__':
    os.umask(0o077)
    if len(sys.argv) == 5 and sys.argv[1] == 'event':
        access.audit(*sys.argv[2:])
    elif 2 <= len(sys.argv) <= 3:
        print(json.dumps(perform(*sys.argv[1:]), ensure_ascii=False))
