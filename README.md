# Workspace Isolated VM

**Claude 防泄露安全屋：固定出口、断线保护，兼顾 Mac 日常操作习惯。**

面向 Claude 网页、Desktop、Claude Code CLI 与 Chrome 扩展的 Apple Silicon Mac 隔离工作环境。把这些入口放进同一台 Linux 虚拟机，通过专用节点统一出口，降低代理失效、应用绕过代理等情况造成的意外 IP 泄露风险。

从虚拟机网络配置开始限制联网路径：不配置普通网卡，外网只能经过专用通道，没有直连回退。保留 Mac 中文输入、常用 ⌘ 快捷键与触控板操作；可按需开启文字、图片和文件双向剪贴板。SSH 签名通道无需把私钥复制到虚拟机。

A source-only isolated workspace for Claude on Apple Silicon macOS: a no-NIC Linux VM with dedicated pinned egress, a fail-closed network lease, a pause switch, native Mac input, optional two-way text, image and file sharing through the clipboard and selected-key SSH signing without copying private keys into the VM.

> **发布范围**：通用源码、配置模板、构建工具和验收方法。不是预装账号的镜像，也不是“免封号”或匿名保证。首次从零安装仍需在目标 Mac 上完成运行验收；源码测试通过不等于你的节点、系统版本、账号及扩展已经通过验收。

## 0.3.0 的工作环境面板

从应用菜单打开「Claude 工作环境与权限…」，检查出口、磁盘、输入及组件版本，管理 SSH、离线构建和双向剪贴板。高权限集成默认关闭。开启共享后请自行核对内容，文字和文件不做凭据扫描。首次使用和旧版升级请先看[权限、工具与验收](docs/controls.md)。

## 项目特点

| 特点 | 作用与实现 |
| --- | --- |
| 多个入口，统一出口 | 在虚拟机中使用网页、Desktop、CLI 和 Chrome 扩展，经独立 Mihomo Hysteria2 单节点联网；示例目标为 SG，可自行配置 |
| 无网卡隔离 | Apple Virtualization.framework 运行 ARM64 Linux；无普通网卡、无共享目录；绕过代理的应用无法获得备用直连路径 |
| 固定节点与出口核验 | 绑定节点地址和证书指纹；HTTP、SOCKS 出口 IP 必须一致，两个国家查询来源均须符合目标地区，检测通过才续租联网授权 |
| 断线保护 | 节点失败时连接失败，不切换其他节点或 DIRECT；专用通道退出、暂停或租约过期时停止转发；监测进程停止后最多保留至当前租约截止 |
| 出口状态浮标 | 窗口实时显示通过核验的出口地区、暂停或授权过期状态，不展示原始 IP 和错误日志 |
| 一键暂停 | 单独暂停 Workspace 外网，保留虚拟机窗口和本地输入通道；不改宿主机日常分流规则 |
| [Claude 完成提醒](docs/operations.md#claude-完成提醒) | 可选。虚拟机在后台时，本地 Desktop Code 从进行中转为完成待查看或等待输入时让 Dock 图标短暂跳动，切回窗口清除圆点 |
| DNS / UDP / IPv6 收口 | DNS 经通道内 TLS DoH；只转发公开 IPv4 TCP；拒绝 UDP associate、IPv6 目标及私网目标 |
| 保留 Mac 输入习惯 | 宿主机中文输入法提交、常用 ⌘ 快捷键映射、触控板/鼠标区分、可调滚轮倍率 |
| 输入保护 | 中文输入没有收到确认时提示，拦截中键误粘贴，保留其他侧键 |
| 剪贴板与附件 | 开启后自动共享文字和图片。选中文件后按 [⌘C，切到另一端按 ⌘V](docs/operations.md#把图片和文件贴到对话框)，支持 Finder、虚拟机文件管理器和接受附件的输入框 |
| SSH 私钥留在宿主机 | 可选、默认关闭；只允许列出明确选择的 Ed25519 公钥并请求签名，虚拟机不接收私钥 |
| [可选 Mac 账号登录](docs/operations.md#mac-login) | 高风险，默认未安装。单独配对后可在当前 Mac 用户下执行命令，会扩大 Guest 信任范围 |
| 可选宿主机离线构建 | 通过独立 SSH 密钥请求已核准的本机任务，断网构建、签名验包，Guest 只收到结构化回执。默认关闭 |
| 源码与分项验收 | 提供通用源码、配置模板、构建和搭建工具；网络、真实输入设备及应用账号分别验收 |
| 只读查看虚拟机家目录 | 宿主机经管理通道逐文件读取 `/home/browser`，以只读 WebDAV 挂载；不给虚拟机共享目录 |

SSH 签名集成转发的是**签名请求与结果**，用于 SSH 身份认证；它不提供私钥导出或通用加密接口。开启后，虚拟机可以用所选密钥的身份认证，因此应只选择确实需要授权的密钥。

虚拟机默认配置为 4 CPU / 6 GiB 内存 / 32 GiB 稀疏磁盘。以上出口保护覆盖虚拟机内的应用；宿主机上另行运行的客户端不在此范围内。

宿主机上的 Clash、Mos、DNS、PF、Little Snitch 和日常应用不由这些脚本配置。若宿主机已有 TUN/VPN 接管流量，它仍可能影响专用节点的底层连通性。详细边界见 [安全说明](SECURITY.md)。

## 从哪里开始

1. [架构和信任边界](docs/architecture.md)：先理解无网卡、网络租约、维护通道与 SSH 的区别。
2. [从零搭建](docs/setup.md)：准备官方镜像、节点、构建宿主机应用、启动全新虚拟机。
3. [浏览器、Desktop、CLI 和扩展](docs/applications.md)：按供应商当前官方方式安装，在虚拟机内登录。
4. [分项验收](docs/validation.md)：检查直连隔离、暂停恢复、原生沙箱和真实设备输入。
5. [日常使用与更新](docs/operations.md)：启动、关闭、暂停、SSH 开关，以及组件变化后的复核。
6. [宿主机离线构建](docs/offline-builder.md)提供通用示例、部署方法和撤销步骤。它与 SSH 密钥签名共享相互独立。
7. [脱敏和发布检查](docs/publication.md)：如何复用本仓库而不把自己的配置传上 GitHub。

基本构建检查（不会安装、启动虚拟机或修改网络）：

```sh
# 在已检出的仓库根目录运行
python3 -m unittest discover -s tests -v
python3 tools/check_publication.py
# 仅 Apple Silicon Mac；需要 Xcode Command Line Tools
python3 tools/build_app.py
```

`tools/build_app.py` 使用 `src/macos/AppIcon.png` 生成 Dock 图标。构建结果留在本机，不随仓库发布。

完整安装需要你自己的节点、证书指纹、官方 Ubuntu ARM64 文件和 Mihomo 可执行文件。模板里的地址、凭据和校验值故意不可用，工具会拒绝直接使用模板。

## 目录

```text
src/macos/       原生 VM 窗口、输入适配、虚拟套接字及租约执行
src/host/        专用代理控制器、网关、监测、状态和可选 SSH 过滤
src/builder/     可选 SSH 构建端点、受信输入快照、沙箱、回执与管理工具
src/guest/       Linux 代理桥、维护/输入/剪贴板通道、systemd 单元和启动器
tools/          本地配置生成、镜像组装、编译、安装、检查和发布扫描
examples/       无真实凭据的模板
tests/          配置、网络边界、SSH、完整性、归档及原生输入测试
docs/           搭建、维护、验收与发布说明
```

宿主机默认状态目录为 `~/Library/Application Support/WorkspaceVM`，应用为 `~/Applications/Workspace VM.app`。端口为 `18791` 和 `18792`。仓库不会自动读取或迁移已有环境。

本次源码整理在 Apple Silicon Mac 上通过 Python 测试、原生应用编译/签名和本地合成输入测试；具体结果见 [验收范围](docs/validation.md)。不分发二进制和 VM 磁盘。协议和组件依赖各自的官方说明：[Apple Virtualization](https://developer.apple.com/documentation/virtualization)、[Ubuntu Cloud Images](https://cloud-images.ubuntu.com/releases/noble/release/)、[Mihomo](https://github.com/MetaCubeX/mihomo)。

## 许可

仓库中的原创代码按 [MIT](LICENSE) 发布；外部依赖保留各自许可，见 [NOTICE](NOTICE)。
