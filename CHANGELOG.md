# Changelog

## 0.2.1 (2026-12-06)

- **Fixed: inline code rendered as underline.** The converter emitted Lexical
  format `8` for `` `code` `` spans, which is `IS_UNDERLINE`, not `IS_CODE`
  (`16`). Every code span in a published post showed up as underlined text —
  103 of them in one technical article. Format bits are now named constants and
  combined with OR, so bold+code (`17`) works.
- **Fixed: blockquotes were not parsed.** `> ...` lines came out as paragraphs
  starting with a literal `&gt;`. They now become proper `quote` nodes.
- **Fixed: emphasis ate code spans.** `` **see `x`** `` kept its backticks and
  `no_std` inside backticks lost its inline-code formatting when placed inside
  bold text — bold/italic bodies were not parsed recursively. Code spans are
  now matched before emphasis and bodies are re-parsed.

## 0.2.0 (2026-09-23)

- **New `update` command** — modify an existing post in place without creating
  a duplicate. Only the fields you name are changed. Accepts a Markdown file to
  replace the body, plus `--title`, `--slug`, `--tags`, `--cover`, `--author`,
  `--draft`/`--published`, and `--dry-run`. With no field flags it prints the
  post's current state and writes nothing.
- **New `delete` command** — delete a post by id. Refuses published posts
  unless `--force`; `--dry-run` shows what would go.
- `updated_at` handling: the Admin API requires the post's current value on
  PUT. Sending `null` returns 200 but **silently wipes the column**; omitting
  it returns 422. `update` echoes the server's value, and refuses to write when
  the server's value is already null (verified against Ghost 6.61.0).
- `--dry-run` on updates: prints the exact payload, sends nothing.
- Shared helpers `_derive_excerpt()` and `_resolve_author_id()`, extracted from
  `publish_md_to_ghost()` so `update` behaves identically on excerpt and author
  resolution.

## 0.1.0 (2025-06-17)

- Initial PyPI release.
- Markdown → Ghost Lexical publishing.
- Ghost → WeChat draft sync with HTML processing pipeline.
- CLI: `list`, `publish`, sync, and `--preview` commands.
