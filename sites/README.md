# X 收藏管理器 · 私有 Sites 版

这个目录是 Sites 的独立源码根目录。网站通过 ChatGPT 登录读取 D1 和 R2。Mac 上的 Flask、SQLite 和专用 Chrome 继续负责采集与核对 X 收藏。

## 当前交接

第 1 版已发布到[私有站点](https://flightlessness-x-archive.slowvine16.chatgpt.site/)，访问名单仅包含所有者。项目 ID 在 `.openai/hosting.json`。首次迁移已完成，手机流量验收见下文。后续发布继续使用同一项目。

## 构建和发布

在本目录运行 `node build.mjs` 和 `node --test test.mjs`。这两条命令使用支持 `node:sqlite` 的 Node 版本。构建产物是 `dist/server/index.js`。Sites 打包时会带上 `drizzle/` 下的 SQL 和迁移日志。

在具有 Sites 仓库网络访问的会话中，再次核对站点所有者、访问名单和已发布版本。通过 Sites 的源码工作流程把本目录提交到站点专属仓库，打包当前提交并发布为仅所有者可见的版本。macOS 上启动打包工具时设置环境变量 `COPYFILE_DISABLE=1`，避免归档夹带 AppleDouble 元数据。取得实际发布归档后，从管理器仓库根目录运行 `make verify-sites-archive ARCHIVE=/绝对路径/site.tar.gz`，通过后把同一归档交给私有发布工具。源码根目录必须是本目录，避免打包本地管理器中的配置和数据。发布成功后，以 Sites 返回的正式网址为准。

## 首次迁移和增量更新

从本地管理器仓库根目录运行。Mac 服务访问配置在权限为 0600 的 `.env.sites`。上传器验证固定站点地址，只向该站点发送凭证。服务令牌与站点运行环境的上传密钥分别用于通过 Sites 私有网关和上传接口。

```sh
.venv/bin/python scripts/sites_upload.py inspect
.venv/bin/python scripts/sites_upload.py sample
.venv/bin/python scripts/sites_upload.py sync
```

- `inspect` 只读本机 SQLite，汇总收藏、作者、分类、关注、分组关系、回收站和图片数量。
- `sample` 测试匿名请求是否被私有网关拦截，并上传每种记录最多两条、一张缓存图片。上传器从 D1 重新读取样本内容，从 R2 读取图片字节，比对 SHA-256。之后可在手机登录预览。
- `sync` 首次也会执行样本检查，成功后才导入完整收藏。上传器按 D1 摘要比对差异，按哈希核对 R2 图片。同一帖子的移除和回收站变化合并在一个事务中。仅在记录全部复核通过后才保存本地进度。
- 完成首次完整导入并重启本地管理器后，每分钟检查一次本地变化。Mac 暂时断网、管理器退出或关机时，已同步的收藏继续保存在 Sites。下次运行时重新核对差异。手动运行 `sync` 可以立即核对。
- 手机上移动收藏、设为未分类、创建、改名或删除分类都写入 D1。Mac 上传时保留云端修改。云端分类目前只在 Sites 中显示。缓存命中的封面和头像从 R2 读取，其余可用图片沿用原有 X 图片链接。

## 手机验收

发布并导入样本后，在手机关闭 Wi-Fi，登录站点所有者的 ChatGPT 账号。用一条样本搜索正文，点击头像筛选博主，再指定一个分类并刷新。用未登录的独立浏览器确认私有访问要求。完成全量迁移后再跑一次增量同步，确认分类保留。Mac 停机后，用手机流量重新打开站点，搜索已同步内容、查看一张已缓存图片并修改分类。第一版所有云端操作都无需调用 X 官方 API。
