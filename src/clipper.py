"""記事クリッピングパイプライン: URL → 本文抽出 → 要約"""

import logging
from typing import Optional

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

    prompt = f"""以下の記事を日本語で3〜5行に要約してください。
要約には記事の主要な主張・データ・結論を含めてください。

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
