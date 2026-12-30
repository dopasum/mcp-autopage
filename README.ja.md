# MCP AutoPage

[English](https://github.com/dopasum/mcp-autopage/blob/main/README.md) · Python 3.11 以上 · MIT

FastMCP の検索結果を、指定したバイト数に収まる件数ずつ返します。Pydantic モデルの型と取得順を保ち、続きは `next_cursor` で取得できます。

## インストール

```sh
python -m pip install mcp-autopage
```

開発版は [GitHub](https://github.com/dopasum/mcp-autopage) から直接インストールできます。

```sh
python -m pip install https://github.com/dopasum/mcp-autopage/archive/refs/heads/main.zip
```

## 使い方

[実行例](https://github.com/dopasum/mcp-autopage/blob/main/examples/quickstart.py) は4人の一覧とデモ用の固定利用者を使います。

```python
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel
from mcp_autopage import Page, Pager, Scope


class User(BaseModel):
    id: int
    name: str


mcp = FastMCP("Directory")
pager = Pager(User)
users = [User(id=n, name=f"Ada {n}") for n in range(1, 5)]


@mcp.tool()
async def search(query: str, cursor: str | None = None) -> Page[User]:
    rows = [user for user in users if query in user.name]
    return await pager.page(
        source=rows,
        scope=Scope("demo", "search", query),
        cursor=cursor,
        max_items=2,
        max_bytes=16_384,
    )
```

以下の `python examples/...` コマンドは、[ソース ZIP](https://github.com/dopasum/mcp-autopage/archive/refs/heads/main.zip) を展開したプロジェクトのルートで実行します。

## クライアントと移行

`Page[User].model_json_schema()` は既定でクライアントに返す JSON の形式を示します。出力用の別名とフィールドシリアライザーの戻り型も反映します。入力の形式を確認するときは `Page[User].model_json_schema(mode="validation")` を使ってください。

[公式 SDK の FastMCP](https://py.sdk.modelcontextprotocol.io/v1/) は、明示した `Page[User]` をもとに `tools/list` で `outputSchema` を公開します。検索結果の続きは同じ検索引数と直前の `structuredContent.next_cursor` を `tools/call` に渡して取得します。毎回 `items` を順に追加し、`has_more` が false、`next_cursor` が null なら終了です。ツール一覧そのものを取得するカーソルとは別です。[MCP 仕様](https://modelcontextprotocol.io/specification/latest/server/tools) と [stdio での実例](https://github.com/dopasum/mcp-autopage/blob/main/examples/benchmark.py) も参照してください。

従来の `async def search(query: str) -> list[User]` を上の例に変えると戻り値の形が変わります。移行期間中は `search_paged` など別名で併設し、クライアントをループに対応させてから旧版を廃止してください。ネストしたモデル、任意項目、日時も型付きのまま扱えます。

### 小さな一覧にデコレーターを使う

上記と同じモデル、一覧、pager を使えます。

```python
from mcp_autopage import paginate


@mcp.tool()
@paginate(pager, scope=lambda query: Scope("demo", "lookup", query), max_items=2)
async def lookup(query: str) -> list[User]:
    return [user for user in users if query in user.name]
```

SDK 上の引数名、既定値、非同期動作を保ち、キーワード専用の `cursor` を追加します。同期または非同期の scope コールバックは毎回、元の引数を既定値も含めて名前付きで受け取ります。初回だけ一覧関数を呼び出し、全件をディープコピーして保存します。検索ごとに保持するため小さな一覧向けです。`cursor` は予約名です。可変長引数と位置専用引数は使えません。型注釈は実行時に解決できるようにします。静的型検査では追加のキーワードを `ParamSpec` で表現できないため、引数まで厳密に検査する場合は明示 API を使ってください。

## 認可とデータの一貫性

- **毎ページ**、`page` の前か scope コールバック内で認可を確認します。認証済み利用者、ツール名、正規化した検索条件・並び順・スナップショット版をサーバー側で `Scope(user, tool, query)` に結び付けます。利用者 ID は入力から信用しないでください。
- 固定の一覧または `async fetch(offset, limit) -> Sequence[User]` を渡します。要求より少ない件数は終端を表します。1回の取得は先読み込みで最大 `max_items + 1` 件です。50件中13件を返したら次はオフセット13から37件を再読できます。副作用なく再読できる取得元が必要です。上流カーソルしかない場合は、残りと上流カーソルをスナップショット別に上限付きで保存するアダプターを別途用意してください。使い切りイテレーターを直接渡すことはできません。
- 一意な順序と固定スナップショットを使います。途中で挿入・削除が起きると欠落や重複があり得ます。`python examples/sqlite_demo.py` は固定 SQLite データをワーカースレッドから取得し、読み出し履歴を表示します。OFFSET による走査コストは別途かかります。
- 同じイベントループ内で pager を共有します。ランダムな不透明カーソルは発行後300秒で失効し、1,024件を超えると古い順に破棄します。`ttl_seconds` と `max_cursors` で変更できます。有効なカーソルの再試行は同じ位置からです。再起動、期限切れ、破棄、scope 不一致、別ワーカーでは `InvalidCursor` になるため、途中結果を破棄して最初から検索します。複数ワーカーでは発行元に振り分けるなどの対策が必要です。

## 上限とエラー

既定は50件、16,384バイトです。SDK のシリアライズに依存するため `mcp==1.30.0` に固定しています。`result_json(page)` は成功時の `CallToolResult` を別名使用・`exclude_none=True` のコンパクトな Pydantic JSON として再現します。エスケープされた整形済みテキストと構造化データの両方、フィールド名、カーソル、フラグを含めて UTF-8 で計測します。JSON-RPC 外枠、通信ヘッダー、転送形式、独自のミドルウェア、エラー応答は対象外です。決定的なシリアライザーを使い、計測後のページを変更しないでください。他の SDK やバージョンは別途検証が必要です。

`max_tokens` と `count_tokens` を渡すと両方の上限を守ります。コールバックは上記 JSON 全体を受け取り、非負整数を返します。`count_tokens=len` は文字数による**概算**です。モデル別の計測にはそのモデルのトークナイザーを渡します。トークン数は単調に増えるとは限らないため、件数の多い候補から順に検証します。`max_items` は控えめに設定してください。バイト上限だけなら終端候補を別に調べ、残りは二分探索します。

先頭から1件も収まらないと `RecordTooLarge` です。予算を増やすか大きな項目を別取得にします。空ページすら収まらない場合は `BudgetTooSmall` です。いずれもカーソルは進みません。MCP 経由では `isError` とエラー本文を確認します。

## 固定件数方式との比較

Linux x86-64、CPython 3.13.13、mcp 1.30.0、Pydantic 2.14.4 で `python examples/benchmark.py` を実行しました。各系列の ID は1〜200、タイトルは通常20回、17の倍数で500回繰り返します。公式クライアントが毎ページをスキーマ検証し、受信結果を独立に再計測します。比較対象は同じ応答形式でバイト上限を十分に大きくした50件固定です。

| タイトル | ページ数 | 最大バイト | 固定時の最大バイト | 固定時の超過ページ |
|---|---:|---:|---:|---:|
| abc | 5 | 16,297 | 18,897 | 3/4 |
| 日本語 | 12 | 16,377 | 48,177 | 4/4 |
| 🍎🥝🍊 | 23 | 16,257 | 62,817 | 4/4 |

全系列で各200件を順に回収しました。[開発環境と検査方法](https://github.com/dopasum/mcp-autopage/blob/main/CONTRIBUTING.md)
