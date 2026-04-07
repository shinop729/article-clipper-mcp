"""Slack Webhook通知"""

import logging
import httpx

logger = logging.getLogger(__name__)


async def send_to_slack(
    webhook_url: str,
    title: str,
    url: str,
    quote_text: str,
) -> bool:
    """
    記事の引用テキストをSlackに投稿する。

    フォーマット:
        📎 *記事タイトル*
        <URL|元記事>

        > 引用テキスト
    """
    if not webhook_url:
        return False

    # 引用テキストの各行に > を付ける
    quoted_lines = "\n".join(f">{line}" for line in quote_text.split("\n"))

    text = f"📎 *{title}*\n<{url}|元記事>\n\n{quoted_lines}"

    payload = {
        "text": text,
        "unfurl_links": False,
        "unfurl_media": False,
    }

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(webhook_url, json=payload, timeout=10.0)
            if resp.status_code == 200:
                logger.info(f"Slack notification sent: {title}")
                return True
            else:
                logger.error(f"Slack webhook failed ({resp.status_code}): {resp.text}")
                return False
    except Exception as e:
        logger.error(f"Slack notification error: {e}")
        return False
