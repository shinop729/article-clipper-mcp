"""POST /api/clip の opt-in 非同期パス（Prefer: respond-async）の統合テスト。

対象: AC1〜AC10（計画 lazy-wishing-sun.md の Acceptance Criteria）
- 新規URL + Prefer → 202 accepted
- 既存URL → already_exists（新規ジョブを起動しない）
- URL競合での id 不変性
- 同期パス（Preferなし）が従来通り動くこと
- GET /api/clips/{id} で processing_error が公開されないこと
"""

import asyncio
import os
import tempfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient


@pytest.fixture
def client(monkeypatch, tmp_path):
    # 認証無効化 + 専用DBディレクトリを用意してサーバーをロード
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MCP_API_KEY", raising=False)

    import importlib
    import src.server
    importlib.reload(src.server)

    return TestClient(src.server.inner_app)


def test_async_new_url_returns_202_accepted(client, monkeypatch):
    """AC1: Prefer: respond-async で新規URLは202 accepted を即座に返す"""
    import src.server as srv

    # fetch/summary をモックして即完了にする（非同期処理の実行を許可）
    async def fake_fetch(url, content=None, title=None, source_url=None):
        return {
            "title": "mocked title",
            "author": None, "date": None, "site_name": None,
            "content_md": "mocked body", "language": "en",
        }

    async def fake_summary(article, client_summary):
        return "mocked summary"

    monkeypatch.setattr(srv, "_fetch_article", fake_fetch)
    monkeypatch.setattr(srv, "_generate_summary", fake_summary)

    resp = client.post(
        "/api/clip",
        json={"url": "https://example.com/new-article"},
        headers={"Prefer": "respond-async"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "accepted"
    assert body["clip"]["url"] == "https://example.com/new-article"
    assert body["clip"]["processing_status"] == "pending"
    assert "id" in body["clip"] and body["clip"]["id"]


def test_async_duplicate_returns_already_exists(client):
    """AC3: 同一URLの再投稿は新規ジョブを起動せず already_exists を返す"""
    # まず1回目
    resp1 = client.post(
        "/api/clip",
        json={"url": "https://example.com/dup"},
        headers={"Prefer": "respond-async"},
    )
    assert resp1.status_code == 202
    first_id = resp1.json()["clip"]["id"]

    # 2回目（同URL）
    resp2 = client.post(
        "/api/clip",
        json={"url": "https://example.com/dup"},
        headers={"Prefer": "respond-async"},
    )
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["status"] == "already_exists"
    # id は初回のものと一致（id破壊されていない）
    assert body2["clip"]["id"] == first_id


def test_sync_path_unchanged_without_prefer(client, monkeypatch):
    """AC7: Prefer ヘッダなしは従来通り同期で clipped を返す"""
    import src.server as srv

    async def fake_fetch(url, content=None, title=None, source_url=None):
        return {
            "title": "sync title",
            "author": None, "date": None, "site_name": None,
            "content_md": "sync body", "language": "en",
        }

    async def fake_summary(article, client_summary):
        return "sync summary"

    monkeypatch.setattr(srv, "_fetch_article", fake_fetch)
    monkeypatch.setattr(srv, "_generate_summary", fake_summary)

    resp = client.post(
        "/api/clip",
        json={"url": "https://example.com/sync-article"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "clipped"
    assert body["clip"]["summary"] == "sync summary"


def test_missing_url_returns_400(client):
    """AC9: url 欠落は 4xx を返し、pending レコードを作らない"""
    resp = client.post(
        "/api/clip",
        json={},
        headers={"Prefer": "respond-async"},
    )
    assert resp.status_code == 400


def test_get_clip_does_not_expose_processing_error(client, monkeypatch):
    """AC5: processing_error は内部ログ専用で、APIレスポンスに露出しない"""
    import src.server as srv

    # このテストでは fetch を失敗させて failed に遷移させる
    async def fake_fetch(url, content=None, title=None, source_url=None):
        return None  # 取得失敗

    monkeypatch.setattr(srv, "_fetch_article", fake_fetch)

    # 非同期投稿
    resp = client.post(
        "/api/clip",
        json={"url": "https://example.com/fail"},
        headers={"Prefer": "respond-async"},
    )
    clip_id = resp.json()["clip"]["id"]

    # 背景ジョブが failed に落ちるまで少し待つ（最大3秒ポーリング）
    import time
    for _ in range(30):
        time.sleep(0.1)
        detail = client.get(f"/api/clips/{clip_id}").json()
        if detail.get("clip", {}).get("processing_status") == "failed":
            break

    detail = client.get(f"/api/clips/{clip_id}").json()
    clip = detail["clip"]
    # processing_status は公開される
    assert clip["processing_status"] == "failed"
    # processing_error は公開されない
    assert "processing_error" not in clip
    assert "pending_since" not in clip


def test_save_clip_does_not_overwrite_id(tmp_path):
    """P1 R3: save_clip の URL競合時に既存id を書き換えない"""
    from src.db import ClipDB
    db = ClipDB(tmp_path / "test.db")

    db.save_clip(clip_id="first-id", url="https://example.com/x", title="v1")
    db.save_clip(clip_id="second-id", url="https://example.com/x", title="v2")

    row = db.get_clip_by_url("https://example.com/x")
    assert row["id"] == "first-id", "URL競合時に既存idが破壊されている"
    assert row["title"] == "v2", "UPDATE は発生している（タイトル更新）"


def test_expire_stale_pending(tmp_path):
    """P0 R1: 起動時の stuck pending リカバリ"""
    from src.db import ClipDB
    db = ClipDB(tmp_path / "test.db")

    db.save_clip_pending(clip_id="stale", url="https://example.com/stale")
    pending = db.get_clip("stale")
    assert pending["processing_status"] == "pending"

    count = db.expire_stale_pending(timeout_minutes=0)
    assert count == 1

    after = db.get_clip("stale")
    assert after["processing_status"] == "failed"
    assert "stale pending" in (after["processing_error"] or "")
