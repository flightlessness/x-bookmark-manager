"""Language selection for Flask pages. Bookmark content stays in its original language."""
import os

from flask import abort, g, has_request_context, redirect, request, url_for

from ui_strings import english


VIEWS = {"index", "sync_home", "trash_route", "following_home", "following_lists"}
FILTERS = {"q", "author", "category", "manage_categories", "order", "scope", "group", "review", "account", "change"}


def view_filters():
    return {key: value for key, value in request.args.items() if key in FILTERS}


def language():
    if "ui_language" in g:
        return g.ui_language
    preference = request.cookies.get("bookmark-language") or os.getenv("X_BOOKMARK_LANGUAGE")
    if preference not in {"zh", "en"}:
        preference = request.accept_languages.best_match(["zh", "en"], default="zh")
    g.ui_language = preference
    return preference


def tr(text):
    return english(text) if has_request_context() and language() == "en" else text


def unit(count, label):
    if count == 1 and language() == "en":
        return {"条": "post", "条本地收藏": "local bookmark", "条显示结果": "result"}[label]
    return tr(label)


def install_language(app):
    def switch_url():
        view = request.endpoint if request.endpoint in VIEWS else "index"
        next_language = "zh" if language() == "en" else "en"
        return url_for("switch_language", view=view, lang=next_language, **view_filters())

    app.jinja_env.globals.update(tr=tr, unit=unit, ui_language=language, switch_url=switch_url)

    @app.get("/settings/language/<lang>/<view>")
    def switch_language(lang, view):
        if lang not in {"zh", "en"} or view not in VIEWS:
            abort(404)
        response = redirect(url_for(view, **view_filters()))
        response.set_cookie("bookmark-language", lang, max_age=31536000, httponly=True, samesite="Lax")
        return response

