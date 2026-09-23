"""CLI entry point and high-level command implementations.

Provides the `ghostwriter` console script and the three main commands:
  - list:      List Ghost posts
  - publish:   Publish Markdown to Ghost (and optionally sync to WeChat)
  - sync:      Sync a Ghost article to a WeChat draft
"""

import json
import os
import sys
from datetime import datetime, timezone

import requests

from .config import load_config, set_config_value, show_config, config_path
from .ghost import (
    ghost_api_delete,
    ghost_api_get,
    ghost_api_post,
    ghost_api_put,
    get_ghost_article,
    get_ghost_authors,
    get_ghost_posts,
    upload_image_to_ghost,
)
from .lexical import md_to_ghost_lexical
from .normalize import normalize_title
from .pipeline import extract_images, process_html
from .wechat import (
    create_wechat_draft,
    get_wechat_token,
    upload_permanent_material,
)


# ── Sync: Ghost article → WeChat draft ───────────────────────

def sync_article(article_id, preview_only=False):
    """Sync a Ghost article to a WeChat draft.

    Args:
        article_id: Ghost post ID.
        preview_only: If True, save HTML to /tmp instead of creating a draft.

    Returns:
        True on success, False on failure.
    """
    config = load_config()

    action = "预览" if preview_only else "同步"
    print(f"[*] 开始{action} Ghost 文章 {article_id} → 微信草稿")

    # 1. Get Ghost article
    print("[*] 获取 Ghost 文章...")
    ghost_data = get_ghost_article(article_id, config)
    posts = ghost_data.get("posts", [])
    if not posts:
        print(f"[!] 未找到文章: {article_id}")
        return False
    article = posts[0]

    title = normalize_title(article.get("title", "无标题"))
    author = article.get("primary_author", {}).get("name", "")
    html_content = article.get("html", "")
    feature_image = article.get("feature_image")
    custom_excerpt = (
        article.get("custom_excerpt") or article.get("excerpt", "")
    )

    print(f"[+] 标题: {title}")
    print(f"[+] 状态: {article.get('status')}")

    # In preview mode, skip all WeChat API calls
    if not preview_only:
        wc = config["wechat"]
        print("[*] 获取微信 access_token...")
        token = get_wechat_token(wc["appid"], wc["secret"])
        print(f"[+] token: {token[:20]}...")

        # Author field: max 8 bytes for WeChat
        author_for_wechat = "国冰"
        if author and len(author.encode("utf-8")) <= 8:
            author_for_wechat = author

        # Upload cover image (permanent material)
        thumb_media_id = ""
        if feature_image:
            print(f"[*] 上传封面图（永久素材）...")
            thumb_media_id, _ = upload_permanent_material(token, feature_image)
            if thumb_media_id:
                print(f"[+] 封面图 media_id: {thumb_media_id}")
            else:
                print(f"[!] 封面上传失败，将创建无封面草稿")

        # Extract and upload content images
        images = extract_images(html_content)
        image_map = {}
        if images:
            print(f"[*] 发现 {len(images)} 张内容图片，开始上传...")
            for img_url in images:
                media_id, wechat_url = upload_permanent_material(token, img_url)
                if wechat_url:
                    image_map[img_url] = wechat_url
                    print(f"  [+] {img_url[:60]}... → {wechat_url[:60]}...")
    else:
        # Preview: no WeChat token needed, keep original image URLs
        author_for_wechat = author if author else "国冰"
        thumb_media_id = ""
        image_map = {}

    # Run HTML processing pipeline
    final_html = process_html(html_content, image_map)

    # Output result
    print(
        f"[*] 标题字节: {len(title.encode('utf-8'))} | "
        f"作者: {author_for_wechat!r}"
    )
    print(f"[*] 最终 HTML 预览:\n{final_html[:500]}...")
    print(f"[*] HTML 总长: {len(final_html)} 字符")

    if preview_only:
        preview_path = f"/tmp/wechat_preview_{article_id}.html"
        with open(preview_path, "w", encoding="utf-8") as f:
            f.write(final_html)
        print(f"\n[+] 完整 HTML 已保存到: {preview_path}")
        print(f"[+] 用浏览器打开即可预览效果")
        return True

    print("[*] 创建微信草稿...")
    digest = custom_excerpt
    if not digest:
        digest = article.get('excerpt', '')[:200]

    success, msg = create_wechat_draft(
        token, title, author_for_wechat, final_html,
        thumb_media_id, digest,
    )
    print(f"[+] {msg}")
    return success


# ── List posts ───────────────────────────────────────────────

def list_posts(limit=20):
    """List Ghost posts via the Admin API.

    Args:
        limit: Max number of posts to show (default 20, use 'all' for unlimited).
    """
    config = load_config()
    data = get_ghost_posts(config, limit=limit, status="all")
    posts = data.get("posts", [])
    print(f"共 {len(posts)} 篇:\n")
    for p in posts:
        tag = "📝" if p.get("status") == "published" else "📄"
        print(
            f"{tag} [{p.get('status')}] {p.get('title')} | "
            f"id={p.get('id')}"
        )


# ── Publish: Markdown → Ghost ────────────────────────────────

def _derive_excerpt(lexical_json):
    """Extract the first paragraph of a Lexical doc as the excerpt."""
    lex_data = json.loads(lexical_json)
    for child in lex_data["root"]["children"]:
        if child.get("type") == "paragraph":
            texts = [
                c.get("text", "")
                for c in child.get("children", [])
                if c.get("type") == "extended-text"
            ]
            return "".join(texts)[:200]
    return ""


def _resolve_author_id(author_slug, config):
    """Resolve an author slug to a Ghost author id.

    Content API first, then the local `authors.<slug>` config map.
    Returns None when nothing matches.
    """
    author_id = None
    try:
        authors_data = get_ghost_authors(config)
        for a in authors_data.get("authors", []):
            if a.get("slug") == author_slug:
                author_id = a["id"]
                break
        if not author_id:
            author_id = authors_data.get("authors", [{}])[0].get("id")
    except Exception:
        pass
    if not author_id:
        author_id = config.get("authors", {}).get(author_slug)
    return author_id


def publish_md_to_ghost(md_path, config,
                        title=None,
                        slug=None,
                        tags=None,
                        cover_image=None,
                        author_slug="xiaohei",
                        status="published"):
    """Publish a Markdown file to a Ghost blog.

    Args:
        md_path: Path to the Markdown file.
        config: Config dict from load_config().
        title: Override title (default: first h1 in the file).
        slug: Custom post slug.
        tags: List of tag name strings.
        cover_image: Local path to cover image (uploaded to Ghost).
        author_slug: Ghost author slug (default "xiaohei").
        status: "published" or "draft".

    Returns:
        (success: bool, result: str) — URL of the published post on
        success, or an error message on failure.
    """
    if not os.path.exists(md_path):
        return False, f"文件不存在: {md_path}"

    with open(md_path, "r", encoding="utf-8") as f:
        md_text = f.read()

    extracted_title, lexical_json = md_to_ghost_lexical(md_text)
    if not title:
        title = (
            extracted_title
            or os.path.splitext(os.path.basename(md_path))[0]
        )
    if not title:
        return False, "无法确定标题，请用 --title 指定"

    # Extract first paragraph as excerpt
    excerpt = _derive_excerpt(lexical_json)

    # Look up author (Content API → hardcoded fallback)
    author_id = _resolve_author_id(author_slug, config)
    if not author_id:
        return False, f"无法找到作者: {author_slug}"

    tag_objects = [{"name": t} for t in (tags or [])]

    post = {
        "title": title,
        "lexical": lexical_json,
        "status": status,
        "visibility": "public",
        "authors": [{"id": author_id}],
        "tags": tag_objects,
        "excerpt": excerpt,
    }

    # Upload cover image
    if cover_image:
        try:
            feature_image_url = upload_image_to_ghost(config, cover_image)
            post["feature_image"] = feature_image_url
            print(f"[+] 封面图片已上传: {feature_image_url}")
        except Exception as e:
            print(f"[!] 封面图片上传失败: {e}")

    if slug:
        post["slug"] = slug
    # Ghost API uses custom_excerpt, not excerpt
    if excerpt:
        post["custom_excerpt"] = excerpt
        del post["excerpt"]

    post_data = {"posts": [post]}

    try:
        result = ghost_api_post(
            "/ghost/api/admin/posts/", post_data, config,
        )
        post = result.get("posts", [{}])[0]
        post_url = (
            f"{config['ghost']['api_url']}/{post.get('slug', '')}/"
        )
        return True, post_url
    except requests.HTTPError as e:
        try:
            detail = e.response.json()
        except Exception:
            detail = str(e)
        return False, f"Ghost API 错误: {detail}"


def _cmd_publish(args):
    """Parse `publish` subcommand arguments and execute."""
    # Check for help before loading config
    if args and args[0] in ("--help", "-h", "help"):
        print("""publish 用法:
  ghostwriter publish <file.md> [选项]

  选项:
    --title "标题"       - 指定标题（默认取文件第一个 # 标题）
    --slug "my-slug"     - 指定 slug（默认从标题自动生成）
    --cover "image.jpg"  - 封面图片路径（本地文件，自动上传到 Ghost）
    --tags tag1,tag2     - 逗号分隔的标签
    --author slug        - 作者 slug（默认 xiaohei）
    --draft              - 保存为草稿（默认直接发布）
    --wechat             - 发布后自动同步到微信草稿箱
    --help, -h           - 显示此帮助信息
""")
        return True

    config = load_config()

    md_path = args[0]
    title = None
    tags = []
    author = "xiaohei"
    status = "published"
    do_wechat = False
    slug = None
    cover_image = None

    i = 1
    while i < len(args):
        if args[i] in ("--help", "-h", "help"):
            print("""publish 用法:
  ghostwriter publish <file.md> [选项]

  选项:
    --title "标题"       - 指定标题（默认取文件第一个 # 标题）
    --slug "my-slug"     - 指定 slug（默认从标题自动生成）
    --cover "image.jpg"  - 封面图片路径（本地文件，自动上传到 Ghost）
    --tags tag1,tag2     - 逗号分隔的标签
    --author slug        - 作者 slug（默认 xiaohei）
    --draft              - 保存为草稿（默认直接发布）
    --wechat             - 发布后自动同步到微信草稿箱
    --help, -h           - 显示此帮助信息
""")
            return True
        elif args[i] == "--title" and i + 1 < len(args):
            title = args[i + 1]
            i += 2
        elif args[i] == "--slug" and i + 1 < len(args):
            slug = args[i + 1]
            i += 2
        elif args[i] == "--cover" and i + 1 < len(args):
            cover_image = args[i + 1]
            i += 2
        elif args[i] == "--tags" and i + 1 < len(args):
            tags = [t.strip() for t in args[i + 1].split(",")]
            i += 2
        elif args[i] == "--author" and i + 1 < len(args):
            author = args[i + 1]
            i += 2
        elif args[i] == "--draft":
            status = "draft"
            i += 1
        elif args[i] == "--wechat":
            do_wechat = True
            i += 1
        else:
            print(f"[!] 未知参数: {args[i]}")
            return False

    print(f"[*] 发布 {md_path} → Ghost...")
    success, result = publish_md_to_ghost(
        md_path, config,
        title=title, slug=slug, tags=tags,
        cover_image=cover_image,
        author_slug=author, status=status,
    )

    if success:
        print(f"[+] ✅ 发布成功: {result}")
        if do_wechat:
            print("[*] 开始同步到微信...")
            post_slug = result.rstrip("/").split("/")[-1]
            try:
                posts_data = ghost_api_get(
                    f"/ghost/api/admin/posts/?filter=slug:{post_slug}",
                    config,
                )
                for p in posts_data.get("posts", []):
                    if p.get("slug") == post_slug:
                        return sync_article(p["id"])
            except Exception as e:
                print(f"[!] 微信同步失败: {e}")
                return False
        return True
    else:
        print(f"[!] ❌ 发布失败: {result}")
        return False


# ── Update: change an existing post in place ─────────────────

def _format_ghost_time(value):
    """Render a Ghost ISO timestamp in local time. Tolerates null."""
    if not value:
        return "(空)"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return value


def print_post_summary(post):
    """Print the fields of a Ghost post that matter when auditing state."""
    author = (post.get("primary_author") or {}).get("name", "?")
    tags = ", ".join(t.get("name", "") for t in post.get("tags", [])) or "(无)"
    print(f"    标题   : {post.get('title')}")
    print(f"    slug   : {post.get('slug')}")
    print(f"    状态   : {post.get('status')}")
    print(f"    作者   : {author}")
    print(f"    标签   : {tags}")
    print(f"    封面   : {post.get('feature_image') or '(无)'}")
    print(f"    摘要   : {(post.get('custom_excerpt') or post.get('excerpt') or '(无)')[:80]}")
    print(f"    created: {_format_ghost_time(post.get('created_at'))}")
    print(f"    updated: {_format_ghost_time(post.get('updated_at'))}")


def _fetch_post_by_slug(slug, config):
    """Fetch a single post by slug. Returns the post dict, or None.

    Raises requests.HTTPError (404) when the slug does not exist, which
    callers use to tell "missing" from "found".
    """
    data = ghost_api_get(
        f"/ghost/api/admin/posts/slug/{slug}/?formats=html", config,
    )
    posts = data.get("posts", [])
    return posts[0] if posts else None


def delete_ghost_post(post_id, config, force=False):
    """Delete a Ghost post by id.

    Refuses to touch a published post unless force=True — deleting
    something live is a different decision from cleaning up a draft.

    Returns:
        (success: bool, result: str)
    """
    data = ghost_api_get(f"/ghost/api/admin/posts/{post_id}/", config)
    posts = data.get("posts", [])
    if not posts:
        return False, f"未找到文章: {post_id}"
    post = posts[0]

    print(f"[*] 目标: 《{post.get('title')}》 "
          f"slug={post.get('slug')} status={post.get('status')}")
    if post.get("status") == "published" and not force:
        return False, (
            "这是一篇已发布的文章，拒绝删除。"
            "确认要删请加 --force（删了就没了，Ghost 没有回收站）。"
        )

    try:
        ghost_api_delete(f"/ghost/api/admin/posts/{post_id}/", config)
    except requests.HTTPError as e:
        try:
            detail = e.response.json()
        except Exception:
            detail = str(e)
        return False, f"Ghost API 错误: {detail}"

    return True, f"已删除 {post_id}（{post.get('slug')}）"


def _cmd_delete(args):
    """Parse `delete` subcommand arguments and execute."""
    help_text = """delete 用法:
  ghostwriter delete <post-id> [--force] [--dry-run]

  删除一篇 Ghost 文章（草稿箱清理用）。已发布的文章需要 --force。

  选项:
    --force      - 允许删除已发布的文章
    --dry-run    - 只显示将删除什么，不真删
    --help, -h   - 显示此帮助信息
"""
    if not args or args[0] in ("--help", "-h", "help"):
        print(help_text)
        return True

    post_id = None
    force = False
    dry_run = False
    for a in args:
        if a in ("--help", "-h", "help"):
            print(help_text)
            return True
        elif a == "--force":
            force = True
        elif a == "--dry-run":
            dry_run = True
        elif a.startswith("--"):
            print(f"[!] 未知参数: {a}")
            return False
        elif post_id is None:
            post_id = a
        else:
            print(f"[!] 多余的参数: {a}")
            return False

    if not post_id:
        print("[!] 请指定文章 ID")
        print(help_text)
        return False

    config = load_config()

    if dry_run:
        data = ghost_api_get(f"/ghost/api/admin/posts/{post_id}/", config)
        posts = data.get("posts", [])
        if not posts:
            print(f"[!] 未找到文章: {post_id}")
            return False
        print("[*] --dry-run，将删除:")
        print_post_summary(posts[0])
        return True

    success, result = delete_ghost_post(post_id, config, force=force)
    if success:
        print(f"[+] ✅ {result}")
    else:
        print(f"[!] ❌ 删除失败: {result}")
    return success


def update_ghost_post(post_id, config, md_path=None, title=None,
                      slug=None, tags=None, cover_image=None,
                      author_slug=None, status=None, dry_run=False):
    """Update an existing Ghost post in place.

    Only the fields you pass are changed; everything else is left as is.
    Ghost's Admin API requires the post's current `updated_at` for
    optimistic locking, so it is echoed back from the server — never
    invented, never nulled.

    Args:
        post_id: Ghost post id.
        config: Config dict from load_config().
        md_path: Markdown file whose content replaces the post body.
        title: New title.
        slug: New slug.
        tags: Replaces the tag list entirely (list of names).
        cover_image: Local path to a new cover image (uploaded to Ghost).
        author_slug: Ghost author slug.
        status: "draft" or "published".
        dry_run: Print the payload instead of sending it.

    Returns:
        (success: bool, result: str) — post URL, or an error message.
    """
    if md_path and not os.path.exists(md_path):
        return False, f"文件不存在: {md_path}"

    print(f"[*] 获取 Ghost 文章 {post_id}...")
    data = ghost_api_get(
        f"/ghost/api/admin/posts/{post_id}/?formats=html", config,
    )
    posts = data.get("posts", [])
    if not posts:
        return False, f"未找到文章: {post_id}"
    post = posts[0]

    print(f"[+] 当前: 《{post.get('title')}》 slug={post.get('slug')} "
          f"status={post.get('status')}")

    # `updated_at` is the optimistic lock. Echo it back verbatim.
    #
    # Two behaviours were confirmed against Ghost 6.61.0 on a scratch post,
    # because guessing here is what corrupted a timestamp:
    #   - sending `updated_at: null` → HTTP 200 and the column is WIPED
    #   - omitting `updated_at`      → HTTP 422 (it is required on PUT)
    # So a null on the server is a dead end: this command cannot fix it,
    # and must not make it worse. Repair needs a hand outside the API.
    payload = {"id": post["id"]}
    updated_at = post.get("updated_at")
    if not updated_at:
        return False, (
            "该文章的 updated_at 在服务端为空 —— Ghost 的 PUT 要求这个字段，"
            "而传 null 会把列写空（实测 200 + 静默清空），省略又会被 422 拒绝。\n"
            "    所以 CLI 无法更新它，只能先手工修时间戳：\n"
            "      UPDATE posts SET updated_at = created_at WHERE id = '<文章 id>';\n"
            "    （或先在 Ghost 后台打开该文章保存一次。）修好后本命令即可用。"
        )
    payload["updated_at"] = updated_at

    changes = []

    if md_path:
        with open(md_path, "r", encoding="utf-8") as f:
            md_text = f.read()
        extracted_title, lexical_json = md_to_ghost_lexical(md_text)
        payload["lexical"] = lexical_json
        changes.append("正文")
        if not title and extracted_title:
            title = extracted_title
        # Only derive the excerpt when the post has no excerpt yet —
        # never overwrite one edited by hand in Ghost.
        if not (post.get("custom_excerpt") or post.get("excerpt") or "").strip():
            excerpt = _derive_excerpt(lexical_json)
            if excerpt:
                payload["custom_excerpt"] = excerpt
                changes.append("摘要")

    if title:
        payload["title"] = title
        changes.append("标题")
    if slug:
        payload["slug"] = slug
        changes.append(f"slug→{slug}")
    if tags is not None:
        payload["tags"] = [{"name": t} for t in tags]
        changes.append("标签")
    if status:
        payload["status"] = status
        changes.append(f"状态→{status}")

    if author_slug:
        author_id = _resolve_author_id(author_slug, config)
        if not author_id:
            return False, f"无法找到作者: {author_slug}"
        payload["authors"] = [{"id": author_id}]
        changes.append(f"作者→{author_slug}")

    if cover_image:
        try:
            feature_image_url = upload_image_to_ghost(config, cover_image)
            payload["feature_image"] = feature_image_url
            changes.append("封面")
            print(f"[+] 封面图片已上传: {feature_image_url}")
        except Exception as e:
            return False, f"封面上传失败: {e}"

    # No field specified → read-only inspection, no write.
    if not changes and not dry_run:
        print_post_summary(post)
        return True, "只读查看，未修改"

    if not changes:
        return False, "没有指定任何要修改的字段"

    print(f"[*] 将修改: {', '.join(changes)}")

    if dry_run:
        preview = dict(payload)
        if "lexical" in preview:
            preview["lexical"] = f"<{len(preview['lexical'])} 字符>"
        print(f"[*] --dry-run，未提交。payload:\n"
              f"{json.dumps(preview, ensure_ascii=False, indent=2)}")
        return True, "dry-run，未提交"

    try:
        result = ghost_api_put(
            f"/ghost/api/admin/posts/{post_id}/", {"posts": [payload]}, config,
        )
    except requests.HTTPError as e:
        try:
            detail = e.response.json()
        except Exception:
            detail = str(e)
        return False, f"Ghost API 错误: {detail}"

    updated = result.get("posts", [{}])[0]
    if not updated.get("updated_at"):
        return False, (
            "更新返回但 updated_at 仍为空 —— 已写入但状态可疑，请到 Ghost 后台确认。"
        )

    post_url = f"{config['ghost']['api_url']}/{updated.get('slug', '')}/"
    return True, post_url


def _cmd_update(args):
    """Parse `update` subcommand arguments and execute."""
    help_text = """update 用法:
  ghostwriter update <post-id> [选项]
  ghostwriter update <post-id> <file.md> [选项]

  只改你指定的字段，其余保持原样。与 publish 不同，它不会新建文章。

  选项:
    --slug "my-slug"     - 改 slug
    --title "标题"       - 改标题
    --tags tag1,tag2     - 整体替换标签
    --cover "image.jpg"  - 换封面（本地上传）
    --author slug        - 改作者 slug
    --draft              - 状态改为草稿
    --published          - 状态改为已发布
    --dry-run            - 只打印将要提交的内容，不真的改
    --help, -h           - 显示此帮助信息

  示例:
  ghostwriter update 6ab371d92d04e50001c8df12                       # 查状态
  ghostwriter update 6ab371d92d04e50001c8df12 posts/foo.md          # 换正文
  ghostwriter update 6ab371d92d04e50001c8df12 --cover cover.png     # 补封面
  ghostwriter update 6ab371d92d04e50001c8df12 --tags A,B --draft
"""
    if not args or args[0] in ("--help", "-h", "help"):
        print(help_text)
        return True

    config = load_config()

    post_id = args[0]
    md_path = None
    title = None
    slug = None
    tags = None
    cover_image = None
    author = None
    status = None
    dry_run = False

    i = 1
    while i < len(args):
        a = args[i]
        if a in ("--help", "-h", "help"):
            print(help_text)
            return True
        elif a == "--slug" and i + 1 < len(args):
            slug = args[i + 1]
            i += 2
        elif a == "--title" and i + 1 < len(args):
            title = args[i + 1]
            i += 2
        elif a == "--tags" and i + 1 < len(args):
            tags = [t.strip() for t in args[i + 1].split(",") if t.strip()]
            i += 2
        elif a == "--cover" and i + 1 < len(args):
            cover_image = args[i + 1]
            i += 2
        elif a == "--author" and i + 1 < len(args):
            author = args[i + 1]
            i += 2
        elif a == "--draft":
            status = "draft"
            i += 1
        elif a == "--published":
            status = "published"
            i += 1
        elif a == "--dry-run":
            dry_run = True
            i += 1
        elif a.startswith("--"):
            print(f"[!] 未知参数: {a}")
            return False
        elif md_path is None:
            md_path = a
            i += 1
        else:
            print(f"[!] 多余的参数: {a}")
            return False

    print(f"[*] 更新 Ghost 文章 {post_id}...")
    success, result = update_ghost_post(
        post_id, config,
        md_path=md_path, title=title, slug=slug, tags=tags,
        cover_image=cover_image, author_slug=author, status=status,
        dry_run=dry_run,
    )
    if success:
        print(f"[+] ✅ 更新成功: {result}")
    else:
        print(f"[!] ❌ 更新失败: {result}")
    return success


# ── Config ───────────────────────────────────────────────────

def _cmd_config(args):
    """Handle `ghostwriter config` subcommand."""
    if not args or args[0] in ("show",):
        show_config()
    elif args[0] == "set" and len(args) >= 3:
        set_config_value(args[1], " ".join(args[2:]))
    elif args[0] == "path":
        print(config_path())
    elif args[0] in ("--help", "-h", "help"):
        print("""config 用法:
  ghostwriter config                显示当前配置（密钥已脱敏）
  ghostwriter config set <key> <value>
                                    设置单个配置项
  ghostwriter config path           显示配置文件路径

  有效的 <key>:
    ghost.api_url          Ghost 博客地址
    ghost.admin_key_id     Ghost Admin API Key ID
    ghost.admin_key        Ghost Admin API Key Secret
    wechat.appid           微信公众号 AppID
    wechat.secret          微信公众号 AppSecret
    authors.<slug>         (可选) 作者 slug → Ghost 作者 ID 映射
""")
    else:
        print(f"[!] 未知的 config 子命令: {' '.join(args)}")
        print("[!] 使用 'ghostwriter config --help' 查看用法")


# ── Main ─────────────────────────────────────────────────────

def main(args=None):
    """Main CLI entry point.

    Args:
        args: List of command-line arguments (default: sys.argv[1:]).
    """
    if args is None:
        args = sys.argv[1:]

    if not args or args[0] in ("--help", "-h", "help"):
        print("""用法:
  ghostwriter list [--limit <n>|all]   - 列出 Ghost 文章
  ghostwriter sync <article-id>        - 同步 Ghost 文章到微信草稿
  ghostwriter sync --preview <id>      - 预览微信 HTML（不创建草稿）
  ghostwriter publish <file.md>        - 发布 Markdown 到 Ghost 博客
  ghostwriter update <id> [file.md]    - 改已有文章（不新建）
  ghostwriter delete <id>              - 删除文章（草稿清理）
  ghostwriter config                   - 查看/设置配置

  publish 选项:
    --title "标题"       - 指定标题（默认取文件第一个 # 标题）
    --slug "my-slug"     - 指定 slug（默认从标题自动生成）
    --cover "image.jpg"  - 封面图片路径（本地文件，自动上传）
    --tags tag1,tag2     - 标签
    --author slug        - 作者 slug（默认 xiaohei）
    --draft              - 保存为草稿（默认直接发布）
    --wechat             - 发布后同步到微信

  update 选项:
    --slug my-slug       - 改 slug
    --title "标题"       - 改标题
    --tags tag1,tag2     - 整体替换标签
    --cover "image.jpg"  - 换封面
    --author slug        - 改作者
    --draft/--published   - 改状态
    --dry-run            - 只打印将提交的内容

  示例:
  ghostwriter publish article.md
  ghostwriter publish article.md --title "我的文章" --slug my-article --cover cover.png --tags Ghost,开源 --draft
  ghostwriter publish article.md --wechat
  ghostwriter update 6ab371d9... --cover cover.png
  ghostwriter update 6ab371d9... posts/foo.md --slug new-slug
  ghostwriter update 6ab371d9...                    # 只看当前状态
  ghostwriter delete 6ab371d9... --dry-run
  ghostwriter sync 123abc
  ghostwriter sync --preview 123abc
""")
        sys.exit(1)

    if args[0] == "list":
        limit = 20
        if len(args) > 1 and args[1] == "--limit" and len(args) > 2:
            limit = args[2]
        list_posts(limit=limit)
    elif args[0] == "config":
        _cmd_config(args[1:])
    elif args[0] == "publish":
        if len(args) < 2:
            print("[!] 请指定 Markdown 文件路径")
            sys.exit(1)
        try:
            _cmd_publish(args[1:])
        except Exception as e:
            print(f"[!] 错误: {e}")
            import traceback
            traceback.print_exc()
            sys.exit(1)
    elif args[0] == "update":
        if len(args) < 2:
            print("[!] 请指定文章 ID")
            print("[!] 用法: ghostwriter update <post-id> [file.md] [选项]")
            sys.exit(1)
        try:
            _cmd_update(args[1:])
        except Exception as e:
            print(f"[!] 错误: {e}")
            import traceback
            traceback.print_exc()
            sys.exit(1)
    elif args[0] == "delete":
        _cmd_delete(args[1:])
    elif args[0] == "sync":
        preview_only = False
        article_id = None
        i = 1
        while i < len(args):
            if args[i] == "--preview" and i + 1 < len(args):
                preview_only = True
                article_id = args[i + 1]
                i += 2
            elif not args[i].startswith("--"):
                article_id = args[i]
                i += 1
            else:
                print(f"[!] 未知参数: {args[i]}")
                sys.exit(1)
        if not article_id:
            print("[!] 请指定文章 ID")
            print("[!] 用法: ghostwriter sync [--preview] <article-id>")
            sys.exit(1)
        try:
            sync_article(article_id, preview_only=preview_only)
        except Exception as e:
            print(f"[!] 错误: {e}")
            import traceback
            traceback.print_exc()
            sys.exit(1)
    else:
        print(f"[!] 未知命令: {args[0]}")
        print("[!] 使用 --help 查看可用命令")
        sys.exit(1)


if __name__ == "__main__":
    main()
