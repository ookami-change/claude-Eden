# 日常使用和维护

下面的路径属于本参考实现，不要改成另一套正在使用的环境来试验。

## 开启、暂停、关闭

```sh
# 打开窗口并验证专用出口
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" launch
# 只看状态，不启动或修改网络
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" status
# 保留 Guest 窗口和进程，断开专用外网
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" pause
# 恢复时先检查完整性、节点及出口，再签发租约
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" resume
# 请求 Guest 正常关机；应用退出时一并暂停专用网络
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" stop
```

Manager 和 Pause 应用调用相同控制器。Pause 后 VM 不能回退到直连，但宿主机日常网络继续按原有方式工作。重启使用正常 `stop`，确认 `status` 中已停止，再 `launch`；不要在未保存内容或无痕会话中无提示重启。

## 输入与剪贴板

在[权限文件](controls.md)将 `clipboard` 设为 `both`，再从「输入 → 双向剪贴板…」点「开启双向共享」。默认关闭，重启应用后需重新开启。文字和图片自动共享，单项最多 4 MiB。新版双端不筛查正文，复制凭据前请先关闭共享。

### 把图片和文件贴到对话框

- **Mac 到虚拟机**　在 Finder 选中普通文件按 **⌘C**，或复制一张图片。点击虚拟机文件管理器的目标目录或 Claude 输入框，按 **⌘V**。图片在支持图片的输入框里作为 PNG 粘贴。等附件出现后再切换焦点。
- **虚拟机到 Mac**　在虚拟机文件管理器选中文件，按 **⌘C**。等窗口标题栏提示「文件已复制」，切到 Finder 目录或支持文件的聊天框按 **⌘V**。虚拟机里按 Ctrl+C 或右键复制文件仅改变虚拟机本地剪贴板。
- **传输中断**　重新复制。换焦点、键鼠输入可取消尚未发出的快捷键。传输时 Mac 上新复制的内容优先。断线重连后不重放旧批次。直接粘贴不弹接收确认，也不按发送键。网站可能在粘贴时就上传附件，目标应用另有格式和大小限制。

每批最多 200 个普通文件、合计 32 MiB。手动粘贴图片按 PNG 大小计算。隐藏文件、符号链接和目录不走双向文件通道。保留旧目录导入组件的安装可继续单独确认导入文件夹。临时副本由接收端保留约 10 分钟，每端最多 12 批或 128 MiB。请及时粘贴到要保存的位置，已保存的文件由目标应用管理。

面板需显示「文件可双向复制」。新旧版本混用只提供双方都支持的功能。原有 Mac 到虚拟机附件扩展为 `attachments=1`，反向复制另需 `fileCopy=1`。未协商反向复制时保持旧版文字检测行为。升级时配套更新 Mac 应用、面板脚本和 Guest 剪贴板服务。

常用 ⌘ 编辑/浏览器组合键映射为 Linux Ctrl；终端复制/粘贴使用 Ctrl+Shift。⌘Q/H/M 保留 macOS 行为，带 Option/Control 的组合键不统一改写。Mac 中文输入法提交已确认文字，经专用输入通道传入，不借用剪贴板。成对标点附带的光标移动会等文字写入后再执行，使光标落在两个符号中间。应用特有快捷键需单独适配。

## Claude 完成提醒

安装可选组件后，勾选 Mac 虚拟机应用菜单的「Claude 任务完成时提醒我」。切到别的应用继续工作，收到完成信号时 Dock 图标会短暂跳动并显示圆点。切回应用或关闭开关即可清除。五秒内的多个信号合并，窗口程序在前台、无窗口运行、关闭中或旧版锁定时不提醒。系统的 Dock 动画设置可能影响可见效果。

- 仅跟踪本地 Claude Desktop 的 Code 会话。先观察到正在工作，再确认有新完成的任务待查看（蓝点）或等待你处理（黄点）。等待状态包括需要输入或批准。连续三秒状态稳定后才提醒，同一轮只提醒一次，恢复工作后才能再次提醒。首次启动不补报，灰色进行中、单条消息、自动继续、旧结果、独立终端和普通聊天不触发。
- Guest 以普通用户身份将活动进程状态与本地会话索引关联。只有新的完成计数、任务边界和本轮结果一致，且没有继续执行标记时，空闲才能算作完成。忙碌期间即使有新回复也不提醒。独立的等待输入状态可以直接转为黄点。
- 根据状态字段判断，不截图或读取聊天记录。会话索引可能含标题与摘要，脚本只在 Guest 内存中处理，既不记录也不转发。Mac 只收到固定字节。能写设备的 Guest 进程也能触发图标，提醒本身不证明任务成功。
- 桌面版没有向本组件提供已渲染圆点的直接接口。依赖本地版本的状态格式，界面与索引可能不同步。无法匹配会话、进程已退出、工作时间太短未被采样或格式改变时可能漏报，保持静默。旧主机缺少端口时不排队。

### 安装和撤销

宿主机需要支持 completion.v1。已有该通道时只需更新 Guest 用户服务。用 `tools/build_panel_upgrade.py` 暂存时，可选文件放在独立的 `completion/` 下，源码对应 `src/guest/completion/`。普通升级和新建 seed 均不会自行启用观察服务。通过受信维护通道将需要的文件装入 Guest。各文件使用 root 归属和 0644 权限，父目录由 root 管理。先核对原路径不存在，遇到同名文件或符号链接停止并复核。

| 文件 | Guest 目标目录 | 用途 |
| --- | --- | --- |
| `workspace-completion.py` | `/usr/local/lib/` | 会话状态观察器，使用系统 Python 运行 |
| `80-workspace-completion.rules` | `/etc/udev/rules.d/` | 只允许 browser 写入专用端口 |
| `workspace-completion.service` | `/etc/systemd/user/` | 在专用单用户 VM 内用 `systemctl --global enable workspace-completion.service` 启用 |

从旧提醒组件升级时，先核实并备份三个组件及旧版 `/etc/claude-code/managed-settings.d/80-workspace-completion.json`。只移除与原版完全一致的这一个 Stop 钩子片段，保留用户原有钩子。旧会话缓存的 `--stop` 调用没有动作。新版不再注册通知服务。更新文件后以 browser 执行 `systemctl --user daemon-reload` 与 `systemctl --user restart workspace-completion.service`，无需重启 Claude。

安装到已启动的新主机时，在 Guest 内执行 `udevadm control --reload-rules`，只对专用设备执行 `udevadm trigger --action=add /dev/virtio-ports/org.workspacevm.completion.v1`，或下次启动时生效。等待设备归属变为 browser 且权限为 0200。进入桌面会话后检查观察服务。Mac 控制状态的 `completion_version`、`completion_enabled` 和 `completion_pending` 分别代表通道版本、提醒开关和待查看标记。

撤销时先关闭应用菜单开关。在 Guest 用户会话停止本次安装的接收器，使用 `systemctl --global disable workspace-completion.service` 取消启用。只删除与安装记录哈希一致的本次新增文件。正常重启后核对设备权限及原配置。若使用固定组件校验清单，安装和撤销时均应配套复核清单。

## 可选 SSH 签名共享

只选择真正需要暴露给 Guest 的现有 Ed25519 密钥。共享等于允许 Guest 用该身份认证；不会自动复制 `~/.ssh/config`、known_hosts、私钥或跳板机列表。

在首次网络验收之前配置。先在独立权限文件中明确允许 `ssh`，示例路径必须换成自己的。

```sh
python3 tools/configure_ssh.py --key "$HOME/.ssh/selected_workspace_key"
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/workspace-ssh-agent.py" enable
python3 tools/guest.py -- /usr/bin/runuser -u browser -- env SSH_AUTH_SOCK=/run/workspace-ssh/agent.sock ssh-add -l
```

不生成 SSH 私钥；使用对应的 `.pub`。当前自动加载器不提供交互式私钥解密流程，加密私钥的解锁/Keychain 集成需要自行扩展并测试，不能把加载失败当成密钥可用。不要为使用本工具而自动删除私钥密码。

暂停/查看共享：

```sh
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/workspace-ssh-agent.py" disable
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/workspace-ssh-agent.py" status --human
```

Guest SSH 配置指定受限 agent 与专用代理，默认 `ForwardAgent no`。首次 SSH 主机指纹必须从可信渠道核对。第三方程序需要 agent 时，在 Guest 自行设置 `SSH_AUTH_SOCK=/run/workspace-ssh/agent.sock`。SSH 开关与外网暂停是不同开关，两者都要满足才能正常使用。

## 只读查看 Guest 家目录

在虚拟机已经运行、管理套接字可用时，于安装目录执行。默认挂到 `~/Library/Application Support/WorkspaceVM/guest-home`，只读。

```sh
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-home-export.py"
```

这不会给 Guest 增加共享目录。停止该进程后，宿主机上的只读视图随之断开。

## 经 TCP 到达固定节点

`udp_tcp_bridge.py` 只做数据报搬运。服务端参数是操作者自己的转发地址和唯一的节点地址；客户端把本地 UDP 端口接到该 TCP。不要把真实节点、跳板或证书写进仓库。专用内核的节点配置仍只有一条，证书校验保持打开。

## 升级或修改配置

1. 正常关闭 VM，单独备份整个私有状态目录和应用；备份含凭据，放在自己的受保护存储。
2. 记录已使用的 Git 提交、目标提交、变更文件及原因。检查 `git diff`；只从核对过的源码更新应用/脚本。安装工具不自动覆盖已有环境。
3. 节点、证书或 SSH allowlist 等变化后先复核语义。不要因为哈希不匹配就把全部当前文件“重新盖章”，不要设置一个永远返回 true 的就绪检查。
4. 使用 `tools/check_runtime.py --pause-test` 生成新报告和候选。它要求已安装宿主机/Guest 代码与当前检出的源码一致；更新 Guest 文件用小块维护传输，保留原文件作回退。
5. 查看候选与旧 `ready.json` 的差异后，使用具体候选 SHA-256 调用 `record_acceptance.py`。候选超过 15 分钟或文件已变化会被拒绝。旧基线会保留在私有目录。

正常入口不能用于绕过失效的完整性基线。需要维护启动时，在已确认变更范围、保留备份后，由操作者从本地已审查的管理模块调用 `prepare()` 并启动已验证的原生 VM；这属于可信管理操作，不是日常“强制通过”按钮。先用空账号/离线页面复核，完成第 4、5 步后恢复正常入口。

如果提示 `Components changed`，括号后的文件就是需要审查的对象；缺少技术基线会显示另一种原因。网页登录、套餐或扩展权限失败不应被当作组件被修改。

## 维护异常与回退

- 维护请求超时：先等当前请求结束并查看 VM 状态；不要连续并发 RPC。确认没有运行中的传输后再考虑正常重启。
- 镜像首次安装失败：保留错误日志和原磁盘；安装器拒绝重复格式化非空文件系统。检查新环境后重新创建一套空工作目录，而不是覆盖已有工作。
- 节点或证书失效：只暂停 Workspace，重新核对提供者配置。不要触碰日常 Clash、DNS 或全机防火墙。
- 还原：在 Guest 停止后恢复同一份应用、配置、镜像与验收记录；不要用新代码配旧哈希。
- 移除：先停止 VM、暂停通道、关闭 SSH agent，再移走本项目独立应用、LaunchAgent 和状态目录。确认备份后由本人删除；仓库没有自动全机清理脚本。

## 维护协议升级

0.2.0 升级请同时完成[组件配套升级](controls.md#从旧版升级与回退)。新版本的宿主机先握手确认 v2，再为每条维护请求分配编号，Guest 在成功、时钟同步和错误回复中都带回此编号。超时后旧回复会被过滤。新宿主机不会接受没有编号的旧回复。全新安装时由镜像工具安装与宿主机匹配的服务。

已有虚拟机应先备份磁盘并保存工作。使用**仍能与旧 Guest 通信的旧版宿主机**启动目标虚拟机，确认维护接口和目标实例正确后，在新版仓库根目录执行一次以下更新。此命令只替换来宾中的维护脚本，已有进程在下次开机时加载新脚本。

```sh
python3 -B -c "from tools.guest import put; put('src/guest/workspace-console-maintenance.py', '/usr/local/lib/workspace-console-maintenance.py', 0o700)"
```

正常关闭 Guest，按项目构建步骤更新宿主机应用，保留虚拟机磁盘和运行配置。启动后用 `python3 tools/guest.py -- /usr/bin/true` 检查结果带有数字 id 且 exit_code 等于 0。若已先换成新宿主机且维护请求超时，先恢复旧版应用完成上述升级。不要通过开放网络 SSH 来恢复管理通道。

## 窗口提示

浮标每两秒读取本机状态和现有网络租约，以租约内已核验的地区显示出口，无需额外发起网络查询。灰色为主动暂停，橙色表示检查中、未授权或过期。租约失效时不会沿用历史成功记录。鼠标点击可穿透浮标。中键按下、拖动和释放都不会转发，避免将 X11 主选择区内容意外插入对话。输入缺少回执时先核对实际内容再重试。

### 旧安装中宿主机应用复用了 VM 端口时

若宿主机应用的启动器指向 VM 代理，关机清理进程也会切断这些应用的连接。新安装应给 VM 预留独立代理。已复用端口的旧版可使用 `tools/split_legacy_proxy.py BASE OUTPUT VM_PORT VM_DNS_PORT LABEL` 离线生成迁移材料。仅适用于具有匹配组件哈希、单节点、回环混合端口、固定 DNS 监听与 Unix 控制接口的受核对旧版。工具不安装、不加载服务。输出含本机配置，放在私有目录，禁止提交。

1. 保留宿主机应用的原代理端口、配置、进程和启动器。按需为当前用户注册生成的独立 LaunchAgent。它核对原内核、配置及沙箱哈希，等待已存在的同一进程退出，此后由 launchd 维持服务。监听者不符时拒绝启动。仅在需要登录后持续联网时注册。
2. 备份并复核后，为 VM 切换独立配置、端口、DNS 监听、控制套接字和控制器。先撤销旧租约并停止 VM 转发与监测，勿调用仍共享代理的旧停止入口。面板升级配置中将 `vm_core` 指向 VM 新代理，`proxy` 保留 Guest 和 VSock 原端口。两边可使用同一个固定上游，各自建立连接。共同上游和物理网络故障仍会影响两边。
3. 检查 VM 沙箱禁止访问宿主应用代理。验证暂停、关机时 VM 转发及其代理均退出，宿主代理 PID、HTTP 和 SOCKS 请求连续可用。复核完整性及固定出口后恢复 VM。回退应用时保留已验证的分离配置，勿把旧共用 PID 恢复给 VM。

<a id="mac-login"></a>
## 可选的 Mac 账号登录

默认没有配对。**仅适用于完全信任的虚拟机。** [安全说明](../SECURITY.md)列出对文件、凭据和隔离的影响。只需固定构建时，优先采用[受信快照](offline-builder.md)。登录与「开启构建」无关。

1. 先安装、核验同版宿主机组件和 v2 Guest，配置 SSH 签名桥，确认专用出口及网络隔离正常。检查两个系统自带的 OpenSSH。使用对应安装端口的 `src/guest/workspace-mac.py`，经受信维护通道放到 Guest 的 `/usr/local/bin/workspace-mac`，由 root 持有，模式 0755。兼容版暂存工具在输出顶层提供匹配的 `workspace-mac`，不会自动安装。
2. 在 Mac 的已核验版本目录运行 `/usr/bin/python3 -IB tools/pair_mac_login.py --allow-current-user`。非默认布局须额外指定经核实的 `--runtime`。只交换公钥。既有配对不会被替换。失败后先检查两端目录，再决定是否归档或重新配对。
3. Mac 面板中开启 SSH。在 Guest 运行 `workspace-mac 'pwd'`，也可用 `ssh -F /home/browser/.local/share/workspace-mac/config workspace-mac 'pwd'`。必须提供非交互式命令。客户端禁用个人代理与端口转发，固定服务器公钥。Mac 在专用网关的已连接套接字上调用系统 OpenSSH，禁用密码、管理员登录、TTY 和转发。不会开启系统远程登录或新增 SSH 监听。网关保持网络沙箱，仅把已认证连接经私有 Unix 套接字交给同版专用 SSH 服务。该服务核对网关进程、回环端口、授权和租约，系统 sshd 独立执行预认证沙箱。登录命令可使用 Mac 账号的网络和文件，环境和可用路径可能与桌面终端不同。登录审计记录连接和撤权，不记录完整命令和输出。
4. 「关闭 SSH」同时停用登录与签名。紧急关闭会撤销当前授权。恢复后仍需主动开启 SSH，VM 网络暂停时登录不可用。单独取消账号配对许可用 `/usr/bin/python3 -IB tools/pair_mac_login.py --revoke`，保留两端配对文件以供复核。撤销后重新开启 SSH 不会恢复登录。两端目录为 Mac 私有安装目录下的 `mac-login` 和 Guest 的 `~/.local/share/workspace-mac`。
