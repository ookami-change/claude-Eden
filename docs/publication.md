# 复用时避免泄漏

本仓库用明确的源码白名单重建，没有导入原环境 Git 历史、整目录备份、虚拟磁盘或本机验收日志。

## 不应提交的内容

- 节点 IP/域名与真实密码、订阅链接、证书绑定值和私有 capability token。
- SSH 私钥、公钥身份、主机别名列表、known_hosts、个人 Git remote 或用户身份配置。
- 浏览器 profile、Cookie、钥匙串、登录缓存、聊天记录、验证码、邮件和截图。
- macOS 用户名、设备名、个人邮箱、绝对 home 路径和内部业务地址。
- VM 镜像、种子 ISO、安装包、运行日志、数据库和带个人信息的历史文档。

运行时文件位于仓库外；`.gitignore` 额外拦截常见镜像、凭据和构建目录。示例值使用保留地址/域名及不可用占位符。自动生成器默认拒绝把节点配置写入 checkout。

## 推荐发布流程

```sh
python3 -m unittest discover -s tests -v
python3 tools/check_publication.py
git add README.md LICENSE NOTICE SECURITY.md .gitignore .gitattributes src tools examples tests docs .github
python3 tools/check_publication.py --index
# 单独安装官方 Gitleaks；不把二进制或扫描报告提交到这个仓库
gitleaks git --redact --no-banner .
```

首次提交前还应扫描源目录的候选文本；提交之后再扫历史。`check_publication.py` 只输出命中的文件、规则和行号，不输出疑似秘密。它覆盖常见 home 路径、私钥、认证 URL、JWT、GitHub/AWS token 等，是补充检测；Gitleaks 和人工语义检查仍需要执行。

个人环境建议额外在仓库外维护一份私有拒绝词列表（真实姓名、设备名、业务域名、节点地址以及已知凭据），仅用本地程序逐文件比较，输出数量/文件名即可。不要把这份“脱敏词典”本身提交，否则它会成为身份信息集合。

Git 也有元数据：检查作者/提交者姓名和邮箱，使用 GitHub 的 noreply 地址；检查所有分支、标签、远端 URL，确认没有认证信息。发布新仓库时只加入经过扫描的文件，并从干净历史开始。不要把旧仓库的 `.git` 复制过来。

发现泄漏后，先撤销/轮换凭据，再处理历史与缓存。仅删除最新文件或改为私有并不能证明历史从未被读取。

## 提交与构建

开发测试后把对应代码提交并推送远端 `main`。需要交付安装包时，应从已确认存在于远端 `main` 的提交重新构建，并记录提交号；不要打包个人安装目录。这个源码发布不附带安装包或 VM 镜像。
