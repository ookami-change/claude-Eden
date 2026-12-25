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

## 本地集成通道

| 通道 | 用途 | 权限 |
| --- | --- | --- |
| `workspace.maint` | 时钟同步、安装、检查和可选构建帧轮询，请求与回复按编号对应 | 宿主机当前 UID → Guest root；属于可信管理面 |
| `org.workspacevm.input` | 中文提交、快捷键、高精度滚动 | 打开设备后降到 browser，保留受限文件描述符 |
| `org.workspacevm.clipboard.v2` | 方向受限的文字和 PNG 共享 | 打开设备后降权，双端检查方向、会话和敏感文本，默认关闭 |
| SSH capability | 列出选定公钥、请求签名 | 必须持有随机 capability；拒绝修改 agent、未知密钥和 provider 扩展 |
| 独立构建 SSH | 虚拟机请求固定构建任务或查状态，使用单独的密钥对 | Mac 主动轮询，Guest 普通用户负责传输，Mac 沙箱只接受指定操作 |

暂停网络不会关闭这些本地管理与输入通道。自动剪贴板、SSH 签名与[宿主机离线构建](offline-builder.md)分别控制。构建端点不占用网络出口的 Virtio socket，不向 Guest 提供维护控制套接字。

宿主机权限由[独立权限文件、运行授权和持久锁](controls.md)共同决定。维护通道在执行前协商 v2，命令仍由受信宿主机提供。面板用固定操作调用 Guest。宿主机不执行 Guest 指定的程序。

## 只读查看 Guest 家目录

宿主机可以单独运行 `vm-home-export.py`。它通过已有的管理套接字向 Guest 逐个读取 `/home/browser` 下的路径，再在 `127.0.0.1:18793` 提供只读 WebDAV。挂载地址带一次性 token。Guest 不增加共享目录，也看不到宿主机文件。写请求直接拒绝。

## 可选的 UDP over TCP

专用内核仍然只有一个 Hysteria2 节点，并继续校验证书指纹。如果到达该节点的 UDP 被路径丢掉，操作者可以在自己控制的 TCP 通道两端运行 `udp_tcp_bridge.py`，只转发这一个目的地址。桥不内置节点，也不改 Guest 的网络边界。

## 运行数据与源码分离

源码留在 Git。节点、配置生成结果、镜像、日志、socket、PID、验收及个人设置只在 `~/Library/Application Support/WorkspaceVM`。检查器记录哈希，不把运行数据纳入 Git。

首次空环境允许显式 `bootstrap`，用于安装 Linux 和桌面依赖；已经有安装/验收记录时拒绝再次使用它。正常启动需要 `ready.json` 的技术验收及组件哈希一致。账号或物理输入是否已完成测试单独记录，不用账号套餐或人机验证结果代替网络验收。
