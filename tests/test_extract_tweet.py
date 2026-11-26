"""extract_tweet の oEmbed フォールバックに関するテスト。

- publish.twitter.com は publish.x.com へ301するため、publish.x.com を直接叩き
  リダイレクトも追うこと。
- 正規化後の /i/web/status/<id> は oEmbed で解決できないため、
  _fetch_article はハンドル入りの元URLを extract_tweet に渡すこと。
"""

import asyncio
import unittest
from unittest import mock

from src import clipper
from src.clipper import _to_oembed_url, extract_tweet


class _FakeResp:
    status_code = 200

    def json(self):
        return {
            "author_name": "tester",
            "html": '<blockquote><p lang="ja">こんにちは &amp; world</p>&mdash; tester</blockquote>',
        }


class ToOembedUrlTests(unittest.TestCase):
    def test_handle_url_is_converted_to_twitter_com(self):
        self.assertEqual(
            _to_oembed_url("https://x.com/3imzdo3/status/2123340620458852590?s=20"),
            "https://twitter.com/3imzdo3/status/2123340620458852590",
        )

    def test_mobile_twitter_url(self):
        self.assertEqual(
            _to_oembed_url("https://mobile.twitter.com/sama/status/1"),
            "https://twitter.com/sama/status/1",
        )

    def test_i_web_url_is_left_as_is(self):
        url = "https://x.com/i/web/status/2123340620458852590"
        self.assertEqual(_to_oembed_url(url), url)


class ExtractTweetTests(unittest.TestCase):
    def test_calls_publish_x_com_with_redirects_and_handle_url(self):
        with mock.patch.object(clipper.httpx, "get", return_value=_FakeResp()) as get:
            result = extract_tweet("https://x.com/tester/status/123")

        args, kwargs = get.call_args
        self.assertEqual(args[0], "https://publish.x.com/oembed")
        self.assertTrue(kwargs.get("follow_redirects"))
        self.assertEqual(kwargs["params"]["url"], "https://twitter.com/tester/status/123")
        self.assertEqual(result["content_md"], "こんにちは & world")
        self.assertEqual(result["author"], "tester")


class _HtmlResp(_FakeResp):
    def __init__(self, p_inner):
        self._p = p_inner

    def json(self):
        return {"author_name": "tester",
                "html": f'<blockquote><p lang="zxx">{self._p}</p>&mdash; tester</blockquote>'}


class LinkOnlyGuardTests(unittest.TestCase):
    def _run(self, p_inner):
        with mock.patch.object(clipper.httpx, "get", return_value=_HtmlResp(p_inner)):
            return extract_tweet("https://x.com/tester/status/123")

    def test_x_article_link_only_is_rejected(self):
        # 実例: X Article 投稿は oEmbed 本文が t.co リンクだけになる
        self.assertIsNone(self._run(
            '<a href="https://t.co/Rf8zmm0bjY">https://t.co/Rf8zmm0bjY</a>'))

    def test_image_link_only_is_rejected(self):
        self.assertIsNone(self._run(
            '<a href="https://t.co/abc">https://t.co/abc</a> <a href="https://t.co/x">pic.x.com/xyz</a>'))

    def test_text_with_link_is_kept(self):
        result = self._run('新しい記事を書きました <a href="https://t.co/abc">https://t.co/abc</a>')
        self.assertIsNotNone(result)
        self.assertIn("新しい記事を書きました", result["content_md"])


class FetchArticleSourceUrlTests(unittest.TestCase):
    def test_oembed_fallback_receives_original_url(self):
        import src.server as srv

        seen = {}

        def fake_extract_tweet(u):
            seen["url"] = u
            return {"title": "t", "author": "a", "date": None,
                    "site_name": "X (Twitter)", "content_md": "body", "language": None}

        with mock.patch.object(srv, "grok_api_key", None), \
                mock.patch.object(srv, "extract_tweet", fake_extract_tweet):
            article = asyncio.run(srv._fetch_article(
                "https://x.com/i/web/status/123",
                source_url="https://x.com/tester/status/123",
            ))

        self.assertEqual(seen["url"], "https://x.com/tester/status/123")
        self.assertEqual(article["content_md"], "body")

    def test_falls_back_to_url_when_source_url_missing(self):
        import src.server as srv

        seen = {}

        def fake_extract_tweet(u):
            seen["url"] = u
            return None

        with mock.patch.object(srv, "grok_api_key", None), \
                mock.patch.object(srv, "extract_tweet", fake_extract_tweet):
            asyncio.run(srv._fetch_article("https://x.com/i/web/status/123"))

        self.assertEqual(seen["url"], "https://x.com/i/web/status/123")


if __name__ == "__main__":
    unittest.main()
