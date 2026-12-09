# X 收藏管理器维护入口

Mac 端使用 Flask、SQLite 和专用 Chrome，私有 Sites 使用 Worker、D1 和 R2。安装、启动、备份见 [README.md](README.md)，发布和迁移见 [Sites 说明](sites/README.md)，开发计划见 [ROADMAP.md](ROADMAP.md)。

| 修改内容 | 从哪里开始 | 重点验证 |
| --- | --- | --- |
| 收藏导入、搜索、分类、回收站 | `app.py`、`database.py`、`templates/` | 重复导入、旧库升级、旧快照恢复、手动分类 |
| FxTwitter 补全与图片 | `app.py`、`bookmark_media.py` | 失败重试、暂停继续、逐条保存和缓存 |
| X 分页和核对 | `scripts/diagnostics/bookmark_sync_diagnostic.py`、`app.py` 的同步路由 | 缺页、重复游标、账号匹配、旧报告保护 |
| X 取消收藏 | `chrome_control.py`、`app.py` 的 remove_one_bookmark、`database.py` | 先存快照，确认远端结果后归档；覆盖双击和结果未知 |
| 关注、分组和 X Lists | `following.py`、`x_list_sync.py`、`templates/following*.html` | 待取关标签、分组与远端操作的边界 |
| 桌面启动和手机局域网访问 | `scripts/desktop/launcher.py`、`lan_access.py` | 关闭时等待任务完成、来源校验 |
| Sites 界面、存储、Mac 上传 | `sites/worker/`、`sites/drizzle/`、`scripts/sites_upload.py` | 匿名拦截、云端分类优先、D1/R2 回读 |

## 验证

- 从仓库根目录运行 `make check`。本机与 GitHub PR 使用同一入口。测试使用临时 SQLite、模拟 X 和本地 Worker。
- Flask 在导入时初始化数据库。测试先设置临时 DB_PATH 和密钥，再导入应用。改持久化字段时核对新库、旧库、元数据白名单、快照和恢复。
- X 操作先用模拟响应覆盖成功、失败和响应丢失。真实写操作实测使用指定的测试对象。
- Sites 源码根目录是 `sites/`。发布前对官方工具生成的实际归档运行 `make verify-sites-archive ARCHIVE=/绝对路径/site.tar.gz`。凭证、数据库、报告、缓存和备份仅留在本机。
- 路线图和更新记录在 GitHub 仓库维护。旧采集脚本在 `scripts/legacy/`，当前采集入口见上表。
