# Workspace Isolated VM

Apple Silicon Mac 上的独立 Linux 工作环境参考实现：虚拟机不配置普通网卡，通过固定的虚拟套接字、专用代理和短期联网授权访问外网。可以单独暂停 Workspace，宿主机继续使用原来的网络。

This is a source-only reference for a no-NIC Linux workspace on Apple Silicon macOS, with a dedicated pinned egress, a fail-closed network lease, native input integration and optional selected-key SSH signing.

> **发布范围**：通用源码、配置模板、构建工具和验收方法。不是预装账号的镜像，也不是“免封号”或匿名保证。首次从零安装仍需在目标 Mac 上完成运行验收；源码测试通过不等于你的节点、系统版本、账号及扩展已经通过验收。

## 能力与边界

| 部分 | 实现 |
| --- | --- |
| 虚拟机 | Apple Virtualization.framework；ARM64 Linux；4 CPU / 6 GiB / 32 GiB 稀疏磁盘；无网卡、无共享目录 |
| 外部网络 | Guest loopback → 固定 Virtio socket → 宿主机 IPv4 网关 → 独立 Mihomo Hysteria2 单节点 |
| 出口检测 | HTTP、SOCKS 和两个国家查询来源必须一致；示例目标为 SG，可自行配置 |
| 失效处理 | 节点失败、暂停、进程退出或租约过期时停止专用联网；没有 DIRECT 回退 |
| DNS / UDP / IPv6 | DNS 经通道内 TLS DoH；只转发公开 IPv4 TCP；拒绝 UDP associate、IPv6 目标及私网目标 |
| 输入 | Mac 输入法提交、常用 ⌘ 快捷键映射、触控板/鼠标区分、可调滚轮倍率 |
| 剪贴板 | 可选双向文字/图片共享；公开版默认关闭，可以从菜单开启 |
| SSH | 可选、默认关闭；只共享明确选择的 Ed25519 公钥和签名能力；私钥留在 Mac |
| 验收 | 网络技术验收、物理输入验收、应用账号验收分别记录；安装成功不冒充登录成功 |

宿主机上的 Clash、Mos、DNS、PF、Little Snitch 和日常应用不由这些脚本配置。若宿主机已有 TUN/VPN 接管流量，它仍可能影响专用节点的底层连通性。详细边界见 [安全说明](SECURITY.md)。

## 从哪里开始

1. [架构和信任边界](docs/architecture.md)：先理解无网卡、网络租约、维护通道与 SSH 的区别。
2. [从零搭建](docs/setup.md)：准备官方镜像、节点、构建宿主机应用、启动全新虚拟机。
3. [浏览器、Desktop、CLI 和扩展](docs/applications.md)：按供应商当前官方方式安装，在虚拟机内登录。
4. [分项验收](docs/validation.md)：检查直连隔离、暂停恢复、原生沙箱和真实设备输入。
5. [日常使用与更新](docs/operations.md)：启动、关闭、暂停、SSH 开关，以及组件变化后的复核。
6. [脱敏和发布检查](docs/publication.md)：如何复用本仓库而不把自己的配置传上 GitHub。

基本构建检查（不会安装、启动虚拟机或修改网络）：

```sh
git clone https://github.com/ookami-change/workspace-isolated-vm.git
cd workspace-isolated-vm
python3 -m unittest discover -s tests -v
python3 tools/check_publication.py
# 仅 Apple Silicon Mac；需要 Xcode Command Line Tools
python3 tools/build_app.py
```

完整安装需要你自己的节点、证书指纹、官方 Ubuntu ARM64 文件和 Mihomo 可执行文件。模板里的地址、凭据和校验值故意不可用，工具会拒绝直接使用模板。

## 目录

```text
src/macos/       原生 VM 窗口、输入适配、虚拟套接字及租约执行
src/host/        专用代理控制器、网关、监测、状态和可选 SSH 过滤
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
