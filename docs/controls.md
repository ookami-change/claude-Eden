# Claude 工作环境与权限 · 0.2.2

在 Workspace VM 应用菜单打开「Claude 工作环境与权限…」。概览按需刷新。紧急关闭也在应用菜单中独立提供。管理请求始终由 Mac 发起，默认不提供宿主机命令行。单独配对的 [Mac 账号登录](operations.md#mac-login) 允许 Guest 执行本机命令并访问该用户的文件。

## 权限和开关

新装时 `tools/install_host.py` 将[最小权限模板](../examples/permissions.example.json)放到 `~/Library/Application Support/WorkspaceVM/permissions.json`。已有环境请先按下文升级。文件保存在仓库外，由当前用户持有，权限 0600，父目录 0700。面板的「校验配置」不改写文件。

| 键 | 有效值与作用 |
| --- | --- |
| `version` | 整数 1 |
| `ssh` | 布尔值。开启前仍需按[操作说明](operations.md)选择密钥、配置专用服务 |
| `tasks` | 0 到 32 个互异的已审核任务名，匹配 `[a-z][a-z0-9-]{0,39}`。示例仅需 `["hello"]` |
| `clipboard` | 以 Mac 为参照。off 禁用，out 仅发，in 仅收，both 允许在面板显式选择任一方向或双向 |
| `cleanup` | 布尔值。关闭时只按文件元数据估算，不提供确认按钮。开启后检查归档和占用状态，每次删除都需在面板确认 |
| `templates` | 布尔值。放行安装和撤销，预览无需开启 |
| `extension` | 布尔值。允许读取本地可选状态文件，不启动服务 |

所有字段必填。缺失、未知、重复、类型错误、符号链接、多硬链接、文件过大或权限不安全均拒绝授权。只放行正在使用的功能。修改配置前先关闭对应开关，更新后校验并重新授权。关闭 SSH、构建或剪贴板不需要先通过策略校验。策略决定权限上限，面板另行签发运行授权。重启应用后剪贴板仍关闭。当前窗口会话内，若心跳超时且本机授权未变，传输暂停，重新握手后继续。旧回执及断线期间变化的内容不会自动补发。手动禁用、权限变更或紧急锁定均终止重连。SSH 和构建授权可以跨重启保留，紧急锁定会销毁全部授权。

也可在已安装的新环境以本机用户运行下列命令。勿针对未核实的环境执行。

```sh
CONTROL="$HOME/Library/Application Support/WorkspaceVM/isolated-vm/dashboard.py"
/usr/bin/python3 -IB "$CONTROL" policy
/usr/bin/python3 -IB "$CONTROL" health
/usr/bin/python3 -IB "$CONTROL" audit
```

## 功能与验证位置

| 项 | 实现 | 使用和验收 |
| --- | --- | --- |
| F01 | `src/macos/workspace-panel.h`、`src/host/dashboard.py` | SSH、构建分别开启或关闭，授权与服务运行状态分开显示。SSH 还需要有效外网租约。面板不会安装服务。单独完成 Mac 账号配对后，SSH 开关也控制登录 |
| F02 | `src/host/access.py` | 校验权限模板。改变一个类型或加入重复字段应拒绝 |
| F03 | `workspace-guest-check.py --summary`、`dashboard.network` | 核对硬件、仅回环、直连 TCP/UDP、直连 DNS、主机其他端口、内网和回环 CONNECT 拒绝。经现有网关解析域名，比较 HTTP/SOCKS 和两个地区来源与租约的出口摘要。租约过期、超时或无法检查须单列 |
| F04 | `src/builder/worker.py`、`probe.py` | 「沙箱自检」在临时目录创建独立文件和 Unix socket。父子进程各 9 项必须得到权限拒绝。可单独运行 `python3 -IB src/builder/manage.py self-test`，无需配对或实际构建 |
| F05 | `access.audit`、SSH 过滤器、构建调度器、面板 | 「审计」倒序显示最近 256 条，只有秒级时间、操作、结果、固定原因。文件 `audit.json` 原子更新，权限 0600。构建按任务记录，跳过传输轮询。检查拒绝事件中没有原始正文 |
| F06 | `src/guest/workspace-care.py` | 分类显示 Guest 文件系统及 APT、Chrome、pip、Go 缓存。清理只处理下文的安装包。确认前可取消。只读估算最多统计 128 个候选项，可能含正在使用或无效的包 |
| F07 | `dashboard.tool_versions` | 从常规安装位置的可执行文件和版本元数据识别 Xcode、Go、Flutter、Java。不执行 SDK，不下载。自定义目录可能未检测到。检测结果不会扩大 Apple 构建沙箱 |
| F08 | `snapshot.py`、`manage.py select`、`broker.py` | 在 Mac 选择多个受信项目中的一个。Guest 只能请求选中且列入权限文件的任务，详见[离线构建](offline-builder.md) |
| F09 | `workspace-panel.h`、`workspace-clipboard.py` | 独立 v2 Virtio 控制台。双方只在授权方向处理新内容，旧 SPICE 偏好不迁移。自动文本与 PNG 上限各 4 MiB。可选附件扩展 v1 使用同一方向授权，[手动粘贴](operations.md#把图片和文件贴到对话框)单批 32 MiB。用无敏感信息样本测试四种模式及重启 |
| F10 | `ClipSafe`、`Session.offer` | 双端本地拦截疑似私钥、API 令牌、Bearer、密码赋值等，Mac 还跳过隐藏和临时类型。无正文落盘。正则有误报漏报，不识别图像中文字。禁止用真实秘密测试 |
| F11 | `access.emergency`、原生控制台、签名过滤器、构建进程组、只读家目录服务 | 锁定后检查既有 SSH 连接失效、在建任务中断、编辑器输入集成和维护请求关闭、WebDAV 停止供数。重启后仍锁定。恢复后需重新授权 |
| F12 | `dashboard.health` | 汇总网络租约、磁盘可用量、输入、专用 agent 加载状态、可选服务和版本。不会尝试登录 Claude、解锁凭据或读取个人认证信息 |
| F13 | `workspace-care.py templates` | 预览后可一键安装到 Guest 的 `~/Workspace/claude-starter`。只新增独立项目，含手动技能、停用的 MCP 与 Hook 样例。存在目标时拒绝覆盖，内容或目录改变后拒绝撤销 |
| F14 | `main.m`、`workspace-console-maintenance.py`、`tools/check_runtime.py` | 维护先 hello 后执行。旧版、缺少编号或版本不匹配都不能进行新版操作。对照下列版本升级 |

## 关键边界

- 网络自检不改租约、不暂停网络。若发现普通网卡，停止主动探测。外部检测只通过既有网关访问 Cloudflare trace 和 country.is，服务可看到出口 IP。直接探针只测固定数字地址，摘要模式不发送外网直连应用负载。网关拒绝与成功域名访问合看，不能证明每个程序的 DNS 行为。自检不替代暂停恢复验收。
- 磁盘仅删除 `/var/cache/apt/archives` 顶层、超过 30 天、符合 arm64/all 包名与归档头、单链接且归 root 的普通文件。每批最多 128 个。校验目录和版本库标记、APT 锁、Linux 写租约、设备和 inode，重新计算清单摘要。文件占用时跳过，清单变化须重新预览。系统不支持租约则拒绝清理。删除不可撤销，中途 I/O 故障可能只完成部分删除。绝不递归删除源码、浏览器数据、构建缓存或用户目录。分类统计不代表可回收量。
- 只有安装模板时用 UID 1000 在同一目录暂存并原子发布。技能不会自动调用。MCP 和 Hook 保留 `.example` 后缀，命令只是占位示例。审核并自行配置后才可能启用。撤销只针对本版原样目录，手工复制到其他位置的文件保持原状。
- 可选扩展只接受同目录、相同安全权限的 `extension-status.json`。格式为 `{"version":1,"time":0,"ready":false}`，由外部服务自行写入当前 Unix 整秒。超过 60 秒、未来时间或额外字段均显示无法检查。无网络访问、命令执行或服务控制权限。
- 紧急关闭写入持久锁，阻断新请求和旧授权。构建步骤约每 200 毫秒复查并终止进程组，签名返回前复查，剪贴板在 Mac 立即停止，Guest 收不到心跳约 5 秒后失效。已交付数据、已完成签名、已建立的远端登录、系统挂载缓存及 Guest 已接收的命令无法追溯撤销。守护进程可留在空闲状态。基础虚拟键鼠、状态、关机、本机解锁及独立外网出口保留。只需切断外网时使用「暂停 Workspace 联网」。
- 无法打开面板时可用 `/usr/bin/python3 -IB "$CONTROL" emergency`，解除用 `restore`。解除只恢复维护及私有输入等基础能力，WebDAV 需人工重新启动。不要直接删除锁文件。审计文件由当前用户控制，不提供防篡改保证。

## 从旧版升级与回退

1. 先确认备份可用，保存工作，停用旧签名、构建和 WebDAV。旧服务不会识别新锁。保留旧应用、宿主机脚本、策略和磁盘的配套副本。
2. 用匹配旧 Guest 的宿主机更新 Guest，按[维护升级](operations.md#维护协议升级)分块传送。除维护脚本外，更新 `src/guest` 的检查、管理、剪贴板、SSH 脚本到 `/usr/local/lib/`，更新同名 systemd 单元。准备 `python3-gi` 和 `gir1.2-gtk-3.0`，停用旧 SPICE 通道。最后替换维护脚本，不在旧宿主机下重启它。
3. 正常关闭 VM，按[维护规程](operations.md#升级或修改配置)成套更新 arm64 应用和宿主机脚本，含 `install_host.py` 列出的独立探针文件。为新增权限文件使用全关闭模板。禁止用新安装工具覆盖旧环境。维护、管理、剪贴板、签名桥和 SSH 构建帧使用 v2，输入仍为 v1。旧构建客户端要重新 pair 并核对原公钥，重新 start 后再授权。
4. 在测试实例重新验收组件哈希及暂停恢复。逐项复核输入、剪贴板、签名、真实双端构建与紧急锁定。失败时先停机，整体恢复配套备份。勿关闭协议校验或绕过原有验收记录。

### 兼容旧安装的离线暂存

已核对基础版本、应用标识、固定网关和输入端口的维护者可用 `python3 tools/build_panel_upgrade.py PROFILE INSTALLED_APP OUTPUT` 从已发布提交编译。工具验证现有签名，只继承应用元数据与图标，在全新目录生成签名应用、host 与 guest。不会修改安装、启动虚拟机或授予任何权限。示例本地配置如下，实际值请从已核实的原安装获取，勿提交到仓库。

```json
{"directory":"SampleVM","input":"org.example.input","proxy":20191,"gateway":20192,"country":"JP","file_receiver":false}
```

仅在原 Guest 已有经过核对的 `workspace-file-receive` 时可启用文件兼容选项。该选项用于打开文件管理器及复制文件夹到 Workspace，含文件夹的选择仍需逐批确认。文件夹内只处理普通文件，每批最多 200 个、32 MiB，递归时跳过隐藏项。文件内容不做凭据检测。面板用独立的 `workspace-panel-check.py` 保留旧验收入口。专用 SSH 开关改用权限文件与新授权，原开关状态需在验证后按需恢复。升级记录需注明远端提交、版本、备份和验收范围。
