# X 收藏管理器 · 本地预览版

**简体中文** · [English](README.md) · [英文操作指南](README.en.md)

![X 收藏管理器 · 在本机整理收藏](docs/bookmarks.svg)

用浏览器搜索、分类和备份自己的 X 收藏。每个人在自己的电脑上运行一份，数据库留在解压目录。这个版本仍在测试。

**[下载本地版 ZIP](https://raw.githubusercontent.com/flightlessness/x-bookmark-manager/2eca1c30b1e41af8dadad59887d1f8ed9b800835/downloads/x-bookmark-manager-preview.zip)** · [SHA-256 校验文件](https://raw.githubusercontent.com/flightlessness/x-bookmark-manager/2eca1c30b1e41af8dadad59887d1f8ed9b800835/downloads/x-bookmark-manager-preview.zip.sha256) · [详细使用指南](GUIDE.md) · [反馈问题](https://github.com/flightlessness/x-bookmark-manager/issues)

**先试用**　按回车进入本地模式，粘贴一条链接，再导入一次即可验证自动去重。要同步个人收藏，再选择专用 Chrome 模式。

支持批量导入、按作者和分类筛选、增量同步、全量核对、回收站和关注分组。优先在 macOS 上测试。请勿在公开反馈中上传数据库、登录信息或完整诊断报告。

## 选哪个版本

- **第一次使用**，下载上方 ZIP 并完整解压。包内有启动器、中英文说明和许可证。启动器和网页界面目前为中文，无需 Git。
- **想看最新改动**，查看 [更新记录](CHANGELOG.md)或克隆本仓库的 `main` 分支。源码和说明可以先于下载包更新。已解压的程序不会自动升级，换版本前请先[备份数据](#数据去向与备份)。
- **查找历史版本**，[v0.1.0-preview.1](https://github.com/flightlessness/x-bookmark-manager/releases/tag/v0.1.0-preview.1) 保留了最初的预发布包。上方校验文件只对应上方 ZIP。

## 第一次打开

1. 安装 [Python 3](https://www.python.org/downloads/)（3.11 或更新版本，开发环境使用 3.15）。Windows 安装时请启用 Python 启动器或加入 PATH。需要同步 X 时再安装 [Google Chrome](https://www.google.com/chrome/)。
2. 完整解压到自己有写入权限、打算长期保存的文件夹。避免放到共享或自动同步的目录。首次启动需要联网下载 Python 依赖，启动器会生成独立环境和本机密钥。日常使用无需 Git、Node.js 或 X 开发者账号。
3. 按下表启动，保留终端窗口。首次建议直接按回车，选择模式 1。

| 系统 | 如何启动 | 终端备用命令（先进入解压目录） |
| --- | --- | --- |
| macOS | 双击 `Start.command` | `python3 start.py` |
| Windows（待实机验证） | 双击 `Start.bat` | `py -3 start.py` |
| Linux（待实机验证） | 打开终端 | `python3 start.py` |

### 模式 1 · 先试试本地整理

浏览器自动打开管理器。点击首页「粘贴帖子链接」，粘贴一条自己保存的帖子链接，点「导入收藏到本地」。再粘贴一次，结果应显示跳过重复。展开「管理分类」新建一个分类，移动刚导入的帖子，切到该分类查看。无需登录 X。

此模式禁用通过 Chrome 同步和取消收藏。手动补全会联网，已单独授权并绑定的 X List 仍可同步。退出时回到终端按回车，等任务完成再关窗口。

### 模式 2 · 同步自己的 X 收藏

1. 重启并输入 `2`。管理器会打开独立的 Chrome 窗口。只在这个窗口登录自己的 X 账号，勿用它处理无关业务。
2. 在终端输入 `login` 并回车，确认当前账号。在终端输入 `open` 回到管理器，点击「同步 X 收藏」。首次读取可能需要一些时间。请勿同时运行多个实例或在同一份数据库里切换 X 账号。
3. 输入 `quit` 并回车，等提示关闭后再退出终端。仅关闭浏览器标签页不会停止服务。

**取消收藏会真正修改 X 账号。** 先核对账号和选中数量。本地回收站只能恢复本地副本。全量核对可能将确认已在 X 取消的条目移入回收站。X 页面变化、登录过期或限流可能导致同步不完整，请查看结果提示。

## 数据去向与备份

- 本地导入链接不会主动同步到 X。手动补全和 X 同步后的自动补全会把帖子 ID 发给 FxTwitter，并从媒体来源下载图片。显示外部图片也可能发出网络请求。X List 同步需单独授权，可能产生 API 费用。
- 默认仅本机可访问。手机局域网访问仅适用于 Mac，使用 HTTP，请只在可信网络开启并保留密码。不要把服务或 Chrome 调试端口暴露到公网。
- 退出程序后备份 `bookmarks.db` 和 `bookmark_media/`（如果存在）。升级时先解压新版本，启动一次后退出，再把旧数据复制到新目录。覆盖前先备份目标文件。保留旧目录直到核对完成。
- 不要把使用过的整个目录发给别人。`.env`、`.runtime/`（含浏览器登录状态和日志）、`tokens*.json`、诊断报告、数据库和图片均可能含私人信息。换机时建议重新登录和授权。

## 常见问题

| 情况 | 解决办法 |
| --- | --- |
| 双击没反应 | 在解压目录打开终端，用上表的备用命令查看报错。确认 Python 版本，Linux 还需安装发行版对应的 venv 组件。 |
| 下载依赖失败 | 检查能否访问 PyPI，确认 Python 版本和平台有对应的安装包，再次运行启动器。 |
| 浏览器没打开 | 复制终端显示的本机地址。默认端口为 8765，如被占用可能自动换端口。OAuth 回调需要与登记地址一致。 |
| 同步失败 | 确认选择了模式 2，并在专用 Chrome 里打开 X 收藏页检查登录状态。 |
| 提示密钥为空 | 运行 `python3 -c "import secrets; print(secrets.token_hex(32))"`，将输出填入 `.env` 的 `FLASK_SECRET_KEY`。Windows 可把 python3 换成 py -3。请勿分享输出。 |

## 继续使用

[使用指南](GUIDE.md)包含增量同步、全量核对、回收站、关注分组、X List 和手机访问。部分界面沿用 Mac 字样。命令行可用 `python3 start.py --local` 或 `python3 start.py --chrome` 直接进入对应模式。

开发者可先看[维护指南](AGENTS.md)和[后续计划](ROADMAP.md)。运行 `python3 start.py --setup` 只安装依赖和创建配置，然后用 `.venv/bin/python -m unittest discover -s tests -v` 做本地回归测试。Windows 将解释器路径换为 `.venv\Scripts\python.exe`。测试使用临时数据库和模拟响应。

## 许可证

Copyright © 2026 flightlessness

本项目的公开版采用 [GNU 通用公共许可证第 3 版](LICENSE)（`GPL-3.0-only`），不提供任何担保。
