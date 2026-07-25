"""POST /api/clips/{id}/x-request のテスト

iOSアプリの「X投稿を作る」ボタンから、クリップをknowledge-hubのX投稿パイプラインへ
渡す経路。Discord Webhookは常にモックする（実際に投稿されると承認フローが動き出す）。

検証:
- 正常系: Discordへ `clip:<id> <url>` を送り、x_requested_at を記録する
- 本文が薄い / 取得中 / 存在しない → 送らずに理由を返す
- Webhook未設定 → 500
- 連打はクールダウン内なら送らない（already_requested）
"""

import pytest
from starlette.testclient import TestClient


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    monkeypatch.setenv("DISCORD_ARTICLE_SOURCE_WEBHOOK_URL", "https://discord.test/webhook")

    import importlib
    import src.server
    importlib.reload(src.server)

    return TestClient(src.server.inner_app)


def _save_clip(srv, clip_id="clipabc12345", content="本文。" * 200, status="ready"):
    srv.db.save_clip(
        clip_id=clip_id,
        url=f"https://x.com/i/article/{clip_id}",
        title="テスト記事",
        content_md=content,
        summary="要約",
    )
    if status != "ready":
        conn = srv.db._connect()
        conn.execute("UPDATE clips SET processing_status = ? WHERE id = ?", (status, clip_id))
        conn.commit()
        conn.close()
    return clip_id


def _capture_webhook(monkeypatch, srv, result=True):
    """Discordへの送信を捕まえる（実投稿しない）"""
    sent = {}

    async def fake_request_x_post(webhook_url, clip_id, url, title):
        sent.update(webhook_url=webhook_url, clip_id=clip_id, url=url, title=title)
        return result

    monkeypatch.setattr(srv, "request_x_post", fake_request_x_post)
    return sent


def test_queues_request_and_records_timestamp(client, monkeypatch):
    """正常系: Discordへ依頼を送り、依頼時刻を記録する"""
    import src.server as srv

    clip_id = _save_clip(srv)
    sent = _capture_webhook(monkeypatch, srv)

    resp = client.post(f"/api/clips/{clip_id}/x-request")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "queued"

    assert sent["clip_id"] == clip_id
    assert sent["url"].endswith(clip_id)
    assert sent["title"] == "テスト記事"
    assert srv.db.get_clip(clip_id)["x_requested_at"]


def test_message_carries_clip_id_and_url(monkeypatch):
    """Discordへ送る本文は `clip:<id> <url>` を含む（knowledge-hub側の解釈対象）"""
    import asyncio

    import httpx

    from src.discord_notify import request_x_post

    captured = {}

    class _FakeResponse:
        status_code = 204
        text = ""

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, timeout=None):
            captured.update(url=url, json=json)
            return _FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: _FakeClient())

    ok = asyncio.run(request_x_post(
        webhook_url="https://discord.test/webhook",
        clip_id="clipabc12345",
        url="https://x.com/i/article/999",
        title="長い" * 300,   # 切り詰められること
    ))
    assert ok
    content = captured["json"]["content"]
    assert "clip:clipabc12345 https://x.com/i/article/999" in content
    assert len(content.splitlines()) == 2
    # メモ行が長すぎると向こうで貼付本文（400字以上）と誤認されうるので切り詰める
    assert len(content.splitlines()[0]) < 400


def test_thin_content_is_rejected_before_sending(client, monkeypatch):
    """本文が薄いクリップは送らない（向こうで材料不足として却下されるため）"""
    import src.server as srv

    clip_id = _save_clip(srv, clip_id="thinclip1234", content="短い")
    sent = _capture_webhook(monkeypatch, srv)

    resp = client.post(f"/api/clips/{clip_id}/x-request")
    assert resp.status_code == 400
    assert resp.json()["status"] == "no_content"
    assert sent == {}


def test_pending_clip_is_rejected(client, monkeypatch):
    """本文の取得中は送らない（待てば本文が入る）"""
    import src.server as srv

    clip_id = _save_clip(srv, clip_id="pendclip1234", content="", status="pending")
    sent = _capture_webhook(monkeypatch, srv)

    resp = client.post(f"/api/clips/{clip_id}/x-request")
    assert resp.status_code == 409
    assert resp.json()["status"] == "processing"
    assert sent == {}


def test_unknown_clip_returns_404(client):
    resp = client.post("/api/clips/doesnotexist/x-request")
    assert resp.status_code == 404


def test_missing_webhook_returns_500(client, monkeypatch):
    import src.server as srv

    clip_id = _save_clip(srv, clip_id="nowebhook123")
    monkeypatch.setattr(srv, "x_request_webhook", None)

    resp = client.post(f"/api/clips/{clip_id}/x-request")
    assert resp.status_code == 500


def test_repeated_tap_is_absorbed(client, monkeypatch):
    """連打はクールダウン内なら送らない（押しても何も起きないように見えるため連打される）"""
    import src.server as srv

    clip_id = _save_clip(srv, clip_id="dblclip12345")
    sent = _capture_webhook(monkeypatch, srv)

    assert client.post(f"/api/clips/{clip_id}/x-request").json()["status"] == "queued"
    sent.clear()

    resp = client.post(f"/api/clips/{clip_id}/x-request")
    assert resp.status_code == 200
    assert resp.json()["status"] == "already_requested"
    assert sent == {}


def test_send_failure_does_not_record_timestamp(client, monkeypatch):
    """送信に失敗したら依頼済みにしない（再試行できるようにする）"""
    import src.server as srv

    clip_id = _save_clip(srv, clip_id="failclip1234")
    _capture_webhook(monkeypatch, srv, result=False)

    resp = client.post(f"/api/clips/{clip_id}/x-request")
    assert resp.status_code == 500
    assert not srv.db.get_clip(clip_id)["x_requested_at"]
