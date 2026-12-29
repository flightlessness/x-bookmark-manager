# X Bookmark Manager

[简体中文](README.zh-CN.md) · [User guide](GUIDE.en.md) · [Installation & troubleshooting](README.en.md) · [Roadmap](ROADMAP.en.md) · [Changelog](CHANGELOG.md)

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

## Where your data goes

- **Show data folder** opens your library. Quit before copying `bookmarks.db` and `bookmark_media/` for backup. Keep browser sessions and configuration private.
- Fetching post details sends post IDs to FxTwitter. If FxTwitter cannot read a post, the signed-in dedicated Chrome window can fill in missing details without changing bookmarks. External media hosts may receive image requests. [Read about sync, privacy and recovery](GUIDE.en.md).
- Phone access uses port 8765 on the same Wi-Fi, or Tailscale when you are away. Do not enable Tailscale Funnel.
- Use the [Python edition](README.en.md#python-edition) only if you prefer running the scripts yourself. It has its own data folder.

## License

Copyright © 2026 flightlessness

The public edition is licensed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). It comes without warranty.
