# X Bookmark Manager · Local preview

[Overview](README.md) · [简体中文](README.zh-CN.md) · **English guide**

Save X posts to a searchable library on your computer. Import links from notes, filter by author or category, and keep local copies of post text and images. You can start without signing in to X.

The launcher and web interface are in Chinese. This guide pairs the labels you’ll see with instructions in English.

**[Download ZIP](https://raw.githubusercontent.com/flightlessness/x-bookmark-manager/2eca1c30b1e41af8dadad59887d1f8ed9b800835/downloads/x-bookmark-manager-preview.zip)** · [SHA-256 checksum](https://raw.githubusercontent.com/flightlessness/x-bookmark-manager/2eca1c30b1e41af8dadad59887d1f8ed9b800835/downloads/x-bookmark-manager-preview.zip.sha256) · [Report an issue](https://github.com/flightlessness/x-bookmark-manager/issues)

## Which version should I use?

- **For everyday use**, download the ZIP above. It includes the launcher, Chinese and English instructions, and the license. You can use it without Git.
- **For the latest changes**, see the [changelog](CHANGELOG.md) or clone `main`. Code and documentation may change between downloads. The app does not update automatically. [Back up your data](#privacy-and-backups) before upgrading.
- **For the original preview**, see [v0.1.0-preview.1](https://github.com/flightlessness/x-bookmark-manager/releases/tag/v0.1.0-preview.1). The checksum above applies only to the ZIP linked at the top of this page.

## Get started

1. Install [Python 3.11 or later](https://www.python.org/downloads/). On Windows, enable the Python launcher or add Python to PATH. Install [Google Chrome](https://www.google.com/chrome/) only if you want to sync bookmarks with X.
2. Extract the entire ZIP into a private, writable folder you plan to keep. The app stores its database there. Avoid shared folders and directories that sync to the cloud.
3. Start the app as shown below. The first launch needs internet access to install dependencies. The launcher creates a virtual environment and a unique local secret. Keep the terminal window open.

| System | Start the app | Command from the extracted folder |
| --- | --- | --- |
| macOS | Double-click `Start.command` | `python3 start.py` |
| Windows (pending device testing) | Double-click `Start.bat` | `py -3 start.py` |
| Linux (pending device testing) | Open a terminal | `python3 start.py` |

### Mode 1 · Organize links locally

Press **Enter** at the mode prompt to select **1**. Your browser opens the manager.

1. Click **粘贴帖子链接** (Paste post links). Paste a post URL or a note containing several links from `x.com` or `twitter.com`.
2. Click **导入收藏到本地** (Import locally). Try importing the same link again. The app skips duplicate post IDs.
3. Open **管理分类** (Manage categories), create a category, and use **分类** (Category) on a post to move it. Select the category to see its posts.
4. To fetch post text, authors, and images, click **开始自动获取** (Fetch details). This sends post IDs to FxTwitter.

This mode disables Chrome bookmark sync and removal. If you previously authorized and linked an X List, list updates can still sync. Press **Enter** in the terminal to exit and wait for background tasks to finish.

### Mode 2 · Sync bookmarks with X

1. Restart the app and enter `2`. The manager opens a separate Chrome profile. Use it only for this task.
2. Type `login` in the terminal and press Enter. Sign in on X in the dedicated window and verify the account. Use one X account per database and run one instance at a time.
3. Type `open` to return to the manager. Click **同步 X 收藏** (Sync X bookmarks), then click the button with the same label. The first sync can take a while. Subsequent syncs look for new bookmarks.
4. Type `quit` and press Enter to save and exit. Closing a browser tab alone leaves the service running.

**Removing bookmarks changes your X account.** Check the account and selection before using **取消选中的收藏** (Remove selected bookmarks). **打开回收站** (Open trash) lets you restore a local copy only.

**全量核对** (Full reconciliation) checks older bookmarks too. It moves confirmed removals to local trash. Login expiry, rate limits, or changes to X can interrupt a sync. Check the result before relying on the archive.

## Privacy and backups

- Importing links does not add them to your X account. Fetching details manually or automatically after sync sends post IDs to FxTwitter. Loading images can contact external media hosts. X List sync requires separate authorization and may incur API charges.
- Access defaults to this computer. Optional phone access over Wi-Fi is macOS-only and uses HTTP. Keep password protection on, use a trusted network, and keep the app and Chrome debugging ports off the public internet.
- Quit before backing up `bookmarks.db` and the `bookmark_media/` folder, if present. To upgrade, extract the new version elsewhere, run it once, then quit. Back up any existing destination files before copying your data over. Keep the old folder until you’ve verified your bookmarks.
- Never share a used installation folder. Keep `.env`, `.runtime/` (browser sessions and logs), `tokens*.json`, reports, images, and databases private. Sign in and authorize again when moving to a new computer.

## Troubleshooting

| Symptom | What to try |
| --- | --- |
| Double-clicking does nothing | Run the command in the table above to see the error. Check your Python version. Linux may need a separate `venv` package. |
| Dependency installation fails | Check access to PyPI and package availability for your Python version and OS, then restart the launcher. |
| The browser does not open | Copy the local URL printed in the terminal. The default port is 8765. If it’s busy, the app can choose another port. OAuth requires the registered callback address. |
| Sync fails | Restart in mode 2 and check that you can open your bookmarks in the dedicated Chrome window. |
| The secret key is empty | Run `python3 -c "import secrets; print(secrets.token_hex(32))"` and set `FLASK_SECRET_KEY` in `.env` to the result. On Windows, replace `python3` with `py -3`. Keep the value private. |

## Command line and tests

Use `python3 start.py --local` or `python3 start.py --chrome` to skip the mode prompt. To install dependencies and prepare the configuration without starting the server, run `python3 start.py --setup`.

Run the regression tests with `.venv/bin/python -m unittest discover -s tests -v`. On Windows, use `.venv\Scripts\python.exe` as the interpreter. The tests use temporary databases and simulated responses.

The [user guide](GUIDE.md), [maintenance guide](AGENTS.md), and [roadmap](ROADMAP.md) are available in Chinese.

## License

Copyright © 2026 flightlessness

The public edition is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). It comes without warranty.
