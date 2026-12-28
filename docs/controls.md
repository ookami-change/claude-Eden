# SSH 与双向剪贴板

在虚拟机窗口的应用菜单打开「SSH 与双向剪贴板…」。两行开关分别控制 SSH 和双向剪贴板。点「刷新状态」查看授权、配对、网络租约与文件通道的当前状态。Claude 的 [Dock 提醒](operations.md#claude-完成提醒) 在应用菜单中单独控制。

## 启动时开启

- 勾选某行的「启动时开启」后，下次正常启动虚拟机窗口时会尝试开启这一项。现在就要使用，请点该行的开启按钮。
- 点「关闭 SSH」或「关闭共享」立即停用该项。保留勾选时，下次正常启动会再次开启。要持续停用，请同时取消勾选并点关闭。只取消勾选不会撤销已有 SSH 授权。
- 启动时等 Guest 完成维护协议 v2 校时和握手，检查虚拟机已运行、无网卡、无共享目录且只有一个虚拟套接字设备。首次安装、无窗口运行或没有验收记录时不发起自动授权。手动关闭后，校时、睡眠唤醒和恢复网络不会重复触发。
- 两项独立处理。SSH 未配置不阻止剪贴板连接。剪贴板握手后从当前变更编号开始，不重放历史内容。复制机密信息前请关闭共享。文件复制方式和大小限制见[附件操作](operations.md#把图片和文件贴到对话框)。
- 只有完成[单独配对](operations.md#mac-login)后，开启 SSH 才同时允许以当前 Mac 用户登录。此用户的文件、可用凭据及网络都可能被访问。暂停 VM 专用网络会切断签名和登录连接，输入、剪贴板和 Dock 提醒仍可用。

## 本地配置

全新安装将 [permissions.example.json](../examples/permissions.example.json) 复制到宿主机状态目录，初始权限全部关闭。授权上限由 `permissions.json` 限定。v2 只接受整数版本号、布尔值 `ssh` 和剪贴板模式 `clipboard`。允许两项的示例为

```json
{"version":2,"ssh":true,"clipboard":"both"}
```

默认状态目录为 `~/Library/Application Support/WorkspaceVM`。配置文件须由当前用户持有，权限 0600，不得使用链接或重复字段。完整的 v1 配置仍可读取，仅读取 SSH 和剪贴板权限。迁移前请保留旧配置并核对两端版本。旧授权不会为已移除的功能生效。

启动选择由面板写入同一目录的 `startup.json`。设置缺失、无效、权限不足或旧版锁存在时不会自动开通。旧版锁出现时面板提供「解除旧版锁定」，解锁后需重新授权并勾选。已有 SSH 配对不会由启动设置创建、替换或恢复。

在宿主机检查配置和脱敏记录时可以运行以下命令。审计只保留最近 256 条操作、时间、结果和原因码。

```sh
CONTROL="$HOME/Library/Application Support/WorkspaceVM/isolated-vm/dashboard.py"
/usr/bin/python3 -IB "$CONTROL" policy
/usr/bin/python3 -IB "$CONTROL" sharing
/usr/bin/python3 -IB "$CONTROL" audit
```

## 兼容升级与回退

1. 先保存工作，核对[安全说明](../SECURITY.md)，备份应用、宿主机脚本、配置、配对材料、验收记录和虚拟机磁盘。旧版独立服务需另行停用，升级包不会清理用户目录。
2. 使用旧宿主机确认 Guest [维护协议](operations.md#维护协议升级) 支持 v2。双向文件需要配套的剪贴板代理、输入服务和新窗口程序。已兼容的 Guest 可沿用原服务。Dock 提醒组件单独保留。
3. 按[维护规程](operations.md#升级或修改配置)正常关机，成套更新已核对的应用及宿主机脚本。重新验收组件清单、网络暂停和恢复，再验证自动启动、手动关闭、SSH、附件和提醒。失败时停机并恢复整套备份。勿手工改写校验结果。

兼容安装可用 `python3 tools/build_panel_upgrade.py PROFILE INSTALLED_APP OUTPUT` 在全新目录暂存签名应用及配套文件。工具只读原应用的签名、元数据和图标。示例配置为

```json
{"directory":"SampleVM","input":"org.example.input","proxy":20191,"gateway":20192,"country":"JP","file_receiver":false}
```

实际参数须匹配原安装。独立代理使用已核对的 `vm_core` 端口。仅在原 Guest 具有已核验的文件夹接收器时才启用 `file_receiver`。请勿提交本地配置或打包产物。

指定 `--startup-sharing` 会额外生成单独的 `startup.json`，预选两项启动开关。它只适用于从未变更锁定代次且没有启动设置的安装。更新时先复核本机权限、SSH 配对和历史锁定状态。已有启动文件或锁定记录请用面板配置，切勿覆盖。暂存工具不会部署、启动或授予当前运行实例任何权限。
