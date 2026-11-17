# 应用配置

这套网络边界适用于 Guest 内所有应用；应用本身仍需支持当前 Linux ARM64 发行版，并单独验证账号与功能。应用没有使用代理时会联网失败，不能因此增加 NAT 网卡或 DIRECT 兜底。

## 可选安装示例

仓库附有 `src/guest/install-applications.py`，首次 seed 会把它放到 `/usr/local/lib/install-applications.py`。它通过固定代理配置三个供应商 apt 仓库，下载签名密钥并核对官方公开指纹，然后安装 Chrome、Desktop 和 CLI。执行前阅读脚本以及当前官方文档；若厂商更换签名密钥或平台支持，应核验后更新源码，不绕过校验。

```sh
# 在宿主机执行；命令实际运行于 Guest root，可能需要数分钟
python3 tools/guest.py --timeout 1200 -- /usr/bin/python3 /usr/local/lib/install-applications.py
```

该步骤只安装软件，不接受条款、不登录账号，也不设置钥匙串密码。所有下载仍经过专用通道。

基础系统还会安装 `git` 和 `xfce4-terminal`。桌面菜单中的「终端」打开这个终端；「Workspace Terminal」仍是 CLI 入口。`browser` 用户的交互式 shell 会在 `~/.bashrc` 中导出固定代理，地址只指向客户机回环端口。

1Password 没有可用的 ARM64 apt 包。`src/guest/install-1password.py` 只下载官方 aarch64 tarball 和分离签名，核对公开签名密钥 `3FEF9748469ADBE15DA7CA80AC2D62742012EA22` 后再解压到 `/opt/1Password`。启动器 `workspace-1password` 带上固定代理；`onepassword://` 与 `onepassword8://` 指向这个启动器。脚本不导入账号、保险库或密钥。

```sh
python3 tools/guest.py --timeout 1200 -- /usr/bin/python3 /usr/local/lib/install-1password.py
```

官方参考（整理时核对，后续以供应商现行支持为准）：

- [Google Linux 仓库与签名密钥](https://www.google.com/linuxrepositories/)；安装前确认仓库存在目标 ARM64 包。
- [Desktop 安装与 Linux 支持](https://support.claude.com/en/articles/10065433-install-claude-desktop)。
- [CLI 的 Linux 包管理器安装和签名核验](https://code.claude.com/docs/en/setup)。
- [浏览器扩展的权限与套餐要求](https://support.claude.com/en/articles/12902405-claude-in-chrome-troubleshooting)。
- [1Password Linux tarball 安装与签名密钥](https://support.1password.com/install-linux/)。

这里保留厂商真实命令、包名和网址，便于核对来源；自建应用及菜单使用 Workspace 命名。

## Chrome

从 Guest 菜单选择 Workspace Browser，使用独立资料目录和强制策略。在 `chrome://policy` 确认 `ProxySettings`、禁用 QUIC、WebRTC 的 `disable_non_proxied_udp`、DNS 与定位策略成功应用。策略由 `src/guest/policies/chrome.json` 提供，不从旧环境导出。

策略强制安装官方 Claude Chrome 扩展 `fcoeoabgfenejglbffodgkkbkcdhcgfn`，并阻止其他扩展。扩展登录仍由使用者本人完成。不要复制别人的 profile、Cookie、Local State、Saved Passwords 或钥匙串。

CLI/扩展的 native messaging 注册通常位于标准 Chrome 配置目录，seed 已将专用 profile 的 `NativeMessagingHosts` 指向 Guest 内的标准目录。这个链接没有访问宿主机文件。

## Desktop 与 CLI

`workspace-desktop` 显式传入 Chromium/Electron 代理参数；`workspace-code` 继承固定 HTTP(S) 代理，且移除关闭 TLS 校验的环境变量。命令路径按 apt 安装方式设置为 `/usr/bin`；换其他安装方式时修改启动器并重新验收。

Guest 内打开一个终端，再执行需要的命令：

```sh
workspace-desktop
workspace-code --version
workspace-code
```

原生消息、OAuth 的 loopback 回调在 Guest 内完成。若某项功能需要嵌套虚拟化，先检查 `/dev/kvm`；这个 VM 配置没有承诺嵌套虚拟化，因此不能把 Desktop 能聊天写成所有 Cowork 功能可用。

## 分项确认

每个入口分别记录：已安装、能启动、完成本人登录、最小请求成功、重启后会话持久化、扩展和 CLI 联动。遇到人机验证交由使用者处理，不自动反复申请邮件或把网络测试通过写成账号成功。

首次钥匙串弹窗建议设置自己的非空密码。公开脚本没有取消加密或导入历史凭据。需要免密码策略时应了解明文存储影响，并自行决定。
