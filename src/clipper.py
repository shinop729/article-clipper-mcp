"""記事クリッピングパイプライン: URL → 本文抽出 → 要約"""

import html as html_module
import logging
import re
from typing import Optional

import httpx
import trafilatura
from nanoid import generate as nanoid

logger = logging.getLogger(__name__)


def extract_article(url: str) -> dict | None:
    """
    URLから記事本文とメタデータを抽出する。

    Returns:
        {
            "title": str | None,
            "author": str | None,
            "date": str | None,
            "site_name": str | None,
            "content_md": str,
            "language": str | None,
        }
        抽出失敗時は None
    """
    try:
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            logger.warning(f"Failed to fetch URL: {url}")
            return None

        content = trafilatura.extract(
            downloaded,
            output_format="markdown",
            include_links=True,
            include_images=False,
            include_tables=True,
            favor_recall=True,
        )

        if not content:
            logger.warning(f"No content extracted from: {url}")
            return None

        metadata = trafilatura.extract_metadata(downloaded)

        result = {
            "title": metadata.title if metadata else None,
            "author": metadata.author if metadata else None,
            "date": metadata.date if metadata else None,
            "site_name": metadata.sitename if metadata else None,
            "content_md": content,
            "language": metadata.language if metadata else None,
        }

        logger.info(f"Extracted article: {result['title']} ({len(content)} chars)")
        return result

    except Exception as e:
        logger.error(f"Error extracting article from {url}: {e}")
        return None


# X status URLs can be either:
#   https://x.com/<username>/status/<id>           — public tweet URL
#   https://x.com/i/web/status/<id>                — canonical / app URL
#   https://mobile.twitter.com/<username>/status/<id>
# Allow one-or-more path segments before "status/<id>" so both forms match.
_X_STATUS_RE = re.compile(
    r'^https?://(?:mobile\.)?(?:x|twitter)\.com/(?:[^/]+/)+status/(\d+)',
    re.IGNORECASE,
)


def is_x_url(url: str) -> bool:
    """X (Twitter) のステータスURLかどうか判定"""
    return bool(_X_STATUS_RE.match(url))


def normalize_x_url(url: str) -> str:
    """
    X投稿URLを正規化する。

    x.com / twitter.com / mobile.twitter.com の表記揺れを統一し、
    クエリパラメータ・フラグメント・末尾スラッシュを除去する。

    status ID ベースで同一投稿を判定できるよう `https://x.com/i/web/status/{id}`
    形式に寄せる。X投稿URLでない場合は入力をそのまま返す。
    """
    if not url:
        return url
    m = _X_STATUS_RE.match(url)
    if not m:
        return url
    return f"https://x.com/i/web/status/{m.group(1)}"


# ハンドル入りのステータスURL（/i/web/status/ は除外）
_X_HANDLE_STATUS_RE = re.compile(
    r'^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d+)',
    re.IGNORECASE,
)

OEMBED_ENDPOINT = "https://publish.x.com/oembed"

# oEmbed 本文中のリンク（t.co 等の URL と pic.twitter.com / pic.x.com の画像リンク）
_LINK_ONLY_RE = re.compile(r'https?://\S+|\bpic\.(?:twitter|x)\.com/\S+', re.IGNORECASE)


def _to_oembed_url(url: str) -> str:
    """oEmbed に渡すURLを作る。

    oEmbed は `https://x.com/i/web/status/<id>` 形式を解決できないため、
    ハンドル入りURLなら `https://twitter.com/<handle>/status/<id>` に整形する
    （クエリ・フラグメントも落とす）。ハンドルが無い場合はそのまま返す。
    """
    m = _X_HANDLE_STATUS_RE.match(url)
    if m and m.group(1).lower() != "i":
        return f"https://twitter.com/{m.group(1)}/status/{m.group(2)}"
    return url


def extract_tweet(url: str) -> dict | None:
    """
    oEmbed APIでツイートテキストを取得する。

    Args:
        url: ハンドル入りの投稿URL（例: https://x.com/<handle>/status/<id>）。
            正規化済みの /i/web/status/<id> 形式は oEmbed で解決できない。

    Returns:
        extract_article() と同じdict形式。失敗時は None。
    """
    try:
        oembed_url = _to_oembed_url(url)
        # publish.twitter.com は publish.x.com へ301するようになったため、
        # 直接 publish.x.com を叩きつつ、将来の移転に備えてリダイレクトも追う。
        resp = httpx.get(
            OEMBED_ENDPOINT,
            params={"url": oembed_url},
            timeout=15.0,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            logger.warning(f"oEmbed failed ({resp.status_code}) for: {url}")
            return None

        data = resp.json()
        html_content = data.get("html", "")

        # <p> タグからテキスト抽出
        texts = re.findall(r'<p[^>]*>(.*?)</p>', html_content, re.DOTALL)
        content_parts = []
        for t in texts:
            clean = html_module.unescape(re.sub(r'<[^>]+>', '', t).strip())
            if clean:
                content_parts.append(clean)

        if not content_parts:
            logger.warning(f"No text extracted from oEmbed for: {url}")
            return None

        content_md = "\n\n".join(content_parts)

        # X Article（長文記事）やリンクだけの投稿は oEmbed の本文が t.co リンクのみになる。
        # これを ready で保存すると重複判定で再取得もできなくなるため、取得失敗として扱う。
        if not _LINK_ONLY_RE.sub("", content_md).strip():
            logger.warning(f"oEmbed returned link-only content (X Article?) for: {url}")
            return None
        author_name = data.get("author_name", "")

        result = {
            "title": f"@{author_name} のポスト" if author_name else "X Post",
            "author": author_name,
            "date": None,
            "site_name": "X (Twitter)",
            "content_md": content_md,
            "language": None,
        }

        logger.info(f"Extracted tweet by @{author_name} ({len(content_md)} chars)")
        return result

    except Exception as e:
        logger.error(f"Error extracting tweet from {url}: {e}")
        return None


async def summarize_article(
    content: str,
    title: str | None,
    language: str | None,
    gemini_client,
    model: str,
) -> str:
    """
    記事本文をGemini APIで要約する。

    Returns:
        日本語の3-5行要約
    """
    if len(content) < 100:
        return content[:500]

    max_chars = 15000
    trimmed = content[:max_chars]

    prompt = f"""以下の記事を日本語で要約してください。

フォーマット:
- 1行目: 記事の核心を1文で（「〜という記事。」の形式）
- 2行目以降: 主要ポイントを箇条書き（3〜6個、各1文で端的に）
- 各箇条書きは「- 」で始める

例:
SaaSの評価倍率が30倍から10倍に急落した背景を分析した記事。
- ARR成長率よりもフリーキャッシュフローが評価指標の主軸に移行
- AIネイティブ企業が従来型SaaSのリプレースを加速
- 顧客獲得コストの上昇で「効率的成長」が必須に

タイトル: {title or '(不明)'}
言語: {language or '(不明)'}

---
{trimmed}
---

要約:"""

    try:
        response = await gemini_client.aio.models.generate_content(
            model=model,
            contents=prompt,
        )
        return response.text.strip()
    except Exception as e:
        logger.error(f"Summarization failed: {e}")
        return content[:300] + "..."


def generate_clip_id() -> str:
    """ナノID生成（12文字、URL-safe）"""
    return nanoid(size=12)
