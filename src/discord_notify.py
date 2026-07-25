"""Discord Webhook通知（knowledge-hub のX投稿パイプラインへの依頼）

iOSアプリの「X投稿を作る」ボタンから、クリップ済み記事をX短文投稿のソースとして
knowledge-hub に渡す。Discordの「Article Sources」チャンネルへ投稿すると、向こうの
launchdジョブ（x-article-source、2分間隔）が拾って生成し、プレビューを承認フローに載せる。

本文そのものは送らない（Discordの2000字制限に収まらない）。`clip:<id>` を書いておけば
knowledge-hub が article-clipper の REST API を引いて完全な本文を取得する。X長文記事や
ペイウォール記事のように、向こうのサーバーからは取得できない本文を渡せるのがこの経路の要点。
"""

import logging

import httpx

logger = logging.getLogger(__name__)

_TIMEOUT = 10.0
_TITLE_MAX = 200  # Discord側の可読性のため。本文はclip_id経由で取るので切り詰めて問題ない


async def request_x_post(
    webhook_url: str,
    clip_id: str,
    url: str,
    title: str | None,
) -> bool:
    """X投稿の生成依頼をArticle Sourcesチャンネルへ送る（成功でTrue）

    メッセージ形式:
        📱 ArticleClipper: <タイトル>
        clip:<id> <url>

    1行目は人間がDiscordを見たときに何の記事か分かるようにするためのもの。
    knowledge-hub 側は `clip:<id>` とURLだけを解釈し、残りはメモとして無視する
    （メモが貼付本文として採用されるのは400字以上のときだけなので、混線しない）。
    """
    if not webhook_url or not clip_id or not url:
        return False

    label = (title or "").strip().replace("\n", " ")[:_TITLE_MAX] or "（タイトルなし）"
    content = f"📱 ArticleClipper: {label}\nclip:{clip_id} {url}"

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                webhook_url,
                json={"content": content, "allowed_mentions": {"parse": []}},
                timeout=_TIMEOUT,
            )
            if resp.status_code in (200, 204):
                logger.info(f"X post request sent: {clip_id}")
                return True
            logger.error(f"Discord webhook failed ({resp.status_code}): {resp.text}")
            return False
    except Exception as e:
        logger.error(f"Discord webhook error: {e}")
        return False
