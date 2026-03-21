"""
Article Clipper MCP Server

どのデバイスからでもURLを渡して記事を保存・要約・検索するMCPサーバー。

エンドポイント:
    /sse         MCP SSE（Claude Code用）
    /api/clip    POST: 記事クリップ
    /api/clips   GET: クリップ一覧
    /api/clips/{id}  GET: クリップ詳細
    /api/search  GET: FTS5全文検索
    /health      GET: ヘルスチェック

MCP Tools:
    clip_url      URL→本文抽出→要約→保存
    search_clips  FTS5全文検索
    get_clip      クリップ詳細取得
    list_clips    新着順一覧
    delete_clip   論理削除

環境変数:
    MCP_API_KEY       Bearer Token認証キー
    GEMINI_API_KEY    Gemini API キー（要約生成用）
    SLACK_WEBHOOK_URL Slack通知用Webhook URL（Phase 2）
    DATA_DIR          SQLiteデータディレクトリ
"""

import json
import logging
import os
from typing import Optional

from google import genai
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount, Route
from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth import BearerAuthMiddleware, HostHeaderMiddleware, get_api_key_from_env
from .clipper import extract_article, summarize_article, generate_clip_id
from .config import (
    get_data_dir, get_api_key, get_gemini_key,
    get_slack_webhook, get_summary_model, CATEGORIES,
)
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
summary_model = get_summary_model()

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

@mcp.tool()
async def clip_url(
    url: str,
    memo: str | None = None,
    tags: list[str] | None = None,
    category: str | None = None,
) -> dict:
    """
    URLから記事を取得・要約・保存する。

    Args:
        url: 記事のURL
        memo: ユーザーメモ（なぜ保存したか等）
        tags: タグリスト（例: ["ai", "agent"]）
        category: カテゴリ（technology, management, ai_ml 等）

    Returns:
        保存されたクリップの情報（id, title, summary, url, clipped_at）
    """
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

    # 記事取得・本文抽出
    article = extract_article(url)
    if not article:
        return {"status": "error", "message": f"記事の取得に失敗しました: {url}"}

    # LLM要約
    summary = None
    if gemini_client and article["content_md"]:
        summary = await summarize_article(
            content=article["content_md"],
            title=article["title"],
            language=article["language"],
            gemini_client=gemini_client,
            model=summary_model,
        )

    # 要約なしフォールバック
    if not summary and article["content_md"]:
        summary = article["content_md"][:300] + "..."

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
        summary=summary,
        memo=memo,
        category=category or "other",
        tags=tags,
        language=article["language"],
    )

    return {
        "status": "clipped",
        "clip": {
            "id": clip_id,
            "title": article["title"],
            "summary": summary,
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
    """POST /api/clip — 記事をクリップ"""
    try:
        body = await request.json()
    except json.JSONDecodeError:
        return JSONResponse(status_code=400, content={"error": "Invalid JSON"})

    url = body.get("url")
    if not url:
        return JSONResponse(status_code=400, content={"error": "url is required"})

    result = await clip_url(
        url=url,
        memo=body.get("memo"),
        tags=body.get("tags"),
        category=body.get("category"),
    )

    status_code = 200 if result["status"] in ("clipped", "already_exists") else 500
    return JSONResponse(status_code=status_code, content=result)


async def api_list_clips(request: Request):
    """GET /api/clips — クリップ一覧"""
    limit = int(request.query_params.get("limit", "20"))
    category = request.query_params.get("category")
    since = request.query_params.get("since")
    result = list_clips(limit=limit, category=category, since=since)
    return JSONResponse(content=result)


async def api_get_clip(request: Request):
    """GET /api/clips/{clip_id} — クリップ詳細"""
    clip_id = request.path_params["clip_id"]
    result = get_clip(clip_id)
    if result.get("status") == "not_found":
        return JSONResponse(status_code=404, content=result)
    return JSONResponse(content=result)


async def api_search(request: Request):
    """GET /api/search — FTS5全文検索"""
    query = request.query_params.get("q", "")
    if not query:
        return JSONResponse(status_code=400, content={"error": "q parameter is required"})
    limit = int(request.query_params.get("limit", "10"))
    result = search_clips(query=query, limit=limit)
    return JSONResponse(content=result)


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

async def startup():
    logger.info("Starting Article Clipper MCP Server...")
    logger.info(f"Data dir: {data_dir}")
    logger.info(f"Gemini: {'configured' if gemini_client else 'disabled (no API key)'}")
    logger.info(f"Summary model: {summary_model}")
    stats = db.get_stats()
    logger.info(f"Total clips: {stats['total_clips']}")


async def shutdown():
    logger.info("Shutting down Article Clipper MCP Server...")


# ========================================
# ASGI App 構築
# ========================================

api_key = get_api_key()
auth_enabled = bool(api_key)

inner_app = Starlette(
    middleware=[
        Middleware(BearerAuthMiddleware, api_key=api_key, enabled=auth_enabled),
    ],
    routes=[
        Route('/health', health_check),
        Route('/healthz', health_check),
        Route('/api/clip', api_clip, methods=['POST']),
        Route('/api/clips', api_list_clips),
        Route('/api/clips/{clip_id:path}', api_get_clip),
        Route('/api/search', api_search),
        Mount('/', app=mcp.sse_app()),
    ],
    on_startup=[startup],
    on_shutdown=[shutdown],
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
