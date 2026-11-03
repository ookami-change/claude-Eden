# 从零搭建

这是一套需要逐阶段核验的参考流程。不要把旧运行目录、登录资料或已有 VM 磁盘复制到新机器。以下命令均在仓库根目录执行，除非注明“虚拟机内”。

## 1. 准备工具

宿主机为 Apple Silicon Mac，构建最低目标为 macOS 15。需要 Xcode Command Line Tools、Python 3（工具开发测试使用 3.9+）、Git、`zstd` 和 `libzstd`。脚本在 macOS 使用系统 Python 执行已安装控制器；请先确认 `/usr/bin/python3` 可用。用 Homebrew 安装 zstd 时，其动态库会自动从 `brew --prefix zstd` 查找。

至少为 Guest 留出 6 GiB 内存和 32 GiB 磁盘增长空间；种子、下载和组装文件还需要额外空间。不要在已有 VM 运行目录上试验。

```sh
python3 -m unittest discover -s tests -v
python3 tools/build_app.py
```

这里只在 `dist/` 生成本地签名应用，不安装、不打开。没有 Developer ID 公证；跨机器分享时让接收方从源码自行编译。

## 2. 准备专用内核与节点

从 [Mihomo 官方 release](https://github.com/MetaCubeX/mihomo/releases) 获取 macOS ARM64 可执行文件，验证发布方校验信息；如压缩包校验值覆盖压缩文件，先验证包，再对解压后的二进制计算 SHA-256 供安装工具核对。仓库不附带任何第三方二进制。

```sh
python3 tools/install_host.py \
  --mihomo /absolute/path/to/verified-mihomo \
  --mihomo-sha256 REPLACE_WITH_VERIFIED_BINARY_SHA256
python3 tools/configure_node.py
```

安装目录固定为 `~/Library/Application Support/WorkspaceVM`；已有同名安装会被拒绝覆盖。控制应用默认装到 `~/Applications`；若日常环境已有 `Workspace Manager.app` / `Workspace Pause.app`，会使用带 `VM` 后缀的名字。

交互输入自己节点的公网 IPv4、单个 UDP 端口、SNI、预期国家（默认 SG）、证书 SHA-256 和密码。密码不回显、不放入命令参数。也可以用 `--input /absolute/path/node.local.json` 读取仓库外、0600 权限的私有 JSON；字段参照 `examples/node.example.json`。工具拒绝示例地址、示例密码和占位指纹。

证书指纹通过可信渠道向提供者取得或核验，参照 [Mihomo TLS 配置](https://wiki.metacubex.one/en/config/proxies/tls/)。不要使用 `skip-cert-verify: true` 解决证书失败。需要端口跳跃、节点自动切换或协议不同的用户，应先修改并测试控制器的约束，而不是填入不兼容订阅。

## 3. 准备官方 Linux 文件

从固定的 Ubuntu 24.04 ARM64 发布目录选择材料，保存对应签名、校验清单和版本信息。不要混合不同内核版本。

| 输入 | 来源与要求 |
| --- | --- |
| `rootfs` | [Ubuntu Minimal ARM64 root tar.xz](https://cloud-images.ubuntu.com/minimal/releases/noble/release/)；也可使用同系列 server root tar.xz |
| `kernel` | [Ubuntu Server unpacked](https://cloud-images.ubuntu.com/releases/noble/release/unpacked/) 的 arm64 vmlinuz-generic |
| `initrd` | **与上述 kernel 同一发布目录**的 arm64 initrd-generic；minimal 的 unpacked 目录不一定提供 initrd |
| `kernel_modules` | Ubuntu 官方 ARM64 软件仓库中与 initrd **完全相同内核版本**的 linux-modules `.deb`，包含 Virtio socket 和 uinput 驱动 |

先按照 Canonical 的签名校验流程验证 `SHA256SUMS.gpg`，再使用对应清单中的 SHA-256。`.deb` 从已验证 Ubuntu apt 元数据取得：在可信 Ubuntu ARM64 环境中确认 `apt-cache show linux-modules-<内核版本>` 的 `Version`、`Filename`、`SHA256`，用 `apt download` 下载同一包；不要只信随文件复制来的未知校验值。内核版本可由官方 manifest/发布信息和解开的 initrd 模块目录核对，工具还会比对 initrd 与 `.deb` 的模块版本。

将 `examples/artifacts.example.json` 复制到仓库外，填入四个本地文件路径和已验证 SHA-256。工具不会下载或猜测最新版，也不会把模板占位符当作通过。

```sh
python3 tools/prepare_image.py /absolute/path/artifacts.local.json
```

组装器只读取 Ubuntu 文件，提取安装器所需的 ELF 依赖，创建包含通用脚本的 NoCloud ISO 和一个全新的稀疏磁盘。真正的格式化只发生在 Guest 中的 `/dev/vda`，并拒绝已有文件系统。不会挂载或格式化宿主机磁盘。组装目录已存在或中途失败时，检查保留的文件；不要删除已有 VM 来“重试”。

## 4. 首次空环境启动

```sh
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" bootstrap
```

需要完全后台运行时加 `--headless`。初次启动会经专用出口安装 Xorg/Openbox、输入及剪贴板代理；默认只打开终端，不自动安装或登录第三方账号。`bootstrap` 只允许未安装、未验收的新虚拟机。

宿主机检查进度：

```sh
python3 tools/guest.py -- /bin/systemctl is-active workspace-maintenance.service workspace-proxy.service
python3 tools/guest.py -- /usr/bin/test -f /var/lib/workspace-setup-complete
python3 tools/guest.py -- /usr/bin/tail -n 30 /var/log/workspace-setup.log
```

维护请求是串行的；文件传输使用 `tools/guest.py` 的 `put()`，每块 4096 字节。不要把整个镜像或大文件塞进一条 JSON RPC。超时后先看状态与日志，避免连续启动/重启。

## 5. 应用、SSH 与技术验收

按 [应用配置](applications.md) 安装需要的组件。可选 SSH 共享按 [维护说明](operations.md) 在首次技术验收前配置；不需要时保持关闭。

```sh
python3 tools/check_runtime.py --pause-test
```

它会临时暂停**这台参考 VM**的专用网络，验证新请求失败，再恢复并核验出口。当前连接会断开，不要在重要会话中执行。通过后生成 `latest-check.json` 与 `candidate-ready.json`，不会自动把账号或输入标为通过。

阅读结果、查看待变更组件后，使用刚才打印的候选哈希保存基线：

```sh
python3 tools/record_acceptance.py --reviewed-sha256 REPLACE_WITH_THE_REVIEWED_CANDIDATE_SHA256
```

然后正常关闭一次并重新启动，执行只读检查，再按 [验收清单](validation.md) 完成重启、内核退出、真实输入设备与应用联动测试。只有本人真正完成的项目才能标记通过。

## 6. 正常启动

```sh
python3 "$HOME/Library/Application Support/WorkspaceVM/isolated-vm/vm-manager.py" launch
```

也可以使用生成的 Manager 应用。技术基线缺失或已跟踪组件变化时会拒绝启动并列出变更文件名；更新方法见 [维护说明](operations.md)。
