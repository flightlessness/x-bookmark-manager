# X 收藏管理器维护指南

这个项目把 X 帖子链接整理成一个本地收藏库。主流程是把 Notes 里的链接导入 SQLite，用 FxTwitter 补全帖子信息，再在网页里浏览、搜索和整理。取消 X 收藏通过已登录的 Chrome 单条执行。远端分页由独立脚本运行，网页可以预览报告并导入新增收藏。

## 启动和运行环境

- 安装依赖、创建 `.env` 和迁移数据库的步骤见 [README.md](README.md)。日常在仓库根目录激活 `.venv`，运行 `python -m flask --app app run --host 127.0.0.1 --port 8765`，然后打开 `http://127.0.0.1:8765`。
- [requirements.txt](requirements.txt) 固定 Flask、Playwright、python-dotenv 和 requests 的版本，开发依赖记录来自 Python 3.15。SQLite 使用 Python 标准库。
- [配置示例](.env.example) 中的 `FLASK_SECRET_KEY` 是启动所需的密钥，也用于 Flask 会话。X OAuth 的客户端 ID、回调地址及 Chrome 调试地址按需配置。设置 `X_BOOKMARK_LAN_PASSWORD` 后，桌面启动器和 `python app.py` 使用 `app.LISTEN_HOST` 启用手机访问。`lan_access.py` 对非本机请求检查同一 Wi-Fi 网段、当前 Wi-Fi 地址及写请求来源。局域网密码验证默认开启，Mac 本机首页可以切换，状态保存在 SQLite，并保留配置中的密码。
- `app.py` 在导入时创建 Flask 应用并调用 `database.init_db()`，初始化收藏和回收站表。测试可以先导入 `database.py` 并设置临时 `DB_PATH`，再导入应用。

## 模块和调用关系

```mermaid
flowchart LR
    UI["浏览器中的首页和回收站"] --> APP["app.py · Flask 路由、模板、任务"]
    APP --> DB["database.py · SQLite 读写"]
    DB --> DATA[("bookmarks.db")]
    APP --> FX["FxTwitter · 补全帖子信息"]
    APP --> OAuth["X OAuth · 可选授权"]
    OAuth --> TOKENS["tokens.json"]
    APP --> CTRL["chrome_control.py · 单条取消收藏"]
    CTRL --> CHROME["已登录的 Chrome · CDP"]
    CAPTURE["独立采集与诊断脚本"] --> CHROME
    CAPTURE --> REPORT["本地 ID 清单或诊断报告"]
    REPORT -->|"上传诊断报告"| APP
```

| 文件 | 用途 |
| --- | --- |
| [app.py](app.py) | 主入口。包含 Flask 路由、`HTML` 和 `TRASH_HTML` 两套 Jinja 模板、内嵌 CSS 和 JavaScript、FxTwitter 请求、线程任务状态和 OAuth 回调。 |
| [templates/bookmark_sync.html](templates/bookmark_sync.html) | 同步导入页，负责上传报告、展示采集状态和确认新增。 |
| [templates/post_text.html](templates/post_text.html) | 首页和回收站共用的正文、Article 链接和空状态模板。 |
| [database.py](database.py) | 管理数据库位置、表和增量迁移。负责导入去重相关查询、元数据读写、取消收藏前的快照和本地恢复。 |
| [chrome_control.py](chrome_control.py) | Playwright 连接本地 Chrome 调试端口，在新标签页里定位目标帖子、判断收藏状态、按需点击一次并等待确认。 |
| [x_web.py](x_web.py) | 提供 X 浏览器操作共用的 `XWebError`。取消收藏由 `chrome_control.py` 执行。 |
| [桌面启动器](scripts/desktop/launcher.py) | 启动和关闭本地 Flask 及专用 Chrome，按需打开 X 登录页或启动只读采集。 |
| [bookmark_media.py](bookmark_media.py) | 将补全时取得的 X CDN 封面和头像保存到本机，首页和回收站优先使用本地图片。 |
| [lan_access.py](lan_access.py) | 检查手机同 Wi-Fi 访问、身份验证和写请求来源。 |
| [bookmark_sync.py](scripts/legacy/bookmark_sync.py) | 较早的采集脚本。滚动 X 收藏页，递归提取和去重 Tweet ID，并在当前目录写入 `x_bookmark_ids.json`。 |
| [bookmark_sync_diagnostic.py](scripts/diagnostics/bookmark_sync_diagnostic.py) | 按请求和响应游标验证收藏分页。跳转到 History 时合并分页链和 Bookmarks 标签中实际显示的帖子。 |
| [bookmark_sync_probe2.py](scripts/legacy/bookmark_sync_probe2.py) | 检查初始响应中的分页相关字段。 |
| [bookmark_sync_probe3.py](scripts/legacy/bookmark_sync_probe3.py) | 检查时间线指令、条目结构和响应对象。 |
| [bookmark_sync_probe4.py](scripts/legacy/bookmark_sync_probe4.py) | 滚动数次，比较各页顶层帖子 ID 和上下游标。 |
| [bookmark_sync_probe5.py](scripts/legacy/bookmark_sync_probe5.py) | 对照请求分页参数、响应游标和指令类型。 |
| [.gitignore](.gitignore) | 排除本地密钥、数据库、备份、收藏导出、诊断报告和生成文件。 |

## 功能如何运行

### 导入、搜索和展示

首页表单向 `POST /import-notes` 提交粘贴的文本。路由从普通链接或 Markdown 链接中匹配 `x.com` 和 `twitter.com` 帖子地址，提取数字 Tweet ID，按 ID 跳过重复项，记录本次匹配位置 `source_order`。SQLite 用 `tweet_id` 主键维持唯一性，并把新记录的元数据状态设为 `pending`。导入链接可离线完成。

`GET /?q=...` 读取本地收藏，在 Python 中按正文、作者名、用户名、原帖地址和 Tweet ID 做不区分大小写的子串搜索，可与分类和博主筛选一起使用。首页把已记录 X 收藏顺序的条目排在前面，其余条目沿用本地导入顺序。首页以卡片展示，Article 封面优先于一般媒体缩略图。数据库保存封面、头像和原帖等地址，已缓存图片从本地加载。

分类名称保存在 `bookmark_categories`，收藏通过可空的 `category_id` 关联分类。旧 `category` 文本在升级时转换成关联。`POST /categories` 管理本地分类，`POST /categories/move` 移动单条或多条收藏。删除分类将相关收藏置为未分类。回收站恢复会保留仍存在的原分类。

### 补全帖子信息

`POST /start-fetch` 在同一把锁内取候选快照并登记任务，普通模式取 `pending`，批量重试取 `error`。后台线程逐条访问 FxTwitter，成功时写正文、作者、媒体类型、缩略图和可用的 Article 字段，失败时写 `error` 和错误摘要。缺失的 Article 字段保留已有值。`POST /retry-one` 可以重试单条。

`GET /fetch-progress` 向前端提供进度，`POST /pause-fetch` 和 `POST /resume-fetch` 控制线程在请求之间暂停或继续。已完成的条目逐条写入 SQLite，任务进度保存在当前 Flask 进程的内存里，进程重启后重新从数据库状态选候选。这套逻辑也依赖单进程共享状态。

### 取消 X 收藏和本地恢复

1. 首页的 `POST /delete-bookmark` 检查会话中的 CSRF token 和 Tweet ID。随后 `prepare_delete()` 将完整收藏快照写入 `deleted_bookmarks` 并标为 `pending`，此时原记录仍在。
2. `chrome_control.py` 连接 Chrome DevTools Protocol（CDP），默认地址为 `http://127.0.0.1:9223`。它在已登录 X 的浏览器会话中打开目标帖，页面显示已取消时直接通过，显示仍收藏时点击一次并等待页面确认。
3. 远端结果确认后，`finalize_delete()` 在同一 SQLite 事务里移除原记录并标记快照为 `synced`。浏览器操作失败时使用 `fail_delete()`，保留原记录并记录错误。远端已确认而本地提交失败时，路由会提示检查两侧状态。
4. `GET /trash` 展示快照及处理状态。`POST /restore-bookmark` 检查 CSRF 和已存在条目，只恢复 SQLite 里的收藏，并保留标为 `restored` 的历史。恢复动作不会在 X 上重新收藏。

`GET /connect` 和 `GET /callback` 提供另一条可选的 OAuth PKCE 授权流程。回调校验 state，交换并保存令牌及有效期，首页据 `tokens.json` 显示令牌状态。当前的 Notes 导入、FxTwitter 补全与 Chrome 取消收藏各自使用上文所述路径，Chrome 路径依赖浏览器自己的登录会话。

### X 收藏分页采集

采集脚本通过已登录的 Chrome 打开 X 收藏页、滚动并观察网页发出的请求。首页链接打开 `GET /sync`。`POST /sync/start` 在后台采集并去重写入新增 ID，`GET /sync/status` 提供进度和结果，同一个 Chrome 调试地址同一时间只执行一轮采集。也可以从命令行生成诊断 JSON，通过 `POST /sync/preview` 预览，再经 `POST /sync/import` 确认新增。部分采集也能导入已读到的新增内容。

诊断脚本从首屏开始对齐请求游标和响应底部游标，识别 `Bookmarks` 和 `BookmarkTimeline`。新版 History 首屏可从文档内嵌响应取得。脚本优先在当前 X 页面沿已有请求的游标直接读后续分页，接口变化时沿用浏览器滚动采集。独立运行诊断脚本时如需改端口，请通过进程环境变量设置 `X_BOOKMARK_CDP_URL`。`complete` 要求明确的 Bottom 终止指令、终止页没有后续游标、链路没有未恢复的请求错误或链外响应。浏览器发生网络错误后，同一游标后续返回的有效分页可以补足这一页。重复游标空白页需要两次读到相同有序列表才标为 `probable_end`。滚动采集还需要页面显示的末尾与分页吻合。其他未验明的结尾保留 `incomplete`。报告预览和写入时都会按采集时间排除较早报告中的已取消收藏。

网页默认使用增量同步。在可验证的分页前缀中读到与上次连续同序的 12 条收藏后结束，报告 `incremental`。首次同步、未遇到可靠重合或手动选择「全量核对」时继续读取。网页把可供下轮匹配的收藏顺序保存在 SQLite 的 `x_bookmark_sync_state`。

手动「全量核对」达到 `complete` 或 `probable_end` 后，可以复查以前从同一账号读到、本轮缺失的收藏。旧记录没有账号字段时，先检查收藏顺序是否与本轮连续重合。复查逐条打开原帖，只读收藏按钮状态。确认未收藏后，单个 SQLite 事务同时保存回收站快照并移除本地条目，状态为 `removed_on_x`。恢复后作为本地收藏保留。

## 数据文件和维护入口

- `bookmarks` 用 `tweet_id` 关联导入、卡片、元数据和恢复。旧数据库启动时由 `init_db()` 检查并补齐缺失字段。新增持久化字段时，检查新库建表与旧库迁移，再沿保存、更新、读取、展示和快照恢复逐处核对。元数据更新还有字段白名单。
- `deleted_bookmarks` 用同一个 Tweet ID 保存最近一次操作的完整 JSON 快照、时间和状态。旧快照可能缺少新增字段，恢复逻辑按当前表的列筛选快照。
- `bookmarks.db` 是本地数据，`backups/` 和 `*.bak*` 是历史源码或数据库副本。改功能从当前受 Git 跟踪的文件开始。迁移数据时停止应用后复制数据库，具体步骤见 [README.md](README.md)。
- `.env`、`tokens.json`、数据库、ID 导出和诊断报告可能包含私人数据，保留在本机或私密备份中。`.venv/` 是依赖环境，`__pycache__/` 是 Python 缓存，`.vscode/` 是本地编辑器设置。

## 修改和验证

路线图、更新记录等小型文档直接在 GitHub 仓库更新。

| 想改什么 | 从哪里开始 | 验证重点 |
| --- | --- | --- |
| 卡片、回收站或手机布局 | `app.py` 的两套内嵌模板和 `render_home()` | 桌面和手机布局、空状态、无封面、Article 卡片 |
| 导入、搜索或新增字段 | `import_notes()`、`render_home()` 和 `database.py` | 重复导入、旧库升级、搜索以及旧快照恢复 |
| 元数据来源或任务行为 | `fetch_one_metadata()`、`fetch_worker()`、进度路由 | 模拟接口成功和失败，检查失败项重试、暂停继续和逐条持久化 |
| 回收站或 X 取消收藏 | `delete_bookmark_route()`、`chrome_control.py` 和数据库快照函数 | 模拟远端成功、失败和已取消状态，核对本地归档、保留和恢复 |
| 远端分页与导入 | 诊断脚本、`/sync` 路由与导入模板 | 用固定样本覆盖重复游标、缺页、明确终止、重复导入和本地记录保留 |

可以在临时目录复制应用源码，使用临时密钥、新 SQLite 库和 Flask test client 验证本地流程。需要覆盖旧库升级时，用备份副本或构造的旧表。对 FxTwitter 和 Chrome 路径先用模拟响应验证逻辑，涉及真实 X 收藏变动的实测应选定专用测试帖子。首页和回收站的样式分别存放，调整共用外观时记得检查两边。
