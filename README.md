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

## 可选配置

- **X OAuth**：填写 `X_CLIENT_ID` 和 `X_REDIRECT_URI`。回调指向应用的 `/callback`，并须与 X 应用里登记的地址完全一致。在本机示例中，回调地址是 `http://127.0.0.1:8765/callback`。
- **与 Chrome 同步删除**：应用连接到已登录 X 的本地 Chrome 调试会话，默认地址为 `http://127.0.0.1:9223`。不同端口可通过 `X_BOOKMARK_CDP_URL` 配置。
- **局域网访问**：`python app.py` 会监听所有网络接口的 8765 端口。日常只在本机使用时，可以用上面的 Flask 启动命令。

`.env`、`tokens.json` 和 `bookmarks.db` 由本机保管。克隆源码后，新环境需要重新配置；迁移收藏数据时需另外备份数据库。
