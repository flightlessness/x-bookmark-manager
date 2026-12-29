# X 收藏管理器 · v0.2.2

[English](README.en.md) · [使用指南](GUIDE.md) · [开发计划](ROADMAP.md) · [更新记录](CHANGELOG.md)

按关键词或作者搜索 X 收藏，分类整理，并在 Mac 上保留已获取的正文和图片。

**[下载 Mac 安装包](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-mac-arm64.dmg)** · [SHA-256](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-mac-arm64.dmg.sha256) · [Python 版 ZIP](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-python.zip) · [ZIP 校验](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-python.zip.sha256) · [全部下载](https://github.com/flightlessness/x-bookmark-manager/releases/tag/v0.2.2)

**电脑已有 [Google Chrome](https://www.google.com/chrome/)？** Mac 独立版内置 Python、Playwright 和浏览器驱动。同步收藏只需联网并登录 X，无需终端、浏览器扩展、Python 版 ZIP 或 X 开发者账号。

![X 收藏管理器界面](docs/bookmarks.svg)

## Mac 独立版

**Apple 芯片 · macOS 26 · 支持简体中文和英文**

1. 打开 DMG，将「X Bookmark Manager」拖到「应用程序」。Mac ZIP 内是同一款应用。此版本使用临时签名，未经 Apple 公证。打开前请核对来源和对应的 SHA-256。若系统无法验证开发者，请参阅 [Apple 说明](https://support.apple.com/zh-cn/102445)。若提示损坏或含恶意软件，请停止。
2. 启动后点击「运行自检」。自检使用临时数据检查内置工具和本地服务，不会验证 X 登录状态。
3. 选择「打开本地收藏库」即可粘贴链接、搜索和分类，无需登录。也可以从应用菜单选择「临时体验」，关闭后会清空试用数据。

从上一版本升级时，先退出并备份，再替换应用。v0.2.2 沿用原收藏库。

### 同步 X 收藏

1. 选择「使用专用 Chrome」。如果已打开本地收藏库，先点「切换模式」。
2. 在启动窗口点「登录 X」，在新打开的 Chrome 窗口中确认账号。这个窗口使用独立的浏览器资料，每个收藏库建议只用一个 X 账号。
3. 点「重新打开收藏库」，在首页打开「同步 X 收藏」，再点同名按钮。保持 Mac 唤醒，完成后查看结果。

**取消收藏会修改 X 账号。** 回收站只能恢复本地副本。结束使用时请在启动窗口点「退出」。

点「显示数据文件夹」查看独立版的收藏库。正式版与 Python 版、预览版的数据相互独立。迁移前退出两个版本，备份目标文件，再复制 `bookmarks.db` 和 `bookmark_media/`。核对数据前保留旧目录。请重新登录，勿复制浏览器会话。

Mac 独立版遇到问题，请查看[故障排查](GUIDE.md#故障排查)。下方安装步骤仅适用于 Python 版 ZIP。

## Python 版

启动时在模式菜单输入 `en` 或 `zh`，启动器会记住选择。网页顶部的 English / 简体中文可单独切换此浏览器的显示语言。帖子正文、笔记和自定义分类保留原文。解压后即可按下方说明使用，无需克隆仓库。更新时请从[项目首页](https://github.com/flightlessness/x-bookmark-manager)获取新包，先按下文备份数据，再解压到新目录。旧包不会自动更新。

### 第一次打开

1. 安装 [Python 3](https://www.python.org/downloads/)（3.11 或更新版本，开发环境使用 3.15）。Windows 安装时请启用 Python 启动器或加入 PATH。需要同步 X 时再安装 [Google Chrome](https://www.google.com/chrome/)。
2. 完整解压到自己有写入权限、打算长期保存的文件夹。避免放到共享或自动同步的目录。首次启动需要联网下载 Python 依赖，启动器会生成独立环境和本机密钥。日常使用无需 Git、Node.js 或 X 开发者账号。
3. 按下表启动，保留终端窗口。首次建议直接按回车，选择模式 1。

| 系统 | 如何启动 | 终端备用命令（先进入解压目录） |
| --- | --- | --- |
| macOS | 双击 `Start.command` | `python3 start.py` |
| Windows（待实机验证） | 双击 `Start.bat` | `py -3 start.py` |
| Linux（待实机验证） | 打开终端 | `python3 start.py` |

### 模式 1 · 先试试本地整理

浏览器自动打开管理器。点击首页「粘贴帖子链接」，粘贴一条自己保存的帖子链接，点「导入收藏到本地」。再粘贴一次，结果应显示跳过重复。在分类行下方新建一个分类，移动刚导入的帖子，切到该分类查看。无需登录 X。

此模式禁用通过 Chrome 同步和取消收藏。手动补全会联网，关注分组仅保存到本地。退出时回到终端按回车，等任务完成再关窗口。

### 模式 2 · 同步自己的 X 收藏

1. 重启并输入 `2`。管理器会打开独立的 Chrome 窗口。只在这个窗口登录自己的 X 账号，勿用它处理无关业务。
2. 在终端输入 `login` 并回车，确认当前账号。在终端输入 `open` 回到管理器，点击「同步 X 收藏」。首次读取可能需要一些时间。请勿同时运行多个实例或在同一份数据库里切换 X 账号。
3. 输入 `quit` 并回车，等提示关闭后再退出终端。仅关闭浏览器标签页不会停止服务。

**取消收藏会真正修改 X 账号。** 先核对账号和选中数量。本地回收站只能恢复本地副本。全量核对可能将确认已在 X 取消的条目移入回收站。X 页面变化、登录过期或限流可能导致同步不完整，请查看结果提示。

## 数据去向与备份

- 本地导入链接不会主动同步到 X。手动补全和 X 同步后的自动补全会把帖子 ID 发给 FxTwitter，并从媒体来源下载图片。显示外部图片也可能发出网络请求。FxTwitter 读不到时，可用已登录的专用 Chrome 只读补全，不会取消收藏。
- 默认仅本机可访问。手机访问仅适用于 Mac：同一 Wi-Fi 可用 HTTP；离开局域网后可用 Tailscale 打开同一管理器。手机访问固定使用端口 8765；该端口被占用时启动失败。Wi-Fi 和 Tailscale 的密码验证可分别关闭，默认都需要密码。不要开启 Tailscale Funnel，也不要把服务或 Chrome 调试端口暴露到公网。
- 退出程序后备份 `bookmarks.db` 和 `bookmark_media/`（如果存在）。升级时先解压新版本，启动一次后退出，再把旧数据复制到新目录。覆盖前先备份目标文件。保留旧目录直到核对完成。
- 不要把使用过的整个目录发给别人。`.env`、`.runtime/`（含浏览器登录状态和日志）、`tokens*.json`、诊断报告、数据库和图片均可能含私人信息。换机时建议重新登录和授权。

## Python 版常见问题

| 情况 | 解决办法 |
| --- | --- |
| 双击没反应 | 在解压目录打开终端，用上表的备用命令查看报错。确认 Python 版本，Linux 还需安装发行版对应的 venv 组件。 |
| 下载依赖失败 | 检查能否访问 PyPI，确认 Python 版本和平台有对应的安装包，再次运行启动器。 |
| 浏览器没打开 | 复制终端显示的本机地址。管理器固定使用端口 8765；如被占用，启动会失败并提示先关闭占用程序。OAuth 回调需要与登记地址一致。 |
| 同步失败 | 确认选择了模式 2，并在专用 Chrome 里打开 X 收藏页检查登录状态。 |
| 提示密钥为空 | 运行 `python3 -c "import secrets; print(secrets.token_hex(32))"`，将输出填入 `.env` 的 `FLASK_SECRET_KEY`。Windows 可把 python3 换成 py -3。请勿分享输出。 |

## 继续使用

[使用指南](GUIDE.md)包含增量同步、全量核对、回收站、关注分组和手机访问。命令行可用 `python3 start.py --local` 或 `python3 start.py --chrome` 直接进入对应模式。

开发者可运行 `python3 start.py --setup` 只安装依赖和创建配置，然后用 `.venv/bin/python -m unittest tests.test_manager tests.test_lan_access -v` 检查导入、搜索、分类、回收站、取消收藏和访问控制。Windows 将解释器路径换为 `.venv\Scripts\python.exe`。测试使用临时数据库和模拟响应。

## 许可证

Copyright © 2026 flightlessness

本项目的公开版采用 [GNU 通用公共许可证第 3 版](LICENSE)（`GPL-3.0-only`），不提供任何担保。
