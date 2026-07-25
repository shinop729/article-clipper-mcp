# Article Clipper MCP Server

Web記事・X投稿のクリッピング・要約・保存・検索を自動化するMCPサーバー。

## アーキテクチャ

```
iPhone App / Chrome拡張 / Claude Code
         ↓ POST /api/clip
Article Clipper MCP Server (Fly.io, sin)
  ├─ Grok API (xAI): X投稿取得 (x_search) + 記事フォールバック (web_search)
  ├─ trafilatura: Web記事本文抽出（第1手段）
  ├─ oEmbed API: X投稿フォールバック
  ├─ Gemini API: 日本語要約・翻訳
  ├─ SQLite + FTS5: 保存・全文検索
  └─ MCP SSE: Claude Code連携
```

### コンテンツ取得フロー

```
URL入力
  ├─ content直接渡し → そのまま使用
  ├─ X/Twitter URL
  │     ├─ Grok x_search → スレッド含む全文取得
  │     └─ 失敗時 → oEmbed フォールバック
  └─ 一般記事URL
        ├─ trafilatura → Markdown抽出
        └─ 失敗時 → Grok web_search フォールバック
```

## クライアント

| クライアント | 用途 |
|-------------|------|
| [iOS App](../ArticleClipper/) | iPhoneからクリップ・一覧・詳細・翻訳 |
| [Chrome拡張](../article-clipper-extension/) | ブラウザからワンクリッククリップ |
| Claude Code | MCP経由でクリップ・検索 |

## API

| エンドポイント | メソッド | 説明 |
|---------------|---------|------|
| `/api/clip` | POST | 記事クリップ（`url` 必須、`content` `memo` `category` `tags` 任意） |
| `/api/clips` | GET | 一覧（`?limit=&category=&since=`） |
| `/api/clips/{id}` | GET | 詳細 |
| `/api/clips/{id}/translate` | POST | 日本語翻訳 |
| `/api/clips/{id}/resummarize` | POST | 要約再生成 |
| `/api/clips/{id}/x-request` | POST | X投稿の生成を knowledge-hub へ依頼（後述） |
| `/api/search` | GET | FTS5検索（`?q=&limit=`） |
| `/health` | GET | ヘルスチェック |
| `/sse` | SSE | MCP接続（Claude Code用） |

認証: `Authorization: Bearer <MCP_API_KEY>`（`/health` 除く）

## デプロイ

```bash
fly deploy
```

- URL: https://article-clipper-mcp.fly.dev
- リージョン: sin
- auto-suspend有効

## 環境変数

| 変数 | 必須 | 説明 |
|------|------|------|
| `GEMINI_API_KEY` | ○ | Gemini API キー（要約・翻訳） |
| `MCP_API_KEY` | ○ | Bearer Token認証キー |
| `GROK_API_KEY` | - | Grok (xAI) APIキー（X投稿取得・記事フォールバック） |
| `GROK_MODEL` | - | Grokモデル（デフォルト: `grok-4-fast`） |
| `SLACK_WEBHOOK_URL` | - | Slack通知用Webhook URL |
| `DISCORD_ARTICLE_SOURCE_WEBHOOK_URL` | - | X投稿の生成依頼を投げるDiscord Webhook（後述） |
| `DATA_DIR` | - | SQLiteデータディレクトリ（Fly.io: `/data`） |

Fly.ioへのシークレット設定: `fly secrets set GROK_API_KEY=xai-...`

## X投稿の生成依頼（`/api/clips/{id}/x-request`）

iOSアプリの詳細画面「X投稿を作る」から呼ぶ。DiscordのArticle Sourcesチャンネルへ
`clip:<id> <url>` を投稿するだけで、記事の生成・承認・投稿は knowledge-hub 側の
`x-article-source` ジョブ（2分間隔）が担当する。

**本文はDiscordに送らない。** knowledge-hub が `clip:<id>` を見て `/api/clips/{id}` から
完全な本文を取る。X長文記事やペイウォール記事のように、向こうのサーバーからは取得できない
本文を渡せるのがこの経路の目的。

- Webhookは**knowledge-hubの通知用とは別に作る**。向こうはWebhook IDの完全一致でのみ
  自動投稿を受け付ける（自分の通知を読み直す無限ループの防止）
- 本文が200字未満・取得中のクリップは送らずに理由を返す（向こうで材料不足として却下されるため）
- 同一クリップの再依頼は10分間吸収する（連打対策。二重投稿の防止本体は knowledge-hub 側）

## ローカル開発

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # API キーを設定
python -m src.server   # http://127.0.0.1:8765
```

## 技術スタック

- Python 3.13 / FastMCP / Starlette / uvicorn
- SQLite + FTS5 / trafilatura / Gemini API (`gemini-3-flash-preview`)
- Grok API (xAI) / Responses API (`grok-4-fast`, x_search / web_search)
- Fly.io (512MB, auto-suspend)
