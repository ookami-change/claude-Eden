# 验收范围与复现清单

## Dock 完成提醒

`tests/native-attention.m` 测试信号格式、静音、前后台、旧锁、连续提醒合并和角标清除，无需启动窗口。按 CI 的方式用 Cocoa 编译并运行。`tests/test_completion.py` 核对 Stop 钩子、伪终端单字节和端口不可用时的行为。Linux 的桌面测试还需 `dbus-run-session`、系统 Python 和 python3-gi，通过独立会话总线验证发送者、完成提示、等待输入和已有通知服务。缺依赖时明确跳过。

实机验收时将 VM 窗口置于后台，在 Guest 以 browser 身份执行一次 `/usr/bin/python3 -IB /usr/local/lib/workspace-completion.py --stop`，检查 `completion_pending`、Dock 提醒和原窗口焦点。切回 VM 检查标记清除。模拟操作只验证通道，真实任务和 Dock 动画需要分别观察。

## 0.2.0 分项检查

见[面板功能与测试边界](controls.md)。`tests/test_controls.py` 使用临时样本检查权限、回执、撤销、模板事务和清理。Linux 写租约用例只在 Linux 运行。原生合成测试不读写系统剪贴板。真实双端剪贴板、已安装服务、真实节点、物理键鼠及系统升级回退均须在独立测试实例另验。

## 早期源码版检查记录

在 Apple Silicon Mac 上执行了：15 项 Python 配置/协议边界测试，原生应用编译及 ad-hoc 签名校验，以及不抢焦点的合成输入测试（触控板方向、普通/Mos 滚轮区分、中文提交、⌘C/V 与指针重入保护）。另外使用已核验的官方 Ubuntu 安装材料离线组装了新的 kernel、installer-initrd、无账号 seed ISO 和 32 GiB 空磁盘；核对种子没有密码或 SSH 私钥，且没有启动新 VM 或网络进程。发布前另对暂存内容和 Git 历史做敏感信息检查。

这是从一套实际运行环境提炼的**参考源码版**。公开版改用独立目录/端口、关闭默认剪贴板与 SSH，并重写安装流程。没有为了发布而把现有私人环境重装，也没有完整执行公开版的从零联网安装。因此不能把旧环境的运行结果直接算作本仓库全新部署已经通过的结果。

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q src tools tests
python3 tools/check_publication.py
python3 tools/build_app.py
mkdir -p build
xcrun clang -fobjc-arc -fblocks -mmacosx-version-min=15.0 \
  -framework Cocoa -framework Virtualization tests/native-input.m -o build/test-input
build/test-input
```

这些检查不启动 VM、不连接真实节点，也不代表硬件或账号验收。

## 每台目标机器需要做的检查

| 项目 | 通过标准 |
| --- | --- |
| 虚拟硬件 | `network_devices=0`、`shared_directories=0`、`socket_devices=1`；Guest 只有 lo |
| HTTPS / SOCKS | 三个探针国家与目标一致、出口 IP 一致；不在报告中输出明文 IP |
| 直接 IPv4 / IPv6 | 不依赖代理环境变量的 socket 请求失败 |
| DNS / UDP | UDP 53、UDP 443、SOCKS UDP associate 失败；域名访问通过通道内 DoH |
| 宿主机端口 | Guest 不能访问宿主机代理端口、其他 vsock 端口或 LAN |
| Pause / Resume | 专用联网暂停时新请求失败；恢复后重新核验出口；日常宿主机网络可用 |
| 内核退出 | 已有长连接停止、新请求失败；无其他节点或 DIRECT 回退 |
| 监测器退出 | 最迟在剩余租约结束后关闭通道；检查持续连接，不能只检查新请求 |
| 证书 | 正确证书指纹连接正常；隔离测试配置中的错误指纹连接失败 |
| 重启 | 正常关机后启动，仍无 NIC/目录共享、出口不变、维护与输入通道恢复 |
| Chrome | 实际 `chrome://policy` 无策略错误；`chrome://sandbox` 原生沙箱生效 |
| Desktop / CLI | 实际进程和连接走 Guest 代理；未使用关闭 TLS/沙箱选项 |
| 输入 | 自己的触控板、鼠标、中文输入、小键盘、⌘A/X/C/V/Z 等分别尝试 |
| 剪贴板 | 文字、图片、普通文件双向。关闭后不再同步，已传递的内容不会自动清除 |
| SSH | 仅列选中公钥、签名成功、未知密钥/agent 修改/错误 capability 均失败 |
| 账号功能 | 本人完成条款、登录与人机验证；每个入口执行最小请求及实际联动 |

`tools/check_runtime.py --pause-test` 自动覆盖网络基本检查与新连接的暂停恢复，生成候选基线。它**不自动杀死内核、不测试所有持续连接、不确认账号，也不代替真实设备输入测试**；这些未执行项明确保留。

内核/监测器退出测试只能针对 `state.json`、`guard.pid` 中核对过的本项目进程；先保存 Guest 内容并确认日常沟通渠道可用。不要对全机 Clash 或防火墙做故障注入。重新恢复后再记录结果，不能留下“测试中暂停”状态冒充交付。

## 真实凭据与日志

测试不需要读取 Cookie、口令或对话内容。遇到登录错误先记录错误类型、入口和时间，不把完整浏览器网络包上传。账号测试是独立的使用验收，不应该触发全机断网。

## 双向文件复制与附件粘贴

- 原生测试 `tests/native-paste.m` 使用临时普通文件检查分块边界、单次回执、撤权、符号链接拒绝和焦点丢失。Python 测试 `tests/test_attachments.py` 检查方向、摘要、超时、文件名与过期清除。
- `tests/clipboard_linux.py` 是单独的 Linux 桌面测试。用未提权的测试用户在私有临时目录准备 `usr/bin/Xvfb`、`workspace-clipboard.py` 和该测试，需已具备 GTK3、Chrome、xdotool、xclip、输入桥和 Xvfb 运行依赖。设置 HOME、TMPDIR 和 XDG_RUNTIME_DIR 指向此目录，清除 DISPLAY，运行 `dbus-run-session -- /usr/bin/python3 -IB clipboard_linux.py`。它通过独立套接字运行 Guest 接收器，临时显示器只监听本地 Unix 连接。模拟虚拟串口在心跳、图片和附件报文中间多次返回零字节，检查本地页面收到两个带特殊字符的文件及 PNG，验证自动同步图片的字节和超长帧后的再次握手。测试后移除整个临时目录。
- 装有 PCManFM 时，Linux 测试还会在独立显示器粘贴文件再选中复制。它会检查两种 Linux 文件列表、未请求时不发送、已消费的复制请求不可复用，以及模拟文字不会触发关键词拦截。
- `tests/native-copy.m` 用 macOS 独立命名剪贴板读取两个同名文件，检查隔离属性、授权撤销、并发复制、超额和回收。按 `native-paste.m` 的编译方式运行。也可在删除临时目录前把 Linux 测试生成的 `copy-fixture.json` 作为唯一参数传入，检查跨端格式。只使用合成样本。
- 实际设备另测 Mac 截图、Finder 多选、切换焦点、虚拟机文件管理器按 ⌘C 后在 Finder 和聊天框中按 ⌘V、关闭共享后再复制。先用无敏感信息的本地页面检查，真实 Claude 账号的上传和发送须单独授权。
