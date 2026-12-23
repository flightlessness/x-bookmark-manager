# X Bookmark Manager

**English** · [简体中文](README.zh-CN.md) · [Full guide](README.en.md) · [Changelog](CHANGELOG.md)

![X Bookmark Manager — a local library for saved posts](docs/bookmarks.svg)

Turn links from X and Twitter into a searchable library on your computer. Paste links from notes, find a post by author or keyword, and group related posts into categories.

**[Download ZIP](https://raw.githubusercontent.com/flightlessness/x-bookmark-manager/2eca1c30b1e41af8dadad59887d1f8ed9b800835/downloads/x-bookmark-manager-preview.zip)** · [SHA-256 checksum](https://raw.githubusercontent.com/flightlessness/x-bookmark-manager/2eca1c30b1e41af8dadad59887d1f8ed9b800835/downloads/x-bookmark-manager-preview.zip.sha256) · [Report an issue](https://github.com/flightlessness/x-bookmark-manager/issues)

**Current download** · Python 3.11+ · Tested on macOS · Chinese interface with an [English walkthrough](README.en.md). Windows and Linux launchers are available for testing.

## Try it without signing in

1. Install [Python](https://www.python.org/downloads/), unpack the ZIP in a private folder and launch the app. On macOS, double-click `Start.command`. On Windows, use `Start.bat`. On Linux, run `python3 start.py` in that folder.
2. Keep the terminal open. The first launch downloads dependencies. Press **Enter** for local mode.
3. In the browser, click **粘贴帖子链接** (Paste post links), paste a post URL and click **导入收藏到本地** (Import locally). Try the same URL again to see duplicate detection in action.

## Choose how to use it

| What you want to do | Where to start |
| --- | --- |
| Organize saved links | **Local mode** · Search, categorize, and filter by author without signing in. |
| Save post text and covers | **Fetch details** · Sends post IDs to FxTwitter and downloads available media. |
| Import your X bookmarks | **Chrome mode** · Sign in to your own account in a dedicated Google Chrome window. |
| Review accounts you follow | **Following** · Import a following archive and build groups. X List sync requires separate authorization. |

**Removing a bookmark on X changes your account.** Trash restores only the local copy. Check the account and selection before confirming an action.

## Keep your library

Close the manager before backing up `bookmarks.db` and `bookmark_media/`. The ZIP stores your data in the extracted folder. Keep it when upgrading. Never attach your working folder, browser session or database to an issue.

[Backup and troubleshooting](README.en.md#privacy-and-backups) · [中文使用指南](GUIDE.md) · [Roadmap](ROADMAP.md) · [Contributor notes](AGENTS.md) · [GPL-3.0-only](LICENSE)
