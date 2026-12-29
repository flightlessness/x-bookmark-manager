# X Bookmark Manager · v0.2.2

[Overview](README.md) · [简体中文](README.zh-CN.md) · [User guide](GUIDE.en.md) · [Roadmap](ROADMAP.en.md)

Search your X bookmarks by keyword or author, group them into categories, and keep a local copy of fetched text and images.

**[Download for Mac](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-mac-arm64.dmg)** · [SHA-256](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-mac-arm64.dmg.sha256) · [Python ZIP](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-python.zip) · [ZIP checksum](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.2/X-Bookmark-Manager-0.2.2-python.zip.sha256) · [All downloads](https://github.com/flightlessness/x-bookmark-manager/releases/tag/v0.2.2)

**Already have [Google Chrome](https://www.google.com/chrome/)?** The Mac app includes Python, Playwright and its browser driver. Bookmark sync needs internet access and an X login. You can skip the Python ZIP. You won’t need Terminal, a browser extension or an X developer account.

![X Bookmark Manager library](docs/bookmarks.svg)

## Mac app

**Apple silicon · macOS 26 · English and Simplified Chinese**

1. Open the DMG and drag **X Bookmark Manager** to Applications. The Mac ZIP contains the same app. This build is ad hoc signed and has not been notarized by Apple. Check the source and matching SHA-256 before opening. See [Apple’s guidance](https://support.apple.com/102445) if prompted. Stop if macOS reports damage or malware.
2. Launch the app and choose **Run self-test**. It checks the bundled tools and local service using temporary data. It does not test your X login.
3. Choose **Open local library** to paste links, search, and organize posts. No sign-in is required. To try it without saving changes, use the temporary library in the app menu.

Quit the previous version and back up your library before replacing the app. v0.2.2 keeps the same data folder.

### Sync with X

1. Select **Use dedicated Chrome**. If the library is already open, choose **Switch mode** first.
2. Click **Sign in to X** in the launcher. Check the account in the new Chrome window. This profile is separate from your everyday browser. Use one account per library.
3. Choose **Reopen library** and open **Sync X bookmarks** on the home page. Click the button of the same name. Keep the Mac awake and check the result when the sync finishes.

**Removing bookmarks changes your X account.** Trash restores only your local copy. Use **Quit** in the launcher to stop the app.

Use **Show data folder** to find your Mac library. The app starts separately from the Python edition and earlier previews. To migrate, quit both copies, back up the destination, and copy only `bookmarks.db` and `bookmark_media/`. Keep your old folder until you check your data. Sign in again instead of moving browser sessions.

For Mac troubleshooting, see the [user guide](GUIDE.en.md#troubleshooting). The remaining setup steps apply only to the Python ZIP.

## Python edition

Type `en` or `zh` at the mode prompt to save your launcher language. Use **English** or **简体中文** at the top of the manager to save a language for that browser. Posts, notes and custom category names keep their original text.

You can use this ZIP without Git. To upgrade, back up your data first, download a new ZIP from the [project page](https://github.com/flightlessness/x-bookmark-manager), and extract it into a new folder. Existing installations do not update automatically.

Use one X account per library. If sync stops after an account change, return to the original account in dedicated Chrome. Back up any older library that contains multiple accounts before making changes.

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
3. Create a category under the category row, use **Category** on a post to move it, then select that category to see its posts.
4. To fetch post text, authors, and images, click **Fetch details**. This sends post IDs to FxTwitter.

This mode disables Chrome bookmark sync and removal. Following groups stay local. Press **Enter** in the terminal to exit and wait for background tasks to finish.

### Mode 2 · Sync bookmarks with X

1. Restart the app and enter `2`. The manager opens a separate Chrome profile. Use it only for this task.
2. Type `login` in the terminal and press Enter. Sign in on X in the dedicated window and verify the account. Use one X account per database and run one instance at a time.
3. Type `open` to return to the manager. Click **Sync X bookmarks**, then click the button with the same label. The first sync can take a while. Subsequent syncs look for new bookmarks.
4. Type `quit` and press Enter to save and exit. Closing a browser tab alone leaves the service running.

**Removing bookmarks changes your X account.** Check the account and selection before using **Remove selected bookmarks**. **Open trash** lets you restore a local copy only.

**Full reconciliation** checks older bookmarks too. It moves confirmed removals to local trash. Login expiry, rate limits, or changes to X can interrupt a sync. Check the result before relying on the archive.

## Privacy and backups

- Importing links does not add them to your X account. Fetching details manually or automatically after sync sends post IDs to FxTwitter. Loading images can contact external media hosts. If FxTwitter cannot read a post, signed-in dedicated Chrome can fill in missing details without changing bookmarks.
- Access defaults to this computer. Optional phone access is macOS-only. On the same Wi-Fi it uses HTTP. Away from home, open the same manager over Tailscale. Phone access always uses port 8765; if that port is busy, startup fails. Wi-Fi and Tailscale password protection can be turned off separately, and both default to on. Do not enable Tailscale Funnel, and keep the app and Chrome debugging ports off the public internet.
- Quit before backing up `bookmarks.db` and the `bookmark_media/` folder, if present. To upgrade, extract the new version elsewhere, run it once, then quit. Back up any existing destination files before copying your data over. Keep the old folder until you’ve verified your bookmarks.
- Never share a used installation folder. Keep `.env`, `.runtime/` (browser sessions and logs), `tokens*.json`, reports, images, and databases private. Sign in and authorize again when moving to a new computer.

## Troubleshooting the Python edition

| Symptom | What to try |
| --- | --- |
| Double-clicking does nothing | Run the command in the table above to see the error. Check your Python version. Linux may need a separate `venv` package. |
| Dependency installation fails | Check access to PyPI and package availability for your Python version and OS, then restart the launcher. |
| The browser does not open | Copy the local URL printed in the terminal. The manager always uses port 8765. If that port is busy, startup fails and asks you to close the program that is using it. OAuth requires the registered callback address. |
| Sync fails | Restart in mode 2 and check that you can open your bookmarks in the dedicated Chrome window. |
| The secret key is empty | Run `python3 -c "import secrets; print(secrets.token_hex(32))"` and set `FLASK_SECRET_KEY` in `.env` to the result. On Windows, replace `python3` with `py -3`. Keep the value private. |

## Command line and tests

Use `python3 start.py --local` or `python3 start.py --chrome` to skip the mode prompt. To install dependencies and prepare the configuration without starting the server, run `python3 start.py --setup`.

Run the manager checks with `.venv/bin/python -m unittest tests.test_manager tests.test_lan_access -v`. On Windows, use `.venv\Scripts\python.exe` as the interpreter. These tests cover import, search, categories, trash, bookmark removal, and access control, using temporary databases and simulated responses.

See the [user guide](GUIDE.en.md) for following groups, phone access and recovery.

## License

Copyright © 2026 flightlessness

The public edition is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). It comes without warranty.
