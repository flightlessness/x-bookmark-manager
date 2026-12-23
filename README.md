# X Bookmark Manager

**English** · [简体中文](README.zh-CN.md) · [Full guide](README.en.md) · [Changelog](CHANGELOG.md)

![X Bookmark Manager — a local library for saved posts](docs/bookmarks.svg)

Turn links from X and Twitter into a searchable library on your computer. Paste links from notes, find a post by author or keyword, and group related posts into categories.

**[Download for Mac](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-mac-arm64.dmg)** · [SHA-256](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-mac-arm64.dmg.sha256) · [Python ZIP](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-python.zip) · [ZIP checksum](https://github.com/flightlessness/x-bookmark-manager/releases/download/v0.2.0/X-Bookmark-Manager-0.2.0-python.zip.sha256) · [All downloads](https://github.com/flightlessness/x-bookmark-manager/releases/tag/v0.2.0)

## Mac app

For Apple silicon running macOS 26. Python is included. Choose English or 简体中文 in the launcher.

1. Open the DMG, drag **X Bookmark Manager** into Applications and start it. This build is ad hoc signed and has not been notarized by Apple. If macOS cannot verify the developer, check the source and checksum first. See [Apple’s instructions](https://support.apple.com/102445). Stop if macOS reports damage or malware.
2. Choose **Run self-test**, then **Open local library**. Try **Paste post links** → **Import locally** without signing in. The app menu also offers a temporary library that clears on close.
3. To sync with X, install Google Chrome, choose **Switch mode** → **Use dedicated Chrome** and sign in there. Back up your library before making changes.

Use **Show data folder** to find your Mac library. The app starts separately from the Python edition and earlier previews. To migrate, quit both copies, back up the destination, and copy only `bookmarks.db` and `bookmark_media/`. Keep your old folder until you check your data. Sign in again instead of moving browser sessions.

## Python edition

Use the Python ZIP with Python 3.11+ on macOS, Windows or Linux. Extract it into a private folder and run `Start.command`, `Start.bat` or `python3 start.py` respectively. The first launch needs internet access. Windows and Linux have not been tested on physical devices. [Setup and backup guide](README.en.md)

## Choose how to use it

| What you want to do | Where to start |
| --- | --- |
| Organize saved links | **Local mode** · Search, categorize, and filter by author without signing in. |
| Save post text and covers | **Fetch details** · Sends post IDs to FxTwitter and downloads available media. |
| Import your X bookmarks | **Chrome mode** · Sign in to your own account in a dedicated Google Chrome window. |
| Review accounts you follow | **Following** · Import a following archive and build groups. X List sync requires separate authorization. |

**Removing a bookmark on X changes your account.** Trash restores only the local copy. Check the account and selection before confirming an action.

## Keep your library

Close the manager before backing up `bookmarks.db` and `bookmark_media/`. The Python ZIP stores your data in the extracted folder. Keep it when upgrading. Never attach your working folder, browser session or database to an issue.

[Backup and troubleshooting](README.en.md#privacy-and-backups) · [中文使用指南](GUIDE.md) · [Report an issue](https://github.com/flightlessness/x-bookmark-manager/issues) · [Roadmap](ROADMAP.md) · [Contributor notes](AGENTS.md) · [GPL-3.0-only](LICENSE)
