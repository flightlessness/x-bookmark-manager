# X Bookmark Manager roadmap

[简体中文](ROADMAP.md) · [Installation](README.en.md) · [User guide](GUIDE.en.md) · [Changelog](CHANGELOG.md)

The main branch includes the v0.2.1 source changes. See Releases for published downloads.

## Current focus

The baseline is v0.2.0 on Apple silicon with macOS 26 and an existing Google Chrome installation. These are verification targets. Some checks still require a separate Mac or a test account.

| Priority | Acceptance criteria |
| --- | --- |
| 1 · Clean install | Download, open, run self-test, import, deduplicate and restart on another Mac without developer tools. No manual Python, Playwright, driver or extension setup. |
| 2 · Chrome sync | Verify sign-in, initial sync, incremental sync, full reconciliation, quit and relaunch with a test account. Confirm the everyday browser profile remains separate. |
| 3 · Recovery | Test lost connectivity, expired sessions, rate limits, interrupted pagination and unexpected Chrome exits. Preserve local copies when results are uncertain and avoid duplicate operations. |
| 4 · Upgrades | Verify categories, text and images after backup, restore and upgrade. Check both languages, download links, release contents and checksums against the source. |

We plan to pause X List sync while keeping local following groups. The released v0.2.0 still exposes this option. Bookmark sync works independently of X Lists.

## Checks still needed

- Test opening original posts from an iPhone and verify the fallback web link.
- Check pagination against live X responses. Seeing the same sequence twice only suggests the end was reached.

## Earlier ideas without a scheduled release

Author filters and bulk removal already exist. A direct author action with a count preview remains an idea. Cards display saved text and covers. Expanded reading and multi-image views are also under consideration. Interface and external workflow tests need wider coverage.

Other ideas include editable AI summaries and category suggestions, tags and media filters, personal notes and full-text search, file previews and export, resuming interrupted metadata jobs, and remote phone access over a private network.
