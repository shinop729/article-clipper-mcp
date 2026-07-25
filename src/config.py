"""環境変数・設定管理"""

import os
from pathlib import Path


def get_data_dir() -> Path:
    """データディレクトリ取得（DATA_DIR環境変数 or カレントディレクトリ）"""
    if os.getenv("DATA_DIR"):
        return Path(os.getenv("DATA_DIR"))
    return Path(".")


def get_api_key() -> str | None:
    """MCP認証用APIキー"""
    return os.getenv("MCP_API_KEY")


def get_gemini_key() -> str | None:
    """Gemini API キー"""
    return os.getenv("GEMINI_API_KEY")


def get_slack_webhook() -> str | None:
    """Slack Webhook URL"""
    return os.getenv("SLACK_WEBHOOK_URL")


def get_x_request_webhook() -> str | None:
    """DiscordのArticle SourcesチャンネルへのWebhook URL（X投稿の生成依頼用）

    knowledge-hub の x-article-source ジョブがこのチャンネルを2分間隔で読み、
    `clip:<id> <url>` を見つけると当該クリップの本文からX投稿を生成する。

    **knowledge-hub 側の通知用Webhookとは別のものを作ること。** 向こうは
    `ARTICLE_SOURCE_WEBHOOK_IDS` にIDを列挙したWebhookだけを人間の投稿として扱う
    （自分の通知を読み直す無限ループを避けるため）。
    """
    return os.getenv("DISCORD_ARTICLE_SOURCE_WEBHOOK_URL")


def get_summary_model() -> str:
    """要約に使用するGeminiモデル"""
    return os.getenv("SUMMARY_MODEL", "gemini-3-flash-preview")


def get_grok_api_key() -> str | None:
    """Grok (xAI) API キー"""
    return os.getenv("GROK_API_KEY")


def get_grok_model() -> str:
    """Grok抽出に使用するモデル"""
    return os.getenv("GROK_MODEL", "grok-4-fast")


# カテゴリ定義
CATEGORIES = [
    "competitor_analysis",
    "market_research",
    "technology",
    "business_model",
    "management",
    "product",
    "ai_ml",
    "fintech",
    "reference",
    "other",
]
