# X 收藏管理器

在本机浏览和整理 X 收藏。项目使用 Flask 提供界面，以 SQLite 保存收藏，可从笔记导入 X 链接。

## 本地运行

以下命令在仓库根目录执行。当前依赖版本来自开发环境（Python 3.15）。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
python -c 'import secrets; print(secrets.token_hex(32))'
```

把最后一条命令生成的值填到 `.env` 的 `FLASK_SECRET_KEY`，然后启动：

```sh
python -m flask --app app run --host 127.0.0.1 --port 8765
```

打开 <http://127.0.0.1:8765>。首次启动会在仓库目录创建空的 `bookmarks.db`。仅使用本地界面时，X 配置项可以留空。按 Ctrl+C 停止服务。

## 首次导入收藏

1. 在首页找到 **导入 Notes 收藏**。
2. 粘贴包含 X 帖子链接的笔记，也可以逐行粘贴链接。支持 `x.com` 和 `twitter.com` 的帖子链接。
3. 点击 **导入收藏到本地**。页面会显示新增和跳过的重复条数，导入条目会出现在首页。单纯导入链接无需登录 X。

## 从 X 诊断报告导入

在项目根目录激活虚拟环境，连接已登录 X 的 Chrome 调试会话，然后运行：

```sh
python scripts/diagnostics/bookmark_sync_diagnostic.py
```

X 将收藏页跳转到 History 时，脚本会滚动 Bookmarks 标签，并记录页面实际显示的收藏。这类报告标记为部分采集，适合预览和导入读到的条目。

在应用首页打开 **从 X 诊断报告导入**，选择生成的 `bookmark_diagnostic_*.json`，预览后确认新增。报告显示采集不完整时，仍可以导入已经读到的帖子。已有本地收藏会保留。网页导入会写入本地 SQLite，采集脚本生成的诊断报告保留在本机。

## 迁移到另一台电脑

1. 在旧电脑退出应用，等待正在进行的同步结束，并备份仓库根目录的 `bookmarks.db`。
2. 在新电脑克隆仓库，按上方步骤安装依赖并配置新的 `.env`。
3. 在应用停止时，将备份的 `bookmarks.db` 放到新电脑的仓库根目录。如果目标位置已有同名数据库，先备份它。启动应用后，在首页确认收藏已恢复。

需要使用 X OAuth 时，在新电脑重新授权。`.env`、`tokens.json` 和数据库都应通过本地或私密备份管理。

## 可选配置

- **X OAuth**：填写 `X_CLIENT_ID` 和 `X_REDIRECT_URI`。回调指向应用的 `/callback`，并须与 X 应用里登记的地址完全一致。在本机示例中，回调地址是 `http://127.0.0.1:8765/callback`。
- **与 Chrome 同步删除**：应用连接到已登录 X 的本地 Chrome 调试会话，默认地址为 `http://127.0.0.1:9223`。不同端口可通过 `X_BOOKMARK_CDP_URL` 配置。
- **局域网访问**：`python app.py` 会监听所有网络接口的 8765 端口。日常只在本机使用时，可以用上面的 Flask 启动命令。

