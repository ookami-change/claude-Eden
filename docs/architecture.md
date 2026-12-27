# 架构

```mermaid
flowchart LR
  A[虚拟机应用] --> B[Guest 127.0.0.1:18791]
  B --> C[Virtio socket CID 2:18791]
  C --> D[原生 VM 转发器与短期租约]
  D --> E[Host 127.0.0.1:18792 IPv4 网关]
  E --> F[Host 127.0.0.1:18791 专用 Mihomo]
  F --> G[固定证书与单一远端节点]
  G --> H[公网目的地]
  M[监测进程] -->|出口一致才续租| D
```

## 为什么从硬件配置开始

`src/macos/main.m` 将 `networkDevices` 和 `directorySharingDevices` 设为空，只创建一个 Virtio socket 设备。Guest 的 loopback 与宿主机 loopback 属于不同网络空间；Guest 中的 `127.0.0.1` 不会直接访问宿主机的 Clash 等端口。

应用的 HTTP/SOCKS 代理设置用于让功能正常运行；没有网卡才是拒绝普通直连的基本边界。Guest 应用绕过代理时会连接失败，不会获得备用网络。

## 外网与 DNS

网关解析 HTTP CONNECT 与 SOCKS CONNECT。IP 目标必须是公开 IPv4；域名经专用代理访问 `1.1.1.1` 的 TLS DoH，只选择公开 A 记录。网关向专用代理发送数字 IPv4，因此不调用宿主机系统 DNS 来解析目的域名。

连接保留应用到目标的端到端 TLS。没有 TLS 解密证书、浏览器证书校验关闭选项或 `--no-sandbox`。

内核只有一个节点、一个选择组和一条 MATCH 规则。专用配置关闭 TUN、不改宿主机系统代理。监测进程确认实际运行的选择组、进程、监听端口以及国家与出口一致性后写入租约；原生转发器在建立连接及转发期间检查租约。

正常核验通过后，监测进程签发 75 秒租约，30 秒后再次核验。若唯一故障是出口探测超时，监测进程会复核本机代理和网关。仅当进程未更换、本次运行签发的租约仍有效且原文件未变时，才保留原文件至原截止时间。超时不会签发或延长租约。连续超时后分别等 1、3、8 秒再核验，之后每次等 15 秒。只有完整核验通过才能恢复或续期。出口冲突、证书校验失败、本机检查失败等仍会撤销授权。

## 本地集成通道

| 通道 | 用途 | 权限 |
| --- | --- | --- |
| `workspace.maint` | 时钟同步、安装、检查和可选构建帧轮询，请求与回复按编号对应 | 宿主机当前 UID → Guest root；属于可信管理面 |
| `org.workspacevm.input` | 中文提交、快捷键、高精度滚动 | 打开设备后降到 browser，保留受限文件描述符 |
| `org.workspacevm.completion.v1` | [Claude 完成提醒](operations.md#claude-完成提醒) | Guest 可选组件只写固定字节 D。宿主机只处理本应用的 Dock 提醒，不解析参数，不回传数据。与剪贴板、出口和 SSH 独立 |
| `org.workspacevm.clipboard.v2` | 双向文字、PNG 和按键触发的普通文件复制 | 默认关闭。打开设备后降权，校验会话、批次和大小。文件用一次性编号、分块和整批摘要，只传文件名和数据 |
| SSH capability | 列出选定公钥、请求签名 | 必须持有随机 capability；拒绝修改 agent、未知密钥和 provider 扩展 |
| [可选 Mac 账号登录](operations.md#mac-login) | 以当前 Mac 用户执行命令 | 单独公钥配对、SSH 开关、有效租约、同一 VM 网关进程。使用已建立连接上的系统 sshd，默认关闭 |
| 独立构建 SSH | 虚拟机请求固定构建任务或查状态，使用单独的密钥对 | Mac 主动轮询，Guest 普通用户负责传输，Mac 沙箱只接受指定操作 |

暂停网络后维护、基础输入与独立构建可继续使用，依赖网关的 SSH 签名和 Mac 登录断开。自动剪贴板、SSH 签名与[宿主机离线构建](offline-builder.md)分别控制。构建端点不占用网络出口的 Virtio socket，不向 Guest 提供维护控制套接字。

宿主机权限由[独立权限文件、运行授权和持久锁](controls.md)共同决定。维护通道在执行前协商 v2，命令仍由受信宿主机提供。面板用固定操作调用 Guest。宿主机不执行 Guest 指定的程序。

## 只读查看 Guest 家目录

宿主机可以单独运行 `vm-home-export.py`。它通过已有的管理套接字向 Guest 逐个读取 `/home/browser` 下的路径，再在 `127.0.0.1:18793` 提供只读 WebDAV。挂载地址带一次性 token。Guest 不增加共享目录，也看不到宿主机文件。写请求直接拒绝。

## 可选的 UDP over TCP

专用内核仍然只有一个 Hysteria2 节点，并继续校验证书指纹。如果到达该节点的 UDP 被路径丢掉，操作者可以在自己控制的 TCP 通道两端运行 `udp_tcp_bridge.py`，只转发这一个目的地址。桥不内置节点，也不改 Guest 的网络边界。

## 运行数据与源码分离

源码留在 Git。节点、配置生成结果、镜像、日志、socket、PID、验收及个人设置只在 `~/Library/Application Support/WorkspaceVM`。检查器记录哈希，不把运行数据纳入 Git。

首次空环境允许显式 `bootstrap`，用于安装 Linux 和桌面依赖；已经有安装/验收记录时拒绝再次使用它。正常启动需要 `ready.json` 的技术验收及组件哈希一致。账号或物理输入是否已完成测试单独记录，不用账号套餐或人机验证结果代替网络验收。
