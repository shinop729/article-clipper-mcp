"""SQLite + FTS5 データベース"""

import json
import sqlite3
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


class ClipDB:
    """記事クリップのSQLiteストレージ"""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self):
        """テーブル作成"""
        conn = self._connect()
        conn.executescript("""
            -- WALモード有効化
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS clips (
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL UNIQUE,
                title TEXT,
                author TEXT,
                published_date TEXT,
                site_name TEXT,
                content_md TEXT,
                summary TEXT,
                memo TEXT,
                category TEXT DEFAULT 'other',
                tags TEXT DEFAULT '[]',
                language TEXT,
                clipped_at TEXT NOT NULL,
                is_deleted INTEGER DEFAULT 0
            );

            -- 自動マイグレーション: content_md_ja カラム追加
            -- ALTER TABLE は IF NOT EXISTS をサポートしないため try/except で対応

            CREATE INDEX IF NOT EXISTS idx_clips_clipped_at
                ON clips(clipped_at DESC);
            CREATE INDEX IF NOT EXISTS idx_clips_category
                ON clips(category);
            CREATE INDEX IF NOT EXISTS idx_clips_url
                ON clips(url);
        """)

        # content_md_ja カラムの自動マイグレーション
        try:
            conn.execute("ALTER TABLE clips ADD COLUMN content_md_ja TEXT")
            conn.commit()
            logger.info("Added content_md_ja column")
        except sqlite3.OperationalError:
            pass  # 既に存在

        # processing_status / processing_error / pending_since 自動マイグレーション
        # x_requested_at: X投稿の生成依頼をDiscordへ送った時刻（連打の抑止に使う）
        for ddl, name in [
            ("ALTER TABLE clips ADD COLUMN processing_status TEXT NOT NULL DEFAULT 'ready'", "processing_status"),
            ("ALTER TABLE clips ADD COLUMN processing_error TEXT", "processing_error"),
            ("ALTER TABLE clips ADD COLUMN pending_since TEXT", "pending_since"),
            ("ALTER TABLE clips ADD COLUMN x_requested_at TEXT", "x_requested_at"),
        ]:
            try:
                conn.execute(ddl)
                conn.commit()
                logger.info(f"Added {name} column")
            except sqlite3.OperationalError:
                pass  # 既に存在

        # FTS5仮想テーブル（存在しない場合のみ作成）
        try:
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS clips_fts USING fts5(
                    title, summary, content_md, tags,
                    content='clips', content_rowid='rowid'
                );
            """)
        except sqlite3.OperationalError:
            pass

        # FTSトリガー（INSERT/UPDATE/DELETE時に自動同期）
        conn.executescript("""
            CREATE TRIGGER IF NOT EXISTS clips_ai AFTER INSERT ON clips BEGIN
                INSERT INTO clips_fts(rowid, title, summary, content_md, tags)
                VALUES (new.rowid, new.title, new.summary, new.content_md, new.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS clips_au AFTER UPDATE ON clips BEGIN
                INSERT INTO clips_fts(clips_fts, rowid, title, summary, content_md, tags)
                VALUES ('delete', old.rowid, old.title, old.summary, old.content_md, old.tags);
                INSERT INTO clips_fts(rowid, title, summary, content_md, tags)
                VALUES (new.rowid, new.title, new.summary, new.content_md, new.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS clips_ad AFTER DELETE ON clips BEGIN
                INSERT INTO clips_fts(clips_fts, rowid, title, summary, content_md, tags)
                VALUES ('delete', old.rowid, old.title, old.summary, old.content_md, old.tags);
            END;
        """)

        conn.commit()
        conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def save_clip(
        self,
        clip_id: str,
        url: str,
        title: str | None = None,
        author: str | None = None,
        published_date: str | None = None,
        site_name: str | None = None,
        content_md: str | None = None,
        summary: str | None = None,
        memo: str | None = None,
        category: str = "other",
        tags: list[str] | None = None,
        language: str | None = None,
    ) -> dict:
        """クリップを保存（URL重複時はUPDATE、ただし既存idを尊重）

        URL一意制約で競合した場合、既存行の `id` は書き換えない（`clip_id`不変性を保証）。
        発行済み clip_id を返却して呼び出し元の期待を守るため、挿入後に URL から実 ID を引き直す。
        """
        now = datetime.now(timezone.utc).isoformat()
        tags_json = json.dumps(tags or [], ensure_ascii=False)

        conn = self._connect()
        try:
            conn.execute("""
                INSERT INTO clips (id, url, title, author, published_date, site_name,
                                   content_md, summary, memo, category, tags, language, clipped_at,
                                   processing_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready')
                ON CONFLICT(url) DO UPDATE SET
                    title = COALESCE(excluded.title, title),
                    author = COALESCE(excluded.author, author),
                    content_md = COALESCE(excluded.content_md, content_md),
                    summary = COALESCE(excluded.summary, summary),
                    memo = COALESCE(excluded.memo, memo),
                    category = excluded.category,
                    tags = excluded.tags,
                    language = excluded.language,
                    clipped_at = excluded.clipped_at,
                    is_deleted = 0,
                    processing_status = 'ready',
                    processing_error = NULL,
                    pending_since = NULL
            """, (clip_id, url, title, author, published_date, site_name,
                  content_md, summary, memo, category, tags_json, language, now))
            conn.commit()
            existing = self.get_clip_by_url(url)
            if existing:
                return existing
            return {"id": clip_id, "url": url}
        finally:
            conn.close()

    def save_clip_pending(
        self,
        clip_id: str,
        url: str,
        title: str | None = None,
        memo: str | None = None,
        category: str = "other",
        tags: list[str] | None = None,
    ) -> dict:
        """pendingレコードを先に作成（非同期ジョブ用）

        競合時は既存行をそのまま返す（id不変）。呼び出し元は戻り値の id を使うこと。
        """
        now = datetime.now(timezone.utc).isoformat()
        tags_json = json.dumps(tags or [], ensure_ascii=False)

        conn = self._connect()
        try:
            conn.execute("""
                INSERT OR IGNORE INTO clips
                    (id, url, title, memo, category, tags, clipped_at,
                     processing_status, pending_since)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """, (clip_id, url, title, memo, category, tags_json, now, now))
            conn.commit()
            existing = self.get_clip_by_url(url)
            if existing:
                return existing
            return {"id": clip_id, "url": url, "processing_status": "pending"}
        finally:
            conn.close()

    def update_clip_content(
        self,
        clip_id: str,
        title: str | None = None,
        author: str | None = None,
        published_date: str | None = None,
        site_name: str | None = None,
        content_md: str | None = None,
        summary: str | None = None,
        language: str | None = None,
        category: str | None = None,
    ) -> bool:
        """pending中のクリップを完成させ、processing_status=ready に遷移"""
        conn = self._connect()
        try:
            sets = [
                "title = COALESCE(?, title)",
                "author = COALESCE(?, author)",
                "published_date = COALESCE(?, published_date)",
                "site_name = COALESCE(?, site_name)",
                "content_md = COALESCE(?, content_md)",
                "summary = COALESCE(?, summary)",
                "language = COALESCE(?, language)",
                "category = COALESCE(?, category)",
                "processing_status = 'ready'",
                "processing_error = NULL",
                "pending_since = NULL",
            ]
            params = [title, author, published_date, site_name,
                      content_md, summary, language, category, clip_id]
            cursor = conn.execute(
                f"UPDATE clips SET {', '.join(sets)} WHERE id = ? AND is_deleted = 0",
                params,
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    def mark_clip_failed(self, clip_id: str, error: str) -> bool:
        """processing_status を failed に遷移し、内部エラーを保存（API公開はしない）"""
        conn = self._connect()
        try:
            cursor = conn.execute(
                """UPDATE clips
                   SET processing_status = 'failed',
                       processing_error = ?,
                       pending_since = NULL
                   WHERE id = ? AND is_deleted = 0""",
                (error[:2000] if error else error, clip_id),
            )
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()

    def expire_stale_pending(self, timeout_minutes: int = 5) -> int:
        """TTLを超過した pending を failed に倒す（起動時リカバリ用）"""
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=timeout_minutes)).isoformat()
        conn = self._connect()
        try:
            cursor = conn.execute(
                """UPDATE clips
                   SET processing_status = 'failed',
                       processing_error = 'stale pending (server restart or crash)',
                       pending_since = NULL
                   WHERE processing_status = 'pending'
                     AND pending_since IS NOT NULL
                     AND pending_since < ?""",
                (cutoff,),
            )
            conn.commit()
            count = cursor.rowcount
            if count > 0:
                logger.warning(f"Expired {count} stale pending clip(s) to failed")
            return count
        finally:
            conn.close()

    def get_clip(self, clip_id: str) -> dict | None:
        """クリップ詳細取得"""
        conn = self._connect()
        row = conn.execute(
            "SELECT * FROM clips WHERE id = ? AND is_deleted = 0", (clip_id,)
        ).fetchone()
        conn.close()
        if row:
            d = dict(row)
            d["tags"] = json.loads(d.get("tags", "[]"))
            return d
        return None

    def get_clip_by_url(self, url: str) -> dict | None:
        """URL指定でクリップ取得"""
        conn = self._connect()
        row = conn.execute(
            "SELECT * FROM clips WHERE url = ? AND is_deleted = 0", (url,)
        ).fetchone()
        conn.close()
        if row:
            d = dict(row)
            d["tags"] = json.loads(d.get("tags", "[]"))
            return d
        return None

    def update_summary(self, clip_id: str, summary: str) -> bool:
        """要約を更新"""
        conn = self._connect()
        cursor = conn.execute(
            "UPDATE clips SET summary = ? WHERE id = ? AND is_deleted = 0",
            (summary, clip_id)
        )
        conn.commit()
        conn.close()
        return cursor.rowcount > 0

    def save_translation(self, clip_id: str, content_md_ja: str) -> bool:
        """翻訳結果を保存"""
        conn = self._connect()
        cursor = conn.execute(
            "UPDATE clips SET content_md_ja = ? WHERE id = ? AND is_deleted = 0",
            (content_md_ja, clip_id)
        )
        conn.commit()
        conn.close()
        return cursor.rowcount > 0

    def mark_x_requested(self, clip_id: str) -> bool:
        """X投稿の生成依頼を送った時刻を記録する"""
        conn = self._connect()
        cursor = conn.execute(
            "UPDATE clips SET x_requested_at = ? WHERE id = ? AND is_deleted = 0",
            (datetime.now(timezone.utc).isoformat(), clip_id)
        )
        conn.commit()
        conn.close()
        return cursor.rowcount > 0

    def list_clips(
        self,
        limit: int = 20,
        category: str | None = None,
        since: str | None = None,
    ) -> list[dict]:
        """クリップ一覧（新着順）"""
        conn = self._connect()
        query = "SELECT id, url, title, summary, category, tags, clipped_at, processing_status FROM clips WHERE is_deleted = 0"
        params: list = []

        if category:
            query += " AND category = ?"
            params.append(category)
        if since:
            query += " AND clipped_at >= ?"
            params.append(since)

        query += " ORDER BY clipped_at DESC LIMIT ?"
        params.append(limit)

        rows = conn.execute(query, params).fetchall()
        conn.close()
        result = []
        for row in rows:
            d = dict(row)
            d["tags"] = json.loads(d.get("tags", "[]"))
            result.append(d)
        return result

    def search_clips(self, query: str, limit: int = 10) -> list[dict]:
        """FTS5全文検索"""
        conn = self._connect()
        try:
            rows = conn.execute("""
                SELECT c.id, c.url, c.title, c.summary, c.category, c.tags, c.clipped_at,
                       c.processing_status, rank
                FROM clips_fts f
                JOIN clips c ON c.rowid = f.rowid
                WHERE clips_fts MATCH ? AND c.is_deleted = 0
                ORDER BY rank
                LIMIT ?
            """, (query, limit)).fetchall()
        except sqlite3.OperationalError as e:
            logger.warning(f"FTS5 search failed, falling back to LIKE: {e}")
            like_query = f"%{query}%"
            rows = conn.execute("""
                SELECT id, url, title, summary, category, tags, clipped_at,
                       processing_status, 0 as rank
                FROM clips
                WHERE is_deleted = 0
                    AND (title LIKE ? OR summary LIKE ? OR content_md LIKE ?)
                ORDER BY clipped_at DESC
                LIMIT ?
            """, (like_query, like_query, like_query, limit)).fetchall()
        conn.close()
        result = []
        for row in rows:
            d = dict(row)
            d["tags"] = json.loads(d.get("tags", "[]"))
            d.pop("rank", None)
            result.append(d)
        return result

    def delete_clip(self, clip_id: str) -> bool:
        """論理削除"""
        conn = self._connect()
        cursor = conn.execute(
            "UPDATE clips SET is_deleted = 1 WHERE id = ? AND is_deleted = 0",
            (clip_id,)
        )
        conn.commit()
        conn.close()
        return cursor.rowcount > 0

    def get_stats(self) -> dict:
        """統計情報"""
        conn = self._connect()
        total = conn.execute(
            "SELECT COUNT(*) FROM clips WHERE is_deleted = 0"
        ).fetchone()[0]
        by_category = conn.execute("""
            SELECT category, COUNT(*) as count
            FROM clips WHERE is_deleted = 0
            GROUP BY category ORDER BY count DESC
        """).fetchall()
        conn.close()
        return {
            "total_clips": total,
            "by_category": {row["category"]: row["count"] for row in by_category},
        }
