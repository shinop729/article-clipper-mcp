"""Grok API (xAI) クライアント: X投稿・記事の抽出

Grok Responses API のサーバーサイドツール (x_search, web_search) を使用して
X投稿やWeb記事のコンテンツを取得する。
"""

import json
import logging
import re

import httpx

logger = logging.getLogger(__name__)

GROK_RESPONSES_URL = "https://api.x.ai/v1/responses"
DEFAULT_MODEL = "grok-4-fast"
TIMEOUT = 45.0


async def _call_grok(
    prompt: str,
    tools: list[dict],
    api_key: str,
    model: str = DEFAULT_MODEL,
) -> str | None:
    """Grok Responses APIを呼び出し、テキスト応答を返す。"""
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                GROK_RESPONSES_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "input": [{"role": "user", "content": prompt}],
                    "tools": tools,
                    "temperature": 0,
                },
                timeout=TIMEOUT,
            )
            if resp.status_code != 200:
                logger.warning(f"Grok API error ({resp.status_code}): {resp.text[:300]}")
                return None

            data = resp.json()
            # Responses API: output[].content[].text
            for output in data.get("output", []):
                if output.get("type") == "message":
                    for content in output.get("content", []):
                        if content.get("type") == "output_text":
                            return content.get("text")

            logger.warning("No text content in Grok response")
            return None

        except httpx.TimeoutException:
            logger.warning(f"Grok API timeout ({TIMEOUT}s)")
            return None
        except Exception as e:
            logger.error(f"Grok API call failed: {e}")
            return None


def _parse_json_response(text: str) -> dict | None:
    """Grokの応答からJSONオブジェクトを抽出・パースする。"""
    # 1. 直接JSONパース
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    # 2. Markdownコードブロック内のJSON
    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # 3. テキスト中の最大のJSONオブジェクト
    # { から最後の } まで貪欲にマッチ
    match = re.search(r"(\{.*\})", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    return None


async def extract_x_post(
    url: str, api_key: str, model: str = DEFAULT_MODEL
) -> dict | None:
    """
    Grok x_search でX投稿の全文を取得する。

    Returns:
        extract_article() と同じdict形式。失敗時は None。
    """
    prompt = f"""Retrieve the full content of this X post: {url}

Return ONLY a JSON object with these exact fields:
{{
  "title": "Brief description under 80 chars",
  "author": "Display name of the poster",
  "date": "ISO 8601 date or null",
  "site_name": "X (Twitter)",
  "content_md": "Full text of the post in markdown",
  "language": "ISO 639-1 code (ja, en, etc.) or null"
}}

Rules:
- Include the COMPLETE original text, do NOT summarize
- For threads, include ALL posts in order, separated by \\n\\n---\\n\\n
- Preserve URLs, @mentions, and #hashtags
- Return ONLY valid JSON, no surrounding text"""

    raw = await _call_grok(prompt, [{"type": "x_search"}], api_key, model)
    if not raw:
        return None

    data = _parse_json_response(raw)
    if data and data.get("content_md"):
        logger.info(f"Grok extracted X post: {data.get('author')} ({len(data['content_md'])} chars)")
        return {
            "title": data.get("title"),
            "author": data.get("author"),
            "date": data.get("date"),
            "site_name": "X (Twitter)",
            "content_md": data["content_md"],
            "language": data.get("language"),
        }

    # フォールバック: JSON解析失敗だが応答テキストがある場合
    if raw and len(raw.strip()) > 30:
        handle_match = re.search(r"(?:x\.com|twitter\.com)/(\w+)/status/", url)
        logger.info(f"Grok X post: using raw text fallback ({len(raw)} chars)")
        return {
            "title": "X Post",
            "author": handle_match.group(1) if handle_match else None,
            "date": None,
            "site_name": "X (Twitter)",
            "content_md": raw.strip(),
            "language": None,
        }

    logger.warning(f"Grok failed to extract X post: {url}")
    return None


async def extract_article_fallback(
    url: str, api_key: str, model: str = DEFAULT_MODEL
) -> dict | None:
    """
    Grok web_search で記事を取得する（trafilatura失敗時のフォールバック）。

    Returns:
        extract_article() と同じdict形式。失敗時は None。
    """
    prompt = f"""Access and extract the full article content from this URL: {url}

Return ONLY a JSON object with these exact fields:
{{
  "title": "Article title",
  "author": "Author name or null",
  "date": "Publication date ISO 8601 or null",
  "site_name": "Website name or null",
  "content_md": "Full article body in clean markdown",
  "language": "ISO 639-1 code (ja, en, etc.) or null"
}}

Rules:
- Extract the FULL article body, do NOT summarize
- Convert to clean markdown (headers, lists, links, blockquotes)
- Remove navigation, ads, footers, cookie banners
- Preserve code blocks and tables
- Return ONLY valid JSON, no surrounding text"""

    raw = await _call_grok(prompt, [{"type": "web_search"}], api_key, model)
    if not raw:
        return None

    data = _parse_json_response(raw)
    if data and data.get("content_md"):
        logger.info(f"Grok extracted article: {data.get('title')} ({len(data['content_md'])} chars)")
        return {
            "title": data.get("title"),
            "author": data.get("author"),
            "date": data.get("date"),
            "site_name": data.get("site_name"),
            "content_md": data["content_md"],
            "language": data.get("language"),
        }

    logger.warning(f"Grok failed to extract article: {url}")
    return None
