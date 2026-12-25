# 可选的宿主机离线构建

适合把已经审查过的项目交给本机的 Apple 编译工具构建。首次配对需要宿主机操作。Guest 之后只能请求当前任务或查看最近的回执。该模块默认关闭，不依赖协作平台，也不需要开启 macOS 远程登录、通用 SSH 签名共享或共享文件夹。

## 两端如何通信

```text
Guest 的 workspace-build → OpenSSH → 私有 ProxyCommand
                                        ↕ SSH 帧
                          workspace.maint 管理通道
                                        ↕ Mac 主动轮询
                       用户级 launchd 服务 ↔ 只读 SSH 沙箱
                               ↓ 仅固定构建 / 状态
                       新临时目录 → 断网沙箱 → 本机 ZIP
```

- Mac 在空闲时每 4 秒通过已有的本机 Unix 控制套接字查询一次。Guest 端以 UID 1000 执行固定程序。SSH 数据只经过两端的本地文件、套接字对及 Virtio 控制台，不监听 TCP 端口。
- 两端分别生成 Ed25519 密钥，初次配对仅交换公钥，以后密钥改变会拒绝连接。专用客户端通过独立 SSH 配置禁用 Agent、端口转发及交互。服务端只接受一个会话、一个完全匹配的命令。PTY、Shell、SFTP、X11 和端口转发均不开放。
- SSH 解析器使用只读沙箱。它向调度器仅发送一个操作字节。项目路径、构建命令、提交、依赖目录和环境变量均由宿主机决定，不从 Guest 读取。
- 此通道独立于网络租约。暂停外网后，已配对的离线构建仍可工作。如需停用构建，另行停止服务。

## 先验证兼容性

需要 Apple Silicon Mac、macOS 15 或更高版本、可用的 Command Line Tools 或 Xcode、原生 arm64 Python 3.11+ 及可用的 `sandbox-exec`。示例使用系统 Python 运行沙箱探针。只在支持当前规则的系统启用。更新系统或工具链后重新测试。

Guest 需要本仓库配套的维护服务、`setpriv`、Python 3、OpenSSH 客户端和默认 browser 用户。先检查 [维护协议升级说明](operations.md#维护协议升级)。普通安装不会自动启用构建服务。

以下命令在已核实的源码根目录执行。依赖安装属于独立的宿主机准备步骤，可能需要网络。已有离线 wheel 目录时可用 pip 的 `--no-index --find-links`。

```sh
umask 077
BASE="$HOME/Library/Application Support/WorkspaceVM/builder"
mkdir -p "$BASE"
python3 -m venv "$BASE/env"
PY="$BASE/env/bin/python"
"$PY" -m pip install --only-binary=:all: -r src/builder/requirements.txt
WORKSPACE_BUILDER_TEST=1 "$PY" -B -m unittest discover -s tests -p 'test_builder*.py' -v
```

集成测试在临时目录创建密钥和 Git 提交。它替换 VM 传输边界，使用真实的 OpenSSH、SSH 服务端、沙箱、编译器和签名工具。测试不启动实际 VM、不配置登录项、不更改个人 SSH 配置。它不能代替下面的双端验收。

## 在 Mac 上固定一份快照

`examples/builder` 附带最小 C 示例。先审查要使用的仓库、提交和脚本。示例要求当前 HEAD 已是核实过的目标提交，且该提交中包含示例文件。若项目要求使用远端主干，应先独立核实远端分支和提交号。准备工具只接受本机已有的完整提交号，不访问远端、自动更新或选择分支。

```sh
REV="$(git rev-parse --verify HEAD)"
"$PY" -IB src/builder/manage.py prepare --repo "$PWD" --commit "$REV" \
  --profile examples/builder/profile.json
"$PY" -IB src/builder/manage.py pair
"$PY" -IB src/builder/manage.py start
"$PY" -IB src/builder/manage.py status
```

`pair` 通过已信任的维护通道把客户端写入 Guest 的 `~/.local/bin/workspace-build`，专用密钥和配置位于 `~/.local/share/workspace-builder/`。它不会修改默认 SSH 配置。配对操作需要虚拟机运行。启动时服务代码复制到 Mac 的私有运行目录，之后由当前用户登录项 `org.workspacevm.offline-builder` 管理。

新版本使用 v2 维护协议和构建帧。先在[权限文件](controls.md)中只加入所需任务名，示例为 `"tasks": ["hello"]`。start 后还须在宿主机面板点击「开启构建」。关闭开关会停止轮询并撤销运行中的任务，stop 另行移除登录项。换版需重新 pair 更新 Guest 客户端。

## 在虚拟机里使用

```sh
~/.local/bin/workspace-build status
~/.local/bin/workspace-build build hello
```

也可以直接使用下面的 SSH 命令。直接派单只返回当前状态，包装命令会自动轮询并核对任务编号。

```sh
ssh -F ~/.local/share/workspace-builder/config workspace-builder build hello
ssh -F ~/.local/share/workspace-builder/config workspace-builder status
```

Claude 可以在后台原样运行包装命令。一次只处理一项构建。正在执行或上次请求开始后 60 秒内重试会复用结果。中断时查询状态，重启发现未完成的记录会标记失败。状态为 idle、building、failed 或 success。成功回执包含任务编号、完整提交号、文件名、字节数、SHA-256、临时签名验证状态和断网策略结果。仅核对回执无法独立证明产物完整性。

在 Mac 上从 `$BASE/artifacts/` 取 ZIP。同名产物经验证后原子替换。可用 `shasum -a 256` 核对，解压后执行 `codesign --verify --deep --strict`。原始输出只写入 Mac 的 `$BASE/latest.log`，服务错误保存在 `$BASE/service.log`。不会自动运行、上传、公证或发布产物。

## 适配自己的项目

可为多个仓库分别 prepare，每个项目使用唯一任务名。以任务名保存在 `$BASE/projects/`，同名 prepare 更新该项目，最近准备的项目成为当前选择。status 列出已有项目。切换须先停服务，核对所需快照并重新授权。

```sh
"$PY" -IB src/builder/manage.py stop
"$PY" -IB src/builder/manage.py select hello
"$PY" -IB src/builder/manage.py start
```

同一时刻只启用一份配置。将 [示例配置](../examples/builder/profile.json) 复制到仓库外。配置字段如下。

| 字段 | 含义 |
| --- | --- |
| `name` | 对 Guest 可见的任务名。小写字母开头，最多 40 位，允许小写字母、数字和短横线 |
| `files` | 逐个列出已审查的 Git 普通文件，包含构建脚本。忽略工作区修改，拒绝链接、子模块和路径越界 |
| `recipe`、`recipe_sha256` | 按指定提交中的实际脚本字节核对 SHA-256，在临时根目录用 `/bin/sh` 执行。脚本无用户参数 |
| `assets` | 相对路径到 SHA-256 的映射。用 `--assets` 指定本机已准备的依赖目录，依赖按原相对路径复制。无依赖时填空对象 |
| `product` | `out/` 下唯一允许的产物名。可为已做 ad hoc 签名的可执行文件或应用包，须通过签名验证 |

路径只接受 ASCII 字母、数字、下划线、点号、加号和短横线，层级以斜线分隔。保留顶层 `out`、`probe.py`、`verify` 和 `product.zip`。脚本用显式工具路径或 `xcrun`，不会继承用户 PATH。默认读取 `xcode-select -p`，可用 `--developer` 选择另一个已信任的开发工具目录。更换输入需先停用服务、重新审查和执行 prepare，再启动。只有更换客户端才需要重新执行 pair。

## 安全边界与卸载

启动每次构建前会校验快照文件并在同一沙箱规则下分别运行父子进程探针，检查 IPv4 和 IPv6 回环、私网地址、文档保留地址、UDP、宿主机文件、控制套接字和端口绑定。仅接受系统返回权限拒绝。探针失败、缺少依赖或签名校验失败都不会改用无沙箱方式。构建阶段清空代理和凭据环境，仅放行所需系统目录、工具链及临时工作区。ZIP 解压后再次验证签名。

必须信任宿主机账户、维护通道、本地工具链和所选脚本及源码。沙箱保留必要的系统元数据访问。不要用它运行任意外部仓库或未经审查的插件。允许执行构建的 Guest 用户可以消耗本机资源。现有进程、共享剪贴板和其他服务的网络不在该策略范围内。

```sh
"$PY" -IB src/builder/manage.py stop
```

在任务结束后停用。该命令移除登录项并保留本地快照、密钥、日志和产物。若需撤销配对，停止后移走 Mac 的 `$BASE/keys` 以及 Guest 的专用密钥目录和客户端。再次启用前核对两端身份。不要把这些目录或日志提交到 Git。
