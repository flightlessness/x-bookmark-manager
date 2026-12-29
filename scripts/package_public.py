"""Read only the public files used by the Mac build."""
from pathlib import Path

FILES = (
    '.env.example',
    '.gitignore',
    'GUIDE.md',
    'LICENSE',
    'README.en.md',
    'README.md',
    'Start.bat',
    'Start.command',
    'app.py',
    'bookmark_media.py',
    'chrome_control.py',
    'database.py',
    'following.py',
    'lan_access.py',
    'requirements.txt',
    'scripts/desktop/launcher.py',
    'scripts/diagnostics/bookmark_sync_diagnostic.py',
    'start.py',
    'static/bookmark-bulk.js',
    'static/bookmark-dialog.css',
    'static/bookmark-dialog.js',
    'static/bookmark-sync.js',
    'static/bookmark-theme.css',
    'static/bookmark-theme.js',
    'static/following.css',
    'static/following.js',
    'static/list-order.js',
    'templates/bookmark_cards.html',
    'templates/bookmark_categories.html',
    'templates/bookmark_dialog.html',
    'templates/bookmark_sync.html',
    'templates/bookmark_theme_control.html',
    'templates/bookmark_theme_head.html',
    'templates/cover_layout.html',
    'templates/following.html',
    'templates/following_cards.html',
    'templates/following_form_fields.html',
    'templates/following_groups.html',
    'templates/following_lists.html',
    'templates/list_order.html',
    'templates/post_text.html',
    'templates/x_post_links.html',
    'tests/test_lan_access.py',
    'tests/test_manager.py',
    'tests/test_regressions.py',
    'ui_language.py',
    'ui_strings.py',
    'x_list_sync.py',
    'x_web.py',
)

def files(root):
    root = Path(root).resolve()
    result = {}
    for name in FILES:
        path = root / name
        if path.resolve(strict=True) != path:
            raise ValueError(name)
        result[name] = path.read_bytes().decode("utf-8")
    return result
