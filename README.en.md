# X Bookmark Manager · v0.2.0

[Overview](README.md) · [简体中文](README.zh-CN.md) · **English guide**

**[Download for Mac](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-mac-arm64.dmg)** · [SHA-256](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-mac-arm64.dmg.sha256) · [Python ZIP](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-python.zip) · [ZIP checksum](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-python.zip.sha256) · [All downloads](https://github.com/flightlessness/x-bookmark-manager/releases/tag/v0.2.0)

## Mac app

For Apple silicon running macOS 26. Python is included. Choose English or 简体中文 in the launcher.

1. Open the DMG, drag **X Bookmark Manager** into Applications and start it. This build is ad hoc signed and has not been notarized by Apple. If macOS cannot verify the developer, check the source and checksum first. See [Apple’s instructions](https://support.apple.com/102445). Stop if macOS reports damage or malware.
2. Choose **Run self-test**, then **Open local library**. Try **Paste post links** → **Import locally** without signing in. The app menu also offers a temporary library that clears on close.
3. To sync with X, install Google Chrome, choose **Switch mode** → **Use dedicated Chrome** and sign in there. Back up your library before making changes.

Use **Show data folder** to find your Mac library. The app starts separately from the Python edition and earlier previews. To migrate, quit both copies, back up the destination, and copy only `bookmarks.db` and `bookmark_media/`. Keep your old folder until you check your data. Sign in again instead of moving browser sessions.

## Python edition

Type `en` or `zh` at the mode prompt to save your launcher language. Use **English** or **简体中文** at the top of the manager to save a language for that browser. Posts, notes and custom category names keep their original text.

You can use this ZIP without Git. To upgrade, back up your data first, download a new ZIP from the [project page](https://github.com/flightlessness/x-bookmark-manager), and extract it into a new folder. Existing installations do not update automatically.

### Get started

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

1. Click **Paste post links**. Paste a post URL or a note containing several links from `x.com` or `twitter.com`.
2. Click **Import locally**. Try importing the same link again. The app skips duplicate post IDs.
3. Open **Manage categories**, create a category, and use **Category** on a post to move it. Select the category to see its posts.
4. To fetch post text, authors, and images, click **Fetch details**. This sends post IDs to FxTwitter.

This mode disables Chrome bookmark sync and removal. If you previously authorized and linked an X List, list updates can still sync. Press **Enter** in the terminal to exit and wait for background tasks to finish.

### Mode 2 · Sync bookmarks with X

1. Restart the app and enter `2`. The manager opens a separate Chrome profile. Use it only for this task.
2. Type `login` in the terminal and press Enter. Sign in on X in the dedicated window and verify the account. Use one X account per database and run one instance at a time.
3. Type `open` to return to the manager. Click **Sync X bookmarks**, then click the button with the same label. The first sync can take a while. Subsequent syncs look for new bookmarks.
4. Type `quit` and press Enter to save and exit. Closing a browser tab alone leaves the service running.

**Removing bookmarks changes your X account.** Check the account and selection before using **Remove selected bookmarks**. **Open trash** lets you restore a local copy only.

**Full reconciliation** checks older bookmarks too. It moves confirmed removals to local trash. Login expiry, rate limits, or changes to X can interrupt a sync. Check the result before relying on the archive.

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

For more on following groups, X Lists, and phone access, open `GUIDE.md` in the extracted folder or read the [Chinese guide online](https://github.com/flightlessness/x-bookmark-manager/blob/main/GUIDE.md).

## License

Copyright © 2026 flightlessness

The public edition is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). It comes without warranty.
