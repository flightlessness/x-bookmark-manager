# X Bookmark Manager user guide · v0.2.2

[简体中文](GUIDE.md) · [Download and install](README.en.md) · [Roadmap](ROADMAP.en.md) · [Changelog](CHANGELOG.md)

## Start here

| Goal | In the Mac app |
| --- | --- |
| Try it first | Choose **Run self-test**, then try the temporary library from the app menu. Closing it discards trial data. |
| Organize saved links | Choose **Open local library**. No Chrome or X login is required. |
| Read bookmarks from X | Choose **Use dedicated Chrome** → **Sign in to X** → **Reopen library** → **Sync X bookmarks**. |
| Change modes | Choose **Switch mode** and wait for background tasks to finish saving. |
| Back up your library | Choose **Show data folder**, then quit before copying files. |

The Mac app bundles Python and Playwright. It uses your installed Google Chrome for sync. You need no browser extension or separate driver. For the Python ZIP, follow the [terminal instructions](README.en.md#python-edition).

## Import links

Choose **Paste post links** and paste a note or a list of links from `x.com` or `twitter.com`. Choose **Import locally**. The result shows how many items were added or skipped. Importing the same post twice keeps one copy, even across domains.

Importing a link does not bookmark it on X. **Fetch details** sends post IDs to FxTwitter to retrieve available text, authors and images. New posts from X sync also trigger this lookup. Loading images can contact external media hosts.

Avatars open X profiles. Click an author name on a card to filter that author’s local bookmarks. **Retry last batch** retries only the posts that still failed after the most recent fetch. **Retry all failed** includes earlier failures. Confirmed deleted posts and suspended authors are skipped.

**Refetch missing details** handles posts that still lack an author, text or cover. It retries FxTwitter first. If the post still cannot be read, signed-in dedicated Chrome opens the original post and saves any author, text, cover and canonical link it can read. Chrome only reads the page. Failed lookups keep the local bookmark and the original-post link.

The home page shows a collapsed **Failed fetches** section when some posts still lack details. You can retry every failed item or only the last batch.

You can also select posts and choose **Refetch details**. The same FxTwitter then Chrome path is used. Failures keep the local bookmark and original-post link.

## Sync bookmarks

Sign in to X in the dedicated Chrome window and verify the account. Use one account per library. If the account cannot be confirmed or does not match the library, sync stops writing. Switch back to the original account. Open **Sync X bookmarks** on the home page and click the button with the same label. Keep your Mac awake and the app running. Check the final count and completion status. Sync and bookmark removal cannot run at the same time.

- The first sync attempts to read the entire list. Later runs look for new posts and can stop after 12 consecutive bookmarks match the previous order.
- A partial sync can add posts it found. It cannot prove that every bookmark was read. New items are deduplicated by post ID. Saved media is preferred when available.
- **Full reconciliation** checks for removals on X. After reaching the end, the app checks previously seen posts missing from the current list against the same account. Only confirmed removals move to local trash. Inconclusive results preserve your copies.
- Deleted or unavailable posts may be marked as unavailable while saved text, authors and covers remain accessible. The marker clears if a later check confirms the post is visible again.

## Search and categorize

The home page loads 48 cards first and continues as you scroll. **Select all matching** includes every bookmark in the current query, including cards that have not been scrolled into view.

Create a category under the category row. After you select a category, you can rename or delete it. Move one post using its category control, or select multiple posts and move them together. Each bookmark belongs to at most one category. Deleting a category returns its posts to the uncategorized view. Combine category, keyword and author filters to narrow the results.

On iPhone, the cover or original-post link can open the X app. Use the web link if that fails.

## Remove bookmarks

**Removing a bookmark changes your X account. Restoring it from trash restores only the local copy.**

Filter by author, category or keyword before selecting items. Check the active account and selection count carefully, especially when selecting all matches. Choose **Remove selected bookmarks** and confirm.

Confirmed unavailable, deleted or suspended posts move to local trash only. The batch continues. Unread pages, load failures and unconfirmed results keep the local bookmark. If a click result is unclear and the account can be checked, the manager reads the post once more and does not click again.

The Mac app opens up to 8 original-post pages together in dedicated Chrome. A single failure is recorded and the remaining posts continue. The home page keeps a collapsed failure list, with **Retry all failed removals** and **Retry last failed removals**. Quitting or switching modes finishes pages that are already open and does not start the remaining items.

## Following groups

Open the following page. Extract your [X archive](https://help.x.com/en/managing-your-account/how-to-download-your-x-archive), select `data/following.js` and all following segments from the same archive, then preview and confirm. A UTF-8 CSV can also supply `account_id` or `user_id` with optional `username`, `display_name` and `bio`.

Each confirmed import replaces the current following roster. Use a complete file from the same account. Missing accounts retain their notes and groups. Search by name, handle, bio or note. Assign multiple groups or flag accounts for review. A review flag does not unfollow anyone.

Following groups stay on this computer. X List sync is paused. Bookmark sync does not need X Lists.

## Phone access on the same Wi-Fi

On Mac, set a unique `X_BOOKMARK_LAN_PASSWORD` in the data folder’s `.env` file and restart. Open **Phone access** on the Mac home page. Visit the displayed address in your phone browser and use the credentials shown on the Mac. Refresh the Mac page if the address changes. Phone access always uses port 8765. If that port is busy, startup fails.

Wi-Fi and Tailscale password protection can be turned off separately. Both default to on. Turning off Wi-Fi protection does not turn off Tailscale protection. Keep `X_BOOKMARK_LAN_PASSWORD` in `.env`; clearing it turns phone access off.

Away from home, sign in to the same Tailscale account on the Mac and phone, keep Tailscale online, and open the Tailscale address from the Mac home page. Do not enable Tailscale Funnel, and keep port 8765 and the Chrome debugging port off the public internet.

Keep the Mac awake and the app running. Wi-Fi access uses HTTP, so use a trusted network. Tailscale access is encrypted and still meant for your own devices.

## Backup and migration

1. Choose **Show data folder**. The Python ZIP stores data in its extracted folder. The Mac app, Python edition and earlier previews use separate libraries.
2. Wait for tasks to finish and quit. Back up `bookmarks.db` and `bookmark_media/` together if present. On a new Mac, run the app once, quit, and back up any destination files before replacing them.
3. Copy the database and media folder, reopen the app and check counts, categories and images before discarding the old copy. Sign in again. Keep configuration, session files, tokens, logs, reports and personal screenshots private.

To upgrade the Mac app, quit the previous version, back up the library, then replace the app. The data folder stays the same.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Chrome missing | Install Google Chrome in the system or personal Applications folder under its original name. Restart the manager. |
| Chrome opens signed out | The dedicated profile is separate. Choose **Sign in to X** and check that you can view bookmarks there. |
| Incomplete sync | Check for expired login, rate limits or interrupted pagination. Keep local copies and retry later. |
| Text or images missing | Check connectivity and post availability. Retry fetching details later, or use **Refetch missing details**. You can still organize saved links. |
| Empty library after upgrading | Check the edition and data folder. Back up both copies before migrating. |
| Port 8765 is busy | Close the program using that port, then start the manager again. It will not switch to another port. |

## Diagnostic reports

Most users can use regular sync. If you have a `bookmark_diagnostic_*.json` report, select it in the home-page sync panel and preview it before importing. Partial reports can add posts already read. Posts removed after the report was collected are skipped. A newer sync can add them again.

Two identical lists suggest the end was reached. Only an explicit end signal with a verified pagination chain confirms completeness. Advanced Python users with a configured Chrome debugging connection can activate the virtual environment and run `python scripts/diagnostics/bookmark_sync_diagnostic.py`. The Mac app handles its own browser connection.
