from pathlib import Path
import ast
import shutil

app_path = Path("app.py")
backup_path = Path("backups/app.py.before-delete-integration")

if not app_path.exists():
    raise SystemExit("找不到 app.py，停止修改。")

if not backup_path.exists():
    raise SystemExit("找不到原始备份，停止修改。")

source = app_path.read_text(encoding="utf-8")

def replace_once(old, new, label):
    global source
    count = source.count(old)
    if count != 1:
        raise RuntimeError(
            f"{label}：预期匹配 1 处，实际匹配 {count} 处。"
        )
    source = source.replace(old, new, 1)
    print("完成：", label)

# 数据库删除函数
replace_once(
    "    update_metadata, get_fetch_candidates,\n"
    "    get_metadata_counts\n"
    ")",
    "    update_metadata, get_fetch_candidates,\n"
    "    get_metadata_counts,\n"
    "    prepare_delete, finalize_delete, fail_delete\n"
    ")",
    "导入数据库删除函数"
)

# X 网页请求模块
replace_once(
    "from dotenv import load_dotenv",
    "from dotenv import load_dotenv\n\n"
    "from x_web import (\n"
    "    delete_bookmark as x_delete_bookmark,\n"
    "    XWebError\n"
    ")",
    "导入 X 删除模块"
)

# CSRF Token
replace_once(
    'def render_home(message="", query=""):',
    'def get_csrf_token():\n'
    '    token = session.get("csrf_token")\n'
    '    if not token:\n'
    '        token = secrets.token_urlsafe(32)\n'
    '        session["csrf_token"] = token\n'
    '    return token\n\n\n'
    'def render_home(message="", query=""):',
    "添加 CSRF Token 函数"
)

# 模板参数
replace_once(
    '        connected=bool(tokens and tokens.get("access_token"))\n'
    '    )',
    '        connected=bool(tokens and tokens.get("access_token")),\n'
    '        csrf_token=get_csrf_token()\n'
    '    )',
    "传递 CSRF Token"
)

# 删除路由
route_anchor = '@app.route("/import-notes", methods=["POST"])'

route_code = '''@app.route("/delete-bookmark", methods=["POST"])
def delete_bookmark_route():
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get("csrf_token", "")

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(submitted_token, expected_token)
    ):
        return render_home("请求验证失败，请刷新页面后重试。"), 400

    tweet_id = request.form.get("tweet_id", "").strip()

    if not tweet_id.isdigit():
        return render_home("Tweet ID 格式不正确。"), 400

    try:
        prepared = prepare_delete(tweet_id)
    except Exception:
        app.logger.exception("准备取消收藏时，本地数据库发生错误")
        return render_home("本地数据库操作失败，未向 X 发送请求。"), 500

    if not prepared:
        return render_home("本地收藏中不存在这条帖子。"), 404

    try:
        x_delete_bookmark(tweet_id)
    except XWebError as exc:
        fail_delete(tweet_id, str(exc))
        return redirect("/?" + urlencode({"message": f"取消收藏失败：{exc}"}))
    except Exception:
        fail_delete(tweet_id, "发生未预期的请求错误")
        app.logger.exception("取消 X 收藏时发生未预期错误")
        return redirect("/?" + urlencode({
            "message": "取消收藏时发生错误，本地收藏已保留。"
        }))

    try:
        finalized = finalize_delete(tweet_id)
    except Exception:
        app.logger.exception("X 已确认取消收藏，但本地更新失败")
        return render_home(
            "X 已确认取消收藏，但本地数据库更新失败。"
            "请暂时不要重复操作这条帖子。"
        ), 500

    if not finalized:
        return render_home(
            "X 已确认取消收藏，但本地归档记录异常。"
            "请暂时不要重复操作这条帖子。"
        ), 500

    return redirect("/?" + urlencode({
        "message": "已从 X 取消收藏，并从本地收藏库移除。"
    }))


'''

replace_once(
    route_anchor,
    route_code + route_anchor,
    "添加删除 POST 路由"
)

# 卡片按钮
card_anchor = '''                    </span>
                </div>
            </div>
        </article>'''

card_replacement = '''                    </span>
                    <form action="/delete-bookmark" method="post"
                          onsubmit="return confirm('确定要从 X 取消收藏这条帖子吗？此操作会同步影响你的 X 账号。');"
                          style="margin:0; flex-shrink:0;">
                        <input type="hidden" name="tweet_id"
                               value="{{ item.tweet_id }}">
                        <input type="hidden" name="csrf_token"
                               value="{{ csrf_token }}">
                        <button type="submit"
                                style="background:#a32626; margin:0; padding:7px 12px; font-size:12px;">
                            取消收藏
                        </button>
                    </form>
                </div>
            </div>
        </article>'''

replace_once(
    card_anchor,
    card_replacement,
    "添加卡片删除按钮"
)

# 修改前先检查 Python 语法
ast.parse(source)

# 再保存一份本次修改前的副本
shutil.copy2(app_path, Path("backups/app.py.pre-delete-patch"))

app_path.write_text(source, encoding="utf-8")
print("\napp.py 修改成功，语法预检查通过。")
