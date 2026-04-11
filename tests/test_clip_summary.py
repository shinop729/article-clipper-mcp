"""Integration tests for clip_url behavior with client-supplied summary and
X URL deduplication.

Uses a temp DB and stubs the Gemini client so we can prove that
summarize_article is NOT called when `summary` is provided, and IS called
when it is omitted.
"""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class _FakeGeminiClient:
    """Sentinel object standing in for a live Gemini client.

    We only need something truthy — `clip_url` checks `if gemini_client`
    before calling `summarize_article`, so any non-None object works.
    The actual generate_content call is intercepted by patching
    `src.server.summarize_article`.
    """


class ClipSummaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATA_DIR"] = self.tmp.name
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("GROK_API_KEY", None)
        os.environ.pop("MCP_API_KEY", None)

        import importlib
        import src.server as server_module
        importlib.reload(server_module)
        self.server = server_module

        # Inject a truthy fake Gemini client so the `elif gemini_client`
        # branch in clip_url() is reachable. Without this, the test could
        # not distinguish "summary bypassed Gemini" from "Gemini was
        # disabled at module init".
        self.server.gemini_client = _FakeGeminiClient()

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, coro):
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    def test_client_summary_bypasses_gemini(self):
        """summary param指定時、summarize_articleが一度も呼ばれない。"""
        client_summary = (
            "OpenAIが新モデルを発表。マルチモーダル性能が向上し、"
            "ツール使用のネイティブ対応が強化された。"
        )
        long_content = "A" * 2000  # > 500 chars, normally would trigger Gemini

        with patch(
            "src.server.summarize_article",
            side_effect=AssertionError("Gemini must NOT be called when summary is provided"),
        ) as mocked:
            result = self._run(self.server.clip_url(
                url="https://x.com/sama/status/9999999999",
                content=long_content,
                title="Test post",
                summary=client_summary,
                category="x_auto",
                tags=["auto", "llm", "run:test-001"],
            ))
            mocked.assert_not_called()

        self.assertEqual(result["status"], "clipped")
        self.assertEqual(result["clip"]["summary"], client_summary)

    def test_long_content_without_summary_calls_gemini(self):
        """summary未指定かつ長文のとき、summarize_articleが呼ばれる。

        S3a 回帰テスト: 「Gemini が本当に使われる経路」と「bypass 経路」が
        別々に動いていることを両方向から固定する。
        """
        long_content = "B" * 2000  # > 500 chars

        async def fake_summarize(*args, **kwargs):
            return "Geminiが生成した要約"

        with patch(
            "src.server.summarize_article",
            side_effect=fake_summarize,
        ) as mocked:
            result = self._run(self.server.clip_url(
                url="https://x.com/sama/status/8888888888",
                content=long_content,
                title="Test post 2",
                # no summary param
                category="x_auto",
                tags=["auto"],
            ))
            mocked.assert_called_once()

        self.assertEqual(result["status"], "clipped")
        self.assertEqual(result["clip"]["summary"], "Geminiが生成した要約")

    def test_x_url_normalization_deduplicates(self):
        """mobile.twitter.com の URL が x.com の同一 status ID と衝突し重複判定される。"""
        content = "hello world"
        first = self._run(self.server.clip_url(
            url="https://x.com/sama/status/1111111111?s=20",
            content=content,
            summary="dummy summary",
        ))
        second = self._run(self.server.clip_url(
            url="https://mobile.twitter.com/different_user/status/1111111111",
            content=content,
            summary="dummy summary 2",
        ))

        self.assertEqual(first["status"], "clipped")
        self.assertEqual(second["status"], "already_exists")
        # Both reference the same normalized URL
        self.assertEqual(
            first["clip"]["url"],
            second["clip"]["url"],
        )
        self.assertIn("i/web/status/1111111111", first["clip"]["url"])

    def test_delete_then_reinsert_is_visible(self):
        """論理削除 → 同一 URL の再投入で、二度目のクリップが一覧に復活する。

        Codex review の BLOCKER B1 回帰テスト。以前は ON CONFLICT(url) が
        is_deleted フラグを戻さなかったため、再投入しても list_clips に
        現れない不可視データになっていた。
        """
        url = "https://x.com/sama/status/3333333333"

        first = self._run(self.server.clip_url(
            url=url,
            content="first content",
            summary="first summary",
            category="x_auto",
            tags=["auto", "run:delete-reinsert-a"],
        ))
        self.assertEqual(first["status"], "clipped")

        # Rollback via logical delete
        deleted = self.server.db.delete_clip(first["clip"]["id"])
        self.assertTrue(deleted)
        # Verify it's hidden
        self.assertEqual(len(self.server.db.list_clips(limit=10, category="x_auto")), 0)

        # Re-insert with a slightly different URL variant (mobile subdomain, query param)
        second = self._run(self.server.clip_url(
            url="https://mobile.twitter.com/sama/status/3333333333?s=20",
            content="second content",
            summary="second summary",
            category="x_auto",
            tags=["auto", "run:delete-reinsert-b"],
        ))
        self.assertEqual(second["status"], "clipped")
        self.assertIsNotNone(
            second["clip"]["clipped_at"],
            "re-insert must return a fresh clipped_at (B1 regression)",
        )
        self.assertEqual(second["clip"]["summary"], "second summary")

        # Must be visible in list_clips again
        visible = self.server.db.list_clips(limit=10, category="x_auto")
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["summary"], "second summary")
        self.assertIn("run:delete-reinsert-b", visible[0]["tags"])


if __name__ == "__main__":
    unittest.main()
