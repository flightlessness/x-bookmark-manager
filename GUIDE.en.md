# X Bookmark Manager user guide · v0.2.0

[简体中文](GUIDE.md) · [Download and install](README.en.md) · [Roadmap](ROADMAP.en.md) · [Changelog](CHANGELOG.md)

**Main branch source note** · The v0.2.1 changes preserve bookmarks when removal cannot be confirmed. Confirmed unavailable posts can be moved to local trash only. X List sync is paused; local following groups remain available. The published v0.2.0 download follows its own version notes.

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

## Sync bookmarks

Sign in to X in the dedicated Chrome window and verify the account. Use one account per library. Open **Sync X bookmarks** and click the button with the same label. Keep your Mac awake and the app running. Check the final count and completion status.

- The first sync attempts to read the entire list. Later runs look for new posts and can stop after 12 consecutive bookmarks match the previous order.
- A partial sync can add posts it found. It cannot prove that every bookmark was read. New items are deduplicated by post ID. Saved media is preferred when available.
- **Full reconciliation** checks for removals on X. After reaching the end, the app checks previously seen posts missing from the current list against the same account. Only confirmed removals move to local trash. Inconclusive results preserve your copies.
- Deleted or unavailable posts may be marked as unavailable while saved text, authors and covers remain accessible. The marker clears if a later check confirms the post is visible again.

## Search and categorize

Use **Manage categories** to create a category. Move one post using its category control, or select multiple posts and move them together. Each bookmark belongs to at most one category. Deleting a category returns its posts to the uncategorized view. Combine category, keyword and author filters to narrow the results.

On iPhone, the cover or original-post link can open the X app. Use the web link if that fails.

## Remove bookmarks

**Removing a bookmark changes your X account. Restoring it from trash restores only the local copy.**

Filter by author, category or keyword before selecting items. Check the active account and selection count carefully, especially when selecting all matches. Choose **Remove selected bookmarks** and confirm. The app processes posts individually and moves confirmed removals to local trash. A failed or uncertain result stops the batch. Check progress in the library before retrying.

## Following groups

Open the following page. Extract your [X archive](https://help.x.com/en/managing-your-account/how-to-download-your-x-archive), select `data/following.js` and all following segments from the same archive, then preview and confirm. A UTF-8 CSV can also supply `account_id` or `user_id` with optional `username`, `display_name` and `bio`.

Each confirmed import replaces the current following roster. Use a complete file from the same account. Missing accounts retain their notes and groups. Search by name, handle, bio or note. Assign multiple groups or flag accounts for review. A review flag does not unfollow anyone.

**Version note for v0.2.0** — X List sync is separate from bookmark sync and is scheduled to be paused. Skip it when setting up bookmarks. If you previously linked a group, changing one member can still update X and incur API charges. Unlink existing bindings on the X List sync page before making local-only edits.

## Phone access on the same Wi-Fi

On Mac, set a unique `X_BOOKMARK_LAN_PASSWORD` in the data folder’s `.env` file and restart. Open the phone access section on the Mac home page. Visit the displayed address in your phone browser and use the credentials shown on the Mac. Refresh the Mac page if the address changes.

Keep the Mac awake and the app running. This connection uses HTTP. Use a trusted network and keep password protection enabled. Disabling protection lets other devices with access to that address operate the library. Clear the setting and restart to turn off phone access.

## Backup and migration

1. Choose **Show data folder**. The Python ZIP stores data in its extracted folder. The Mac app, Python edition and earlier previews use separate libraries.
2. Wait for tasks to finish and quit. Back up `bookmarks.db` and `bookmark_media/` together if present. On a new Mac, run the app once, quit, and back up any destination files before replacing them.
3. Copy the database and media folder, reopen the app and check counts, categories and images before discarding the old copy. Sign in again. Keep configuration, session files, tokens, logs, reports and personal screenshots private.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Chrome missing | Install Google Chrome in the system or personal Applications folder under its original name. Restart the manager. |
| Chrome opens signed out | The dedicated profile is separate. Choose **Sign in to X** and check that you can view bookmarks there. |
| Incomplete sync | Check for expired login, rate limits or interrupted pagination. Keep local copies and retry later. |
| Text or images missing | Check connectivity and post availability. Retry fetching details later. You can still organize saved links. |
| Empty library after upgrading | Check the edition and data folder. Back up both copies before migrating. |

## Diagnostic reports

Most users can use regular sync. If you have a `bookmark_diagnostic_*.json` report, select it on the sync page and preview it before importing. Partial reports can add posts already read. Posts removed after the report was collected are skipped. A newer sync can add them again.

Two identical lists suggest the end was reached. Only an explicit end signal with a verified pagination chain confirms completeness. Advanced Python users with a configured Chrome debugging connection can activate the virtual environment and run `python scripts/diagnostics/bookmark_sync_diagnostic.py`. The Mac app handles its own browser connection.
