"""Unit tests for normalize_x_url and is_x_url."""

import unittest

from src.clipper import is_x_url, normalize_x_url


class IsXUrlTest(unittest.TestCase):
    def test_x_com(self):
        self.assertTrue(is_x_url("https://x.com/sama/status/1234567890"))

    def test_twitter_com(self):
        self.assertTrue(is_x_url("https://twitter.com/sama/status/1234567890"))

    def test_mobile_twitter(self):
        self.assertTrue(is_x_url("https://mobile.twitter.com/sama/status/1234567890"))

    def test_with_query_params(self):
        self.assertTrue(
            is_x_url("https://x.com/sama/status/1234567890?s=20&t=abc")
        )

    def test_case_insensitive_scheme(self):
        self.assertTrue(is_x_url("HTTPS://X.com/sama/status/1234567890"))

    def test_not_x_url(self):
        self.assertFalse(is_x_url("https://example.com/article/123"))
        self.assertFalse(is_x_url("https://x.com/sama"))
        self.assertFalse(is_x_url("https://x.com/sama/status/"))

    def test_canonical_i_web_status_form(self):
        """https://x.com/i/web/status/<id> (app/canonical URL) も X URL として認識される。
        normalize_x_url の出力でもあるので、is_x_url との整合性が取れている必要がある。"""
        self.assertTrue(is_x_url("https://x.com/i/web/status/1234567890"))

    def test_is_x_url_idempotent_with_normalize(self):
        """サーバー側が返した canonical URL を再入力しても X URL として判定される。"""
        variants = [
            "https://x.com/sama/status/1234567890",
            "https://twitter.com/sama/status/1234567890?s=20",
            "https://mobile.twitter.com/sama/status/1234567890",
        ]
        for v in variants:
            self.assertTrue(is_x_url(v), v)
            canonical = normalize_x_url(v)
            self.assertTrue(
                is_x_url(canonical),
                f"canonical form {canonical} should also match is_x_url",
            )
            # Idempotent: normalizing the canonical form yields itself
            self.assertEqual(normalize_x_url(canonical), canonical)


class NormalizeXUrlTest(unittest.TestCase):
    CANONICAL = "https://x.com/i/web/status/1234567890"

    def test_plain_x_url(self):
        self.assertEqual(
            normalize_x_url("https://x.com/sama/status/1234567890"),
            self.CANONICAL,
        )

    def test_twitter_com(self):
        self.assertEqual(
            normalize_x_url("https://twitter.com/sama/status/1234567890"),
            self.CANONICAL,
        )

    def test_mobile_twitter(self):
        self.assertEqual(
            normalize_x_url("https://mobile.twitter.com/sama/status/1234567890"),
            self.CANONICAL,
        )

    def test_strips_query_params(self):
        self.assertEqual(
            normalize_x_url("https://x.com/sama/status/1234567890?s=20&t=abc"),
            self.CANONICAL,
        )

    def test_strips_fragment(self):
        self.assertEqual(
            normalize_x_url("https://x.com/sama/status/1234567890#photo"),
            self.CANONICAL,
        )

    def test_case_insensitive_host(self):
        self.assertEqual(
            normalize_x_url("https://X.COM/SAMA/status/1234567890"),
            self.CANONICAL,
        )

    def test_different_users_same_id_collapse(self):
        """同じ status ID は user が違っても同じに正規化される。
        （X では status ID が一意なので、user 名は無視して良い）"""
        self.assertEqual(
            normalize_x_url("https://x.com/userA/status/1234567890"),
            normalize_x_url("https://x.com/userB/status/1234567890"),
        )

    def test_non_x_url_pass_through(self):
        url = "https://example.com/article/123?x=y"
        self.assertEqual(normalize_x_url(url), url)

    def test_empty_string(self):
        self.assertEqual(normalize_x_url(""), "")


if __name__ == "__main__":
    unittest.main()
