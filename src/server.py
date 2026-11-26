"""
Article Clipper MCP Server

どのデバイスからでもURLを渡して記事・X投稿を保存・要約・検索するMCPサーバー。

エンドポイント:
    /sse         MCP SSE（Claude Code用）
    /api/clip    POST: 記事クリップ
    /api/clips   GET: クリップ一覧
    /api/clips/{id}  GET: クリップ詳細
    /api/clips/{id}/x-request POST: X投稿の生成をknowledge-hubへ依頼（Discord経由）
    /api/search  GET: FTS5全文検索
    /health      GET: ヘルスチェック

MCP Tools:
    clip_url      URL→本文抽出→要約→保存
    search_clips  FTS5全文検索
    get_clip      クリップ詳細取得
    list_clips    新着順一覧
    delete_clip   論理削除

コンテンツ取得:
    X投稿:   Grok x_search (primary) → oEmbed (fallback)
    記事:    trafilatura (primary) → Grok web_search (fallback)
    要約:    Gemini API

環境変数:
    MCP_API_KEY       Bearer Token認証キー
    GEMINI_API_KEY    Gemini API キー（要約生成用）
    GROK_API_KEY      Grok (xAI) APIキー（X投稿取得・記事フォールバック）
    GROK_MODEL        Grokモデル（デフォルト: grok-4-fast）
    SLACK_WEBHOOK_URL Slack通知用Webhook URL
    DISCORD_ARTICLE_SOURCE_WEBHOOK_URL  X投稿の生成依頼を投げるDiscord Webhook
    DATA_DIR          SQLiteデータディレクトリ
"""

import asyncio
import contextlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from google import genai
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import Mount, Route
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.staticfiles import StaticFiles

from .auth import BearerAuthMiddleware, HostHeaderMiddleware, get_api_key_from_env
from .clipper import (
    extract_article,
    extract_tweet,
    is_x_url,
    normalize_x_url,
    summarize_article,
    generate_clip_id,
)
from .slack_notify import send_to_slack
from .discord_notify import request_x_post
from .config import (
    get_data_dir, get_api_key, get_gemini_key,
    get_slack_webhook, get_summary_model, get_grok_api_key, get_grok_model,
    get_x_request_webhook, CATEGORIES,
)
from .grok_client import extract_x_post as grok_extract_x_post
from .grok_client import extract_article_fallback as grok_extract_article
from .db import ClipDB

# ロガー設定
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# === 初期化 ===

data_dir = get_data_dir()
db = ClipDB(data_dir / "clips.db")

gemini_key = get_gemini_key()
gemini_client = genai.Client(api_key=gemini_key) if gemini_key else None

slack_webhook = get_slack_webhook()
x_request_webhook = get_x_request_webhook()
summary_model = get_summary_model()

grok_api_key = get_grok_api_key()
grok_model = get_grok_model()

# MCP 設定
transport_security = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[
        "localhost", "127.0.0.1", "127.0.0.1:*",
        "article-clipper-mcp.fly.dev", "article-clipper-mcp.fly.dev:443",
        "article-clipper-mcp.fly.dev:*",
    ],
)

mcp = FastMCP(
    name="article-clipper",
    transport_security=transport_security,
)


# ========================================
# MCP Tools
# ========================================

async def _fetch_article(
    url: str,
    content: str | None = None,
    title: str | None = None,
    source_url: str | None = None,
) -> dict | None:
    """URLから記事本文を取得する（content指定時はそれを採用）。

    同期・非同期両パスで共有するため、clip_url 本体から分離した。

    source_url は正規化前の元URL。X投稿の oEmbed フォールバックは
    正規化後の /i/web/status/<id> を解決できないため、ハンドル入りの元URLを使う。
    """
    if content:
        return {
            "title": title,
            "author": None,
            "date": None,
            "site_name": None,
            "content_md": content,
            "language": None,
        }

    article = None
    if is_x_url(url):
        if grok_api_key:
            article = await grok_extract_x_post(url, grok_api_key, grok_model)
        if not article:
            # extract_tweet は oEmbed への同期 HTTP 呼び出しを含むため、
            # イベントループを塞がないようスレッドへ逃がす。
            article = await asyncio.to_thread(extract_tweet, source_url or url)
    else:
        # trafilatura/urllib3 は同期ブロッキング。async create_task で背景実行しても
        # そのままではイベントループを占有して他リクエスト（202応答含む）を詰まらせる。
        article = await asyncio.to_thread(extract_article, url)
        if not article and grok_api_key:
            logger.info(f"trafilatura failed, trying Grok fallback: {url}")
            article = await grok_extract_article(url, grok_api_key, grok_model)

    if article and title and not article.get("title"):
        article["title"] = title
    return article


async def _generate_summary(
    article: dict,
    client_summary: str | None,
) -> str | None:
    """要約を生成する（client指定優先、短文はそのまま、長文はGemini、失敗時は冒頭フォールバック）。"""
    content_md = article.get("content_md", "") or ""
    if client_summary:
        return client_summary
    if content_md and len(content_md) < 500:
        return content_md
    if gemini_client and content_md:
        try:
            return await summarize_article(
                content=content_md,
                title=article.get("title"),
                language=article.get("language"),
                gemini_client=gemini_client,
                model=summary_model,
            )
        except Exception as e:
            logger.exception(f"summarize_article failed, using fallback: {e}")
    if content_md:
        return content_md[:300] + "..."
    return None


async def _process_clip_in_background(
    clip_id: str,
    url: str,
    memo: str | None,
    tags: list[str] | None,
    category: str | None,
    content: str | None,
    title: str | None,
    summary: str | None,
    source_url: str | None = None,
) -> None:
    """非同期ジョブ: fetch → summary → pending行を ready に更新。

    例外は ready に遷移させず failed に倒す。ここで未捕捉の例外を外へ漏らさないこと
    （create_task の戻り値は誰も await しない）。
    """
    try:
        article = await _fetch_article(url, content, title, source_url=source_url)
        if not article:
            db.mark_clip_failed(clip_id, f"記事の取得に失敗しました: {url}")
            return

        final_summary = await _generate_summary(article, summary)

        ok = db.update_clip_content(
            clip_id=clip_id,
            title=article.get("title"),
            author=article.get("author"),
            published_date=article.get("date"),
            site_name=article.get("site_name"),
            content_md=article.get("content_md"),
            summary=final_summary,
            language=article.get("language"),
            category=category,
        )
        if not ok:
            db.mark_clip_failed(clip_id, "update_clip_content affected 0 rows (clip missing?)")
    except Exception as e:
        logger.exception(f"background clip job failed for {clip_id}")
        db.mark_clip_failed(clip_id, f"{type(e).__name__}: {e}")


@mcp.tool()
async def clip_url(
    url: str,
    memo: str | None = None,
    tags: list[str] | None = None,
    category: str | None = None,
    content: str | None = None,
    title: str | None = None,
    summary: str | None = None,
) -> dict:
    """
    URLから記事を取得・要約・保存する。

    Args:
        url: 記事のURL
        memo: ユーザーメモ（なぜ保存したか等）
        tags: タグリスト（例: ["ai", "agent"]）
        category: カテゴリ（technology, management, ai_ml 等）
        content: 本文テキスト（直接渡す場合。X Article等URL取得不可時に使用）
        title: クライアント指定のタイトル（抽出側が取得できない場合のフォールバック）
        summary: クライアント指定の要約（指定時はGemini要約をスキップして保存）

    Returns:
        保存されたクリップの情報（id, title, summary, url, clipped_at）
    """
    # X投稿URLを正規化（x.com/twitter.com/mobile.* の表記揺れと
    # クエリパラメータを吸収してstatus IDで重複判定できるようにする）
    source_url = url
    url = normalize_x_url(url)

    # URL重複チェック
    existing = db.get_clip_by_url(url)
    if existing:
        return {
            "status": "already_exists",
            "clip": {
                "id": existing["id"],
                "title": existing["title"],
                "summary": existing["summary"],
                "url": existing["url"],
                "clipped_at": existing["clipped_at"],
            },
            "message": "この記事は既にクリップ済みです",
        }

    article = await _fetch_article(url, content, title, source_url=source_url)
    if not article:
        return {"status": "error", "message": f"記事の取得に失敗しました: {url}"}

    final_summary = await _generate_summary(article, summary)

    # DB保存
    clip_id = generate_clip_id()
    clip = db.save_clip(
        clip_id=clip_id,
        url=url,
        title=article["title"],
        author=article["author"],
        published_date=article["date"],
        site_name=article["site_name"],
        content_md=article["content_md"],
        summary=final_summary,
        memo=memo,
        category=category or "other",
        tags=tags,
        language=article["language"],
    )

    # save_clip は URL競合時に既存idを返すため、それを使う
    effective_id = clip.get("id", clip_id)
    return {
        "status": "clipped",
        "clip": {
            "id": effective_id,
            "title": article["title"],
            "summary": final_summary,
            "url": url,
            "category": category or "other",
            "clipped_at": clip.get("clipped_at"),
        },
    }


@mcp.tool()
def search_clips(
    query: str,
    limit: int = 10,
) -> dict:
    """
    保存した記事を全文検索する。タイトル・要約・本文・タグが検索対象。

    Args:
        query: 検索クエリ（例: "AI agent", "マーケティング"）
        limit: 最大件数（デフォルト: 10）

    Returns:
        マッチしたクリップのリスト
    """
    results = db.search_clips(query, limit=limit)
    return {
        "total": len(results),
        "clips": [
            {
                "id": r["id"],
                "title": r["title"],
                "summary": r["summary"],
                "url": r["url"],
                "category": r["category"],
                "tags": r["tags"],
                "clipped_at": r["clipped_at"],
            }
            for r in results
        ],
    }


@mcp.tool()
def get_clip(clip_id: str) -> dict:
    """
    クリップの詳細（本文含む）を取得する。

    Args:
        clip_id: クリップID

    Returns:
        クリップの全フィールド（content_md含む）
    """
    clip = db.get_clip(clip_id)
    if not clip:
        return {"status": "not_found", "message": f"クリップが見つかりません: {clip_id}"}
    return {"status": "ok", "clip": clip}


@mcp.tool()
def list_clips(
    limit: int = 20,
    category: str | None = None,
    since: str | None = None,
) -> dict:
    """
    保存した記事の一覧を新着順で取得する。

    Args:
        limit: 最大件数（デフォルト: 20）
        category: カテゴリでフィルタ（例: "technology", "management"）
        since: この日時以降のクリップ（ISO 8601形式）

    Returns:
        クリップのリスト
    """
    clips = db.list_clips(limit=limit, category=category, since=since)
    stats = db.get_stats()
    return {
        "total_in_db": stats["total_clips"],
        "returned": len(clips),
        "clips": clips,
        "available_categories": list(stats["by_category"].keys()),
    }


@mcp.tool()
def delete_clip(clip_id: str) -> dict:
    """
    クリップを削除する（論理削除）。

    Args:
        clip_id: 削除するクリップのID

    Returns:
        削除結果
    """
    success = db.delete_clip(clip_id)
    if success:
        return {"status": "deleted", "clip_id": clip_id}
    return {"status": "not_found", "message": f"クリップが見つかりません: {clip_id}"}


# ========================================
# HTTP API Endpoints（iOS Shortcut等の非MCP経由用）
# ========================================

async def api_clip(request: Request):
    """POST /api/clip — 記事をクリップ

    既定は従来通り同期処理（iOS本体・Chrome拡張・MCP互換）。
    `Prefer: respond-async` ヘッダが付いた場合のみ202 Acceptedを返し、
    fetch+要約は背景タスクで処理する（Share Extension 用の低レイテンシパス）。
    """
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse(status_code=400, content={"error": "Invalid JSON"})

    url = body.get("url")
    if not url:
        return JSONResponse(status_code=400, content={"error": "url is required"})

    prefer = request.headers.get("prefer", "")
    is_async = "respond-async" in prefer.lower()

    if not is_async:
        # 従来同期パス
        result = await clip_url(
            url=url,
            memo=body.get("memo"),
            tags=body.get("tags"),
            category=body.get("category"),
            content=body.get("content"),
            title=body.get("title"),
            summary=body.get("summary"),
        )
        status_code = 200 if result["status"] in ("clipped", "already_exists") else 500
        return JSONResponse(status_code=status_code, content=result)

    # 非同期パス（Share Extension 用）
    normalized_url = normalize_x_url(url)

    existing = db.get_clip_by_url(normalized_url)
    if existing:
        return JSONResponse(content={
            "status": "already_exists",
            "clip": {
                "id": existing["id"],
                "title": existing["title"],
                "summary": existing["summary"],
                "url": existing["url"],
                "clipped_at": existing["clipped_at"],
                "processing_status": existing.get("processing_status", "ready"),
            },
            "message": "この記事は既にクリップ済みです",
        })

    clip_id = generate_clip_id()
    stored = db.save_clip_pending(
        clip_id=clip_id,
        url=normalized_url,
        title=body.get("title"),
        memo=body.get("memo"),
        category=body.get("category") or "other",
        tags=body.get("tags"),
    )
    effective_id = stored.get("id", clip_id)

    # 自分が挿入した新規行の場合のみワーカーを起動する。
    # URL競合で既存行が返ってきた場合（別リクエストが先行中）、
    # あるいは既に ready/failed の行ならワーカーを二重起動しない。
    inserted_new = (effective_id == clip_id) and stored.get("processing_status") == "pending"
    if inserted_new:
        asyncio.create_task(_process_clip_in_background(
            clip_id=effective_id,
            url=normalized_url,
            memo=body.get("memo"),
            tags=body.get("tags"),
            category=body.get("category"),
            content=body.get("content"),
            title=body.get("title"),
            summary=body.get("summary"),
            source_url=url,
        ))

    return JSONResponse(status_code=202, content={
        "status": "accepted",
        "clip": {
            "id": effective_id,
            "url": normalized_url,
            "processing_status": stored.get("processing_status", "pending"),
        },
    })


async def api_list_clips(request: Request):
    """GET /api/clips — クリップ一覧"""
    limit = int(request.query_params.get("limit", "20"))
    category = request.query_params.get("category")
    since = request.query_params.get("since")
    result = list_clips(limit=limit, category=category, since=since)
    return JSONResponse(content=result)


async def api_get_clip(request: Request):
    """GET /api/clips/{clip_id} — クリップ詳細

    `processing_error` は内部ログ専用のため公開レスポンスから除去する。
    """
    clip_id = request.path_params["clip_id"]
    result = get_clip(clip_id)
    if result.get("status") == "not_found":
        return JSONResponse(status_code=404, content=result)
    clip = result.get("clip")
    if isinstance(clip, dict):
        clip.pop("processing_error", None)
        clip.pop("pending_since", None)
    return JSONResponse(content=result)


async def api_search(request: Request):
    """GET /api/search — FTS5全文検索"""
    query = request.query_params.get("q", "")
    if not query:
        return JSONResponse(status_code=400, content={"error": "q parameter is required"})
    limit = int(request.query_params.get("limit", "10"))
    result = search_clips(query=query, limit=limit)
    return JSONResponse(content=result)


async def api_resummarize(request: Request):
    """POST /api/clips/{clip_id}/resummarize — 要約を再生成"""
    clip_id = request.path_params["clip_id"]

    clip = db.get_clip(clip_id)
    if not clip:
        return JSONResponse(status_code=404, content={"status": "not_found"})

    if not gemini_client:
        return JSONResponse(status_code=500, content={"status": "error", "message": "Gemini APIが設定されていません"})

    content = clip.get("content_md", "")
    if not content:
        return JSONResponse(status_code=400, content={"status": "error", "message": "本文がありません"})

    try:
        new_summary = await summarize_article(
            content=content,
            title=clip.get("title"),
            language=clip.get("language"),
            gemini_client=gemini_client,
            model=summary_model,
        )
        db.update_summary(clip_id, new_summary)
        return JSONResponse(content={"status": "resummarized", "clip_id": clip_id, "summary": new_summary})
    except Exception as e:
        logger.error(f"Resummarize failed: {e}")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


async def api_translate(request: Request):
    """POST /api/clips/{clip_id}/translate — 記事を日本語翻訳"""
    clip_id = request.path_params["clip_id"]

    clip = db.get_clip(clip_id)
    if not clip:
        return JSONResponse(status_code=404, content={"status": "not_found", "message": f"クリップが見つかりません: {clip_id}"})

    # 既に翻訳済みの場合はそのまま返す
    if clip.get("content_md_ja"):
        return JSONResponse(content={
            "status": "already_translated",
            "clip_id": clip_id,
            "content_md_ja": clip["content_md_ja"],
        })

    if not gemini_client:
        return JSONResponse(status_code=500, content={"status": "error", "message": "Gemini APIが設定されていません"})

    content = clip.get("content_md", "")
    if not content:
        return JSONResponse(status_code=400, content={"status": "error", "message": "本文がありません"})

    title = clip.get("title", "")

    # Gemini APIで翻訳
    prompt = f"""以下の英語の記事を日本語に翻訳してください。
Markdown形式を維持したまま、自然で読みやすい日本語にしてください。
見出し、リスト、リンク等のMarkdown構造はそのまま保持してください。

タイトル: {title}

---
{content}
---

日本語訳:"""

    try:
        response = await gemini_client.aio.models.generate_content(
            model=summary_model,
            contents=prompt,
        )
        translated = response.text.strip()

        # DB保存
        db.save_translation(clip_id, translated)

        return JSONResponse(content={
            "status": "translated",
            "clip_id": clip_id,
            "content_md_ja": translated,
        })
    except Exception as e:
        logger.error(f"Translation failed: {e}")
        return JSONResponse(status_code=500, content={"status": "error", "message": f"翻訳に失敗しました: {str(e)}"})


async def api_slack_send(request: Request):
    """POST /api/slack/send — 記事の引用をSlackに投稿"""
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse(status_code=400, content={"error": "Invalid JSON"})

    clip_id = body.get("clip_id")
    text = body.get("text", "")

    if not clip_id:
        return JSONResponse(status_code=400, content={"error": "clip_id is required"})
    if not text:
        return JSONResponse(status_code=400, content={"error": "text is required"})

    if not slack_webhook:
        return JSONResponse(status_code=500, content={"status": "error", "message": "SLACK_WEBHOOK_URL が設定されていません"})

    clip = db.get_clip(clip_id)
    if not clip:
        return JSONResponse(status_code=404, content={"status": "not_found"})

    title = clip.get("title") or "無題"
    url = clip.get("url") or ""

    success = await send_to_slack(
        webhook_url=slack_webhook,
        title=title,
        url=url,
        quote_text=text,
    )

    if success:
        return JSONResponse(content={"status": "sent", "message": "Slackに送信しました"})
    else:
        return JSONResponse(status_code=500, content={"status": "error", "message": "Slack送信に失敗しました"})


# X投稿の生成に必要な最低本文量。knowledge-hub の SOURCE_MIN_CONTENT_CHARS と同じ値で、
# これ未満だと向こうが「材料不足」として却下する。手前で弾いて理由をアプリに返す。
X_REQUEST_MIN_CONTENT_CHARS = 200
# 連打の抑止。Discord側のポーリングが2分間隔なので、これだけ空ければ結果が出ている
X_REQUEST_COOLDOWN_MINUTES = 10


async def api_request_x_post(request: Request):
    """POST /api/clips/{clip_id}/x-request — このクリップでX投稿を作るよう依頼する

    DiscordのArticle Sourcesチャンネルへ `clip:<id> <url>` を投げるだけ。生成・承認・投稿は
    knowledge-hub 側（x-article-source ジョブ）が担当し、結果はDiscordにプレビューとして出る。
    """
    clip_id = request.path_params["clip_id"]

    clip = db.get_clip(clip_id)
    if not clip:
        return JSONResponse(status_code=404, content={
            "status": "not_found", "message": f"クリップが見つかりません: {clip_id}"})

    if not x_request_webhook:
        return JSONResponse(status_code=500, content={
            "status": "error",
            "message": "DISCORD_ARTICLE_SOURCE_WEBHOOK_URL が設定されていません"})

    # 本文が無いまま依頼しても向こうで材料不足として却下される。理由が分かるうちに返す
    processing_status = clip.get("processing_status", "ready")
    if processing_status == "pending":
        return JSONResponse(status_code=409, content={
            "status": "processing", "message": "本文の取得中です。少し待ってから再実行してください"})
    content = (clip.get("content_md") or "").strip()
    if len(content) < X_REQUEST_MIN_CONTENT_CHARS:
        return JSONResponse(status_code=400, content={
            "status": "no_content",
            "message": f"本文が{len(content)}字しかないため投稿を作れません"})

    # 連打の抑止。厳密な二重投稿の防止は knowledge-hub 側の処理済みURL台帳が担うので、
    # ここは「押したのに何も起きない」と思って連打された分を吸収するだけでよい
    requested_at = clip.get("x_requested_at")
    if requested_at:
        try:
            elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(requested_at)
            if elapsed < timedelta(minutes=X_REQUEST_COOLDOWN_MINUTES):
                return JSONResponse(content={
                    "status": "already_requested",
                    "requested_at": requested_at,
                    "message": "依頼済みです。Discordのプレビューを確認してください"})
        except ValueError:
            pass  # 壊れた値は無視して再依頼を許す

    sent = await request_x_post(
        webhook_url=x_request_webhook,
        clip_id=clip_id,
        url=clip.get("url") or "",
        title=clip.get("title"),
    )
    if not sent:
        return JSONResponse(status_code=500, content={
            "status": "error", "message": "Discordへの送信に失敗しました"})

    db.mark_x_requested(clip_id)
    return JSONResponse(content={
        "status": "queued",
        "clip_id": clip_id,
        "message": "Discordに依頼しました。数分後にプレビューが届きます"})


async def health_check(request: Request):
    """GET /health"""
    stats = db.get_stats()
    return JSONResponse({
        "status": "ok",
        "total_clips": stats["total_clips"],
        "categories": CATEGORIES,
    })


# ========================================
# ライフサイクルイベント
# ========================================

@contextlib.asynccontextmanager
async def lifespan(app):
    logger.info("Starting Article Clipper MCP Server...")
    logger.info(f"Data dir: {data_dir}")
    logger.info(f"Gemini: {'configured' if gemini_client else 'disabled (no API key)'}")
    logger.info(f"Summary model: {summary_model}")
    logger.info(f"Grok: {'configured (' + grok_model + ')' if grok_api_key else 'disabled (no API key)'}")
    stats = db.get_stats()
    logger.info(f"Total clips: {stats['total_clips']}")
    # 起動時: 再起動/デプロイで取り残された pending を全て failed に倒す
    # （asyncio.create_task のジョブは旧プロセスと一緒に消滅しているため、TTLなしで一掃）
    try:
        db.expire_stale_pending(timeout_minutes=0)
    except Exception:
        logger.exception("expire_stale_pending on startup failed")
    yield
    logger.info("Shutting down Article Clipper MCP Server...")


# ========================================
# ASGI App 構築
# ========================================

api_key = get_api_key()
auth_enabled = bool(api_key)

web_dir = Path(__file__).parent / "web"

inner_app = Starlette(
    middleware=[
        Middleware(CORSMiddleware,
                   allow_origins=["*"],
                   allow_methods=["GET", "POST", "OPTIONS"],
                   allow_headers=["Authorization", "Content-Type"],
                   allow_credentials=False),
        Middleware(BearerAuthMiddleware, api_key=api_key, enabled=auth_enabled),
    ],
    routes=[
        Route('/health', health_check),
        Route('/healthz', health_check),
        Route('/api/clip', api_clip, methods=['POST']),
        Route('/api/clips', api_list_clips),
        Route('/api/slack/send', api_slack_send, methods=['POST']),
        Route('/api/clips/{clip_id}/resummarize', api_resummarize, methods=['POST']),
        Route('/api/clips/{clip_id}/translate', api_translate, methods=['POST']),
        # {clip_id:path} が全部拾うので、個別アクションは必ずその手前に置く
        Route('/api/clips/{clip_id}/x-request', api_request_x_post, methods=['POST']),
        Route('/api/clips/{clip_id:path}', api_get_clip),
        Route('/api/search', api_search),
        Mount('/web', app=StaticFiles(directory=str(web_dir), html=True), name='web'),
        Mount('/', app=mcp.sse_app()),
    ],
    lifespan=lifespan,
)

# HostHeaderMiddleware: Fly.ioでのDNS rebinding protection対応
app = HostHeaderMiddleware(inner_app, expected_host="article-clipper-mcp")


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8765"))
    host = os.getenv("HOST", "127.0.0.1")

    print(f"Starting Article Clipper MCP Server on {host}:{port}...")
    print(f"SSE endpoint: http://{host}:{port}/sse")
    print(f"Health check: http://{host}:{port}/health")
    print(f"Authentication: {'enabled' if auth_enabled else 'disabled'}")

    uvicorn.run(app, host=host, port=port)
