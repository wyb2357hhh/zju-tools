# 浙大助手 · CC98 & ZJU

在 Windows 上用自然语言查 CC98、课表、选课余量和校园通知。项目包含两个本地 MCP 服务、两个配套 Skill 和一个供 ChatGPT 桌面端及 Codex 安装的插件。由社区维护，与浙江大学及 CC98 官方无隶属关系。

| 服务 | 能做什么 | 试试这样问 |
| --- | --- | --- |
| CC98 · 11 个工具 | 多关键词搜帖、批量阅读、定位楼层、下载附件、管理帖子和私信 | 用 CC98 查近两年的选课经验，给出原帖和楼层。 |
| ZJU · 6 个工具 | 本科教务、查老师、学在浙大、智云、实验课、校院通知、素拓、体艺、邮箱 | 列出本周课表，看看哪些课还有待交作业。 |

## 安装

准备 Windows、Git、Python 3.11+、Node.js 24.5+（含 npm）和支持 `codex plugin` 的 Codex CLI。将它们加入 PATH。在 PowerShell 中执行以下命令。

```powershell
git clone https://github.com/wyb2357hhh/zju-tools.git
Set-Location zju-tools
python setup.py
codex plugin marketplace add .
codex plugin add zju-tools@zju-community
codex plugin list --marketplace zju-community
```

安装脚本下载固定版本的上游库、应用补丁、按锁文件安装依赖，并在 `plugins/zju-tools/.mcp.json` 生成这台电脑的启动配置。请保留仓库目录。移动目录或更换解释器后需重新生成配置并重新安装插件。

重启桌面应用后，打开新会话，在支持本地插件的界面用 `@` 查找「浙大助手」。可先问「请调用 cc98_help 和 zju_help，列出可用功能」。这两项查询无需登录。其他支持 stdio 的 MCP 客户端也可以使用生成的 `mcpServers` 配置。

## 按需授权

以下命令均在仓库根目录运行。查询需要这台电脑能访问对应服务。请在本机终端或授权页面输入凭据。查询结果会进入发起请求的对话。

### CC98

1. 准备自己有权使用的 CC98 OAuth 公共客户端，启用授权码流程和 PKCE S256。回调地址须为 `http://127.0.0.1:48798/callback`，申请范围为 `openid cc98-api offline_access`。
2. 新建 `cc98-mcp/client-id.txt`，用 UTF-8 保存一行 Client ID。此文件已加入 Git 忽略列表。应用密钥和论坛密码均无需写入。
3. 执行下列命令，在同一台电脑的浏览器打开终端显示的地址，按提示完成授权。若插件已启动，重启后再查询。

```powershell
python -E -s -B .\cc98-mcp\login.py
python -E -s -B .\cc98-mcp\login.py status
```

Windows 用户的 DPAPI 保护授权缓存，目录为 `%LOCALAPPDATA%\CC98-Codex`。要断开授权，在 [CC98 授权管理](https://openid.cc98.org/Grant) 撤销应用，再运行 `python .\cc98-mcp\login.py forget` 清除默认账号缓存。

### 校园服务

在校内直连环境中可按以下方式配置。需要 WebVPN 时改用 `login webvpn` 配置相应账号，再用 `transport webvpn` 选择访问方式。

```powershell
node .\zju-course\manage.mjs login zju
node .\zju-course\manage.mjs transport direct
node .\zju-course\manage.mjs status
```

邮箱、实验课等可按需使用 `login mail`、`login lab`，浙大邮箱使用客户端专用密码。校园配置与下载文件位于 `%LOCALAPPDATA%\CodexZju`。请勿上传账号目录、授权缓存或下载的个人资料。

## 操作与测试

发帖、发送邮件、提交选课志愿等操作先调用对应的 `preview` 工具。核对账号、对象和内容并获得授权后，使用同一 MCP 进程返回的 `previewId` 调用 `commit`。预览有效期为 10 分钟，仅能提交一次。结果不明确时先回查。

完成 `python setup.py` 后，可运行离线测试。测试使用模拟数据，无需真实账号。

```powershell
python -B -m unittest discover -s cc98-mcp
node --test zju-course/tests/selection-counts.test.mjs
```

## 许可和来源

本项目采用 [GNU GPL v3.0 only](LICENSE)。两套服务共享 [Anchorite-no/zju-skill-public](https://github.com/Anchorite-no/zju-skill-public/tree/d100c3169bac5cf61e5f1b46eb0b1b776703cea4)。安装时应用的[本地补丁](zju-course/windows-and-selection.patch)增加了查老师的 Windows 系统代理支持和教务待筛选人数解析。CC98 适配参考上游的论坛命令及请求频控。

上游的版权说明、移植来源和依赖许可证见[第三方声明](https://github.com/Anchorite-no/zju-skill-public/blob/d100c3169bac5cf61e5f1b46eb0b1b776703cea4/THIRD_PARTY_NOTICES.md)。课程资料、帖子和用户数据由各自权利人保留权利。
