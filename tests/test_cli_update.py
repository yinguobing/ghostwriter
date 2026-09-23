"""Tests for the `update` and `delete` CLI commands.

The contract these guard is narrow but load-bearing: a PUT must echo the
server's `updated_at` back verbatim. Sending null there wipes the column
(it happened; see memory/2026-09-23.md), so it gets a test.
"""

import json

import pytest
import requests

from ghostwriter import cli


GOLDEN_UPDATED_AT = "2026-09-23T06:29:45.000Z"


@pytest.fixture
def config():
    return {
        "ghost": {
            "api_url": "https://example.com/blog",
            "admin_key_id": "kid",
            "admin_key": "aa" * 32,
        },
        "authors": {"xiaohei": "author-id-xiaohei"},
    }


@pytest.fixture
def server(monkeypatch):
    """A fake Ghost that records requests and serves one post."""
    state = {
        "calls": [],
        "post": {
            "id": "post-1",
            "title": "原标题",
            "slug": "old-slug",
            "status": "draft",
            "updated_at": GOLDEN_UPDATED_AT,
            "created_at": "2026-09-23T06:00:00.000Z",
            "custom_excerpt": "",
            "primary_author": {"name": "小黑"},
            "tags": [{"name": "旧标签"}],
        },
    }

    def fake_get(path, cfg, **kwargs):
        state["calls"].append(("GET", path, None))
        return {"posts": [dict(state["post"])]}

    def fake_put(path, data, cfg, **kwargs):
        state["calls"].append(("PUT", path, data))
        sent = data["posts"][0]
        merged = dict(state["post"])
        merged.update({k: v for k, v in sent.items() if v is not None})
        merged["updated_at"] = GOLDEN_UPDATED_AT
        state["post"] = merged
        return {"posts": [dict(merged)]}

    def fake_delete(path, cfg, **kwargs):
        state["calls"].append(("DELETE", path, None))
        return {}

    monkeypatch.setattr(cli, "ghost_api_get", fake_get)
    monkeypatch.setattr(cli, "ghost_api_put", fake_put)
    monkeypatch.setattr(cli, "ghost_api_delete", fake_delete)
    return state


def _payload(server):
    puts = [c for c in server["calls"] if c[0] == "PUT"]
    assert len(puts) == 1, f"expected exactly one PUT, got {server['calls']}"
    return puts[0][2]["posts"][0]


# ── updated_at: the optimistic lock ──────────────────────────

class TestUpdatedAtIsPreserved:
    def test_put_echoes_server_updated_at(self, config, server):
        ok, _ = cli.update_ghost_post("post-1", config, slug="new-slug")
        assert ok
        assert _payload(server)["updated_at"] == GOLDEN_UPDATED_AT

    def test_refuses_when_updated_at_is_null(self, config, server):
        """A null lock would silently write null back. Refuse instead.

        Verified against Ghost 6.61.0: PUT with `updated_at: null` returns
        200 and wipes the column; omitting it returns 422. So there is no
        safe write here at all.
        """
        server["post"]["updated_at"] = None
        ok, msg = cli.update_ghost_post("post-1", config, slug="new-slug")
        assert not ok
        assert "updated_at" in msg
        assert "UPDATE posts" in msg          # tells you how to repair it
        assert not [c for c in server["calls"] if c[0] == "PUT"]

    def test_reports_failure_if_update_returns_null_timestamp(
        self, config, server, monkeypatch,
    ):
        monkeypatch.setattr(
            cli, "ghost_api_put",
            lambda path, data, cfg, **kw: {"posts": [{"slug": "x", "updated_at": None}]},
        )
        ok, msg = cli.update_ghost_post("post-1", config, slug="new-slug")
        assert not ok
        assert "updated_at" in msg


# ── Only the fields you asked for ────────────────────────────

class TestPartialUpdates:
    def test_slug_only(self, config, server):
        cli.update_ghost_post("post-1", config, slug="new-slug")
        payload = _payload(server)
        assert payload["slug"] == "new-slug"
        assert "title" not in payload
        assert "lexical" not in payload
        assert "tags" not in payload

    def test_no_changes_does_not_write(self, config, server):
        ok, msg = cli.update_ghost_post("post-1", config)
        assert ok
        assert "只读查看" in msg
        assert not [c for c in server["calls"] if c[0] in ("PUT", "DELETE")]

    def test_tag_list_replaces_wholesale(self, config, server):
        cli.update_ghost_post("post-1", config, tags=["A", "B"])
        assert _payload(server)["tags"] == [{"name": "A"}, {"name": "B"}]

    def test_status_change(self, config, server):
        cli.update_ghost_post("post-1", config, status="draft")
        assert _payload(server)["status"] == "draft"

    def test_author_resolved_from_config_map(self, config, server, monkeypatch):
        monkeypatch.setattr(cli, "get_ghost_authors", lambda cfg: {"authors": []})
        cli.update_ghost_post("post-1", config, author_slug="xiaohei")
        assert _payload(server)["authors"] == [{"id": "author-id-xiaohei"}]

    def test_unknown_author_fails_before_writing(self, config, server, monkeypatch):
        monkeypatch.setattr(cli, "get_ghost_authors", lambda cfg: {"authors": []})
        ok, msg = cli.update_ghost_post("post-1", config, author_slug="nobody")
        assert not ok
        assert "nobody" in msg
        assert not [c for c in server["calls"] if c[0] == "PUT"]


# ── Body replacement from Markdown ───────────────────────────

class TestMarkdownUpdate:
    def test_body_replaced_and_excerpt_derived(
        self, config, server, tmp_path,
    ):
        md = tmp_path / "a.md"
        md.write_text("# 新标题\n\n这是新的第一段。\n\n第二段。\n", encoding="utf-8")
        ok, _ = cli.update_ghost_post("post-1", config, md_path=str(md))
        assert ok
        payload = _payload(server)
        assert "lexical" in payload
        assert payload["title"] == "新标题"       # pulled from the h1
        assert payload["custom_excerpt"] == "这是新的第一段。"

    def test_existing_excerpt_is_not_clobbered(
        self, config, server, tmp_path,
    ):
        server["post"]["custom_excerpt"] = "手工写好的摘要"
        md = tmp_path / "a.md"
        md.write_text("# 新标题\n\n正文第一段。\n", encoding="utf-8")
        cli.update_ghost_post("post-1", config, md_path=str(md))
        assert "custom_excerpt" not in _payload(server)

    def test_missing_file_fails_before_any_request(self, config, server):
        ok, msg = cli.update_ghost_post("post-1", config, md_path="/nope/x.md")
        assert not ok
        assert "不存在" in msg
        assert server["calls"] == []


# ── dry-run must not write ───────────────────────────────────

class TestDryRun:
    def test_dry_run_sends_nothing(self, config, server, capsys):
        ok, msg = cli.update_ghost_post("post-1", config, slug="s", dry_run=True)
        assert ok
        assert "dry-run" in msg
        assert not [c for c in server["calls"] if c[0] in ("PUT", "DELETE")]
        assert "s" in capsys.readouterr().out


# ── delete ───────────────────────────────────────────────────

class TestDelete:
    def test_refuses_published_without_force(self, config, server):
        server["post"]["status"] = "published"
        ok, msg = cli.delete_ghost_post("post-1", config)
        assert not ok
        assert "--force" in msg
        assert not [c for c in server["calls"] if c[0] == "DELETE"]

    def test_force_deletes_published(self, config, server):
        server["post"]["status"] = "published"
        ok, _ = cli.delete_ghost_post("post-1", config, force=True)
        assert ok
        assert [c for c in server["calls"] if c[0] == "DELETE"]

    def test_deletes_draft(self, config, server):
        ok, msg = cli.delete_ghost_post("post-1", config)
        assert ok
        assert "old-slug" in msg


# ── argument parsing ─────────────────────────────────────────

class TestCmdUpdateParsing:
    def test_second_positional_is_the_markdown_file(self, config, server, tmp_path, monkeypatch):
        monkeypatch.setattr(cli, "load_config", lambda: config)
        md = tmp_path / "a.md"
        md.write_text("# T\n\nP。\n", encoding="utf-8")
        assert cli._cmd_update(["post-1", str(md), "--slug", "s"]) is True
        assert _payload(server)["slug"] == "s"

    def test_rejects_unknown_flag(self, config, monkeypatch, capsys):
        monkeypatch.setattr(cli, "load_config", lambda: config)
        assert cli._cmd_update(["post-1", "--nope"]) is False

    def test_rejects_extra_positional(self, config, monkeypatch):
        monkeypatch.setattr(cli, "load_config", lambda: config)
        assert cli._cmd_update(["post-1", "a.md", "b.md"]) is False

    def test_help_needs_no_config(self, capsys, monkeypatch):
        def boom():
            raise AssertionError("--help must not load config")
        monkeypatch.setattr(cli, "load_config", boom)
        assert cli._cmd_update(["--help"]) is True


@pytest.mark.parametrize("value,expected", [
    (None, "(空)"),
    ("", "(空)"),
    ("2026-09-23T06:29:45.000Z", "2026-09-23"),
])
def test_format_ghost_time(value, expected):
    assert cli._format_ghost_time(value).startswith(expected)
