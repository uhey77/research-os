"""Bounded Notion REST delivery; replace the auto report, preserve personal notes."""

import getpass
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical
from research_os.domain.services.reports import kind_for
from research_os.infrastructures import net
from research_os.infrastructures.config import credentials
from research_os.infrastructures.files import atomic_write
from research_os.infrastructures.notion.notion_export import export_notion, notion_report_text
from research_os.infrastructures.sqlite.outbox import Outbox

VERSION = "2025-09-03"
# 無料ワークスペースの添付上限（5 MiB）。
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024


class NotionFailure(ResearchError):
    pass


class Client:
    def __init__(self, token):
        self.token = token

    def call(self, method, path, data=None):
        request = urllib.request.Request(
            "https://api.notion.com/v1/" + path,
            data=canonical(data).encode() if data is not None else None,
            method=method,
            headers={
                "Authorization": "Bearer " + self.token,
                "Notion-Version": VERSION,
                "Content-Type": "application/json",
            },
        )
        try:
            with net.opener().open(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise NotionFailure(f"Notion HTTP {code}。再送前に照合してください") from None
        except OSError, ValueError, http.client.HTTPException:
            raise NotionFailure("Notion通信または応答の検査に失敗しました") from None

    def upload(self, filename, content_type, data):
        """1ファイルを単一パートで送り、添付に使うfile upload IDを返す。"""
        created = self.call(
            "POST", "file_uploads", {"filename": filename, "content_type": content_type}
        )
        boundary = "research-os-" + uuid.uuid4().hex
        body = (
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode()
            + data
            + f"\r\n--{boundary}--\r\n".encode()
        )
        request = urllib.request.Request(
            f"https://api.notion.com/v1/file_uploads/{UUID(created['id'])}/send",
            data=body,
            method="POST",
            headers={
                "Authorization": "Bearer " + self.token,
                "Notion-Version": VERSION,
                "Content-Type": "multipart/form-data; boundary=" + boundary,
            },
        )
        try:
            with net.opener().open(request, timeout=60) as response:
                sent = json.load(response)
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise NotionFailure(f"Notionへのファイル送信に失敗しました（HTTP {code}）") from None
        except OSError, ValueError, http.client.HTTPException:
            raise NotionFailure("Notionへのファイル送信に失敗しました") from None
        if sent.get("status") != "uploaded":
            raise NotionFailure("Notionへのファイル送信が完了していません")
        return str(UUID(created["id"]))

    def children(self, block_id):
        rows, cursor = [], None
        for _ in range(100):
            path = f"blocks/{UUID(block_id)}/children?page_size=100"
            if cursor:
                path += "&start_cursor=" + urllib.parse.quote(cursor)
            result = self.call("GET", path)
            rows.extend(result["results"])
            if not result.get("has_more"):
                return rows
            cursor = result["next_cursor"]
        raise ResearchError("Notionの本文が読み取り上限を超えました")


def secret_path(store):
    return credentials.secret_path(store, "notion.token")


def client_for(store):
    return Client(
        credentials.read_secret(
            secret_path(store),
            label="Notion認証ファイル",
            missing="Notion認証が未設定です。notion configureを実行してください",
        )
    )


def configure(store, data_source_id, token=None):
    source = str(UUID(data_source_id))
    token = (
        token
        if token is not None
        else getpass.getpass("Notion Internal Integration Secret（非表示）: ")
    ).strip()
    if not re.fullmatch(r"(?:ntn_|secret_)[A-Za-z0-9_\-]+", token):
        raise ResearchError("Notionトークンの形式が不正です")
    # The known data source is the access boundary; cannot be read across workspaces.
    data = Client(token).call("GET", f"data_sources/{source}")
    if str(UUID(data["id"])) != source:
        raise ResearchError("Notionの保存先が一致しません")
    path = secret_path(store)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(path, token.encode())
    return {"configured": True, "data_source_id": source}


def rich(text):
    return [
        {"type": "text", "text": {"content": text[i : i + 1800]}} for i in range(0, len(text), 1800)
    ]


def block(kind, text):
    return {"object": "block", "type": kind, kind: {"rich_text": rich(text)}}


# ページは「自動レポート → 区切り線 → 本人が自由に書く欄」の順に並べる。
# 再登録時は区切り線より上の、前回書いたブロックだけを置き換える。
DIVIDER = {"object": "block", "type": "divider", "divider": {}}


def written_path(store, page_id):
    """前回このページに書いた自動レポートのブロックIDを記録するファイル。"""
    return store.root / "notion-pages" / f"{UUID(page_id)}.json"


def report_head(client, page_id):
    """ページ先頭から最初の区切り線の手前までのブロック（自動レポート部分）。"""
    top = client.children(page_id)
    for index, b in enumerate(top):
        if b["type"] == "divider":
            return top[:index]
    raise ResearchError("Notionページの区切り線が見つかりません。照合してください")


def replace_report(store, client, page_id, children):
    """区切り線より上を新しい自動レポートに置き換える。

    上にあるブロックが前回書いたものと一致しない（本人が書き足した等）ときは何も消さずに止める。
    新しい版を先に先頭へ書いてから古い版を消すので、途中で失敗しても本文は失われない。
    """
    path = written_path(store, page_id)
    recorded = json.loads(path.read_text())["blocks"] if path.exists() else []
    old = report_head(client, page_id)
    if [str(UUID(b["id"])) for b in old] != recorded:
        raise ResearchError(
            "区切り線より上に自動レポート以外のブロックがあります。照合してください"
        )
    client.call(
        "PATCH",
        f"blocks/{page_id}/children",
        {"children": children, "position": {"type": "start"}},
    )
    for b in old:
        client.call("DELETE", f"blocks/{UUID(b['id'])}")
    new = report_head(client, page_id)
    verify_blocks(client, new, children)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(path, canonical({"blocks": [str(UUID(b["id"])) for b in new]}).encode())


def report_blocks(record, attachment=None):
    text = notion_report_text(record)
    rows = []
    table: dict[str, Any] | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("|"):
            cells = [x.strip() for x in re.split(r"(?<!\\)\|", line.strip("|"))]
            if all(re.fullmatch(r":?-+:?", c) for c in cells):
                continue
            if table is None:
                table = {
                    "object": "block",
                    "type": "table",
                    "table": {
                        "table_width": len(cells),
                        "has_column_header": True,
                        "has_row_header": False,
                        "children": [],
                    },
                }
                rows.append(table)
            cast(dict[str, Any], table["table"])["children"].append(
                {
                    "object": "block",
                    "type": "table_row",
                    "table_row": {"cells": [rich(c) for c in cells]},
                }
            )
        else:
            table = None
            match = re.match(r"^(#{1,3}) (.*)", line)
            if match:
                rows.append(block("heading_" + str(len(match[1])), match[2]))
            elif line.startswith("- "):
                rows.append(block("bulleted_list_item", line[2:]))
            else:
                rows.append(block("paragraph", line))
    if attachment is not None:
        # 開いてすぐ目に入るよう、HTMLレポートは先頭に置く。
        rows.insert(0, attachment)
    if kind_for(record).notion_provenance:
        rows.append(block("paragraph", "元データのハッシュ：" + record["snapshot_hash"]))
    if len(rows) > 100:
        raise ResearchError("Notionレポートが100ブロックを超えました")
    # A single append operation avoids partial batches and never touches user blocks.
    return rows


def html_block(upload_id, caption):
    """アップロード済みHTMLを埋め込むブロック。Notion上でページ内にそのまま表示される。"""
    return {
        "object": "block",
        "type": "embed",
        "embed": {"file_upload": {"id": upload_id}, "caption": rich(caption)},
    }


def properties(flat, schema, *, initial):
    result = {}
    for name, value in flat.items():
        if name.startswith("date:"):
            if name.endswith(":start"):
                result[name.split(":")[1]] = {"date": {"start": value}}
            continue
        # タイトル・分類・関連研究は本人が変えてもよい。初回作成時だけ書く。
        if not initial:
            continue
        kind = schema[name]["type"]
        if kind in {"title", "rich_text"}:
            result[name] = {kind: rich(value or "")}
        elif kind in {"select", "status"}:
            result[name] = {kind: {"name": value} if value is not None else None}
        elif kind == "relation":
            result[name] = {
                kind: [{"id": str(UUID(url.rsplit("/", 1)[1]))} for url in json.loads(value)]
            }
        else:
            raise ResearchError("未対応のNotionプロパティ形式です: " + name)
    return result


def scalar(prop):
    kind = prop.get("type") or next(iter(prop))
    value = prop[kind]
    if kind in {"title", "rich_text"}:
        return "".join(x.get("plain_text", x.get("text", {}).get("content", "")) for x in value)
    if kind in {"select", "status"}:
        return value["name"] if value else None
    if kind == "date":
        return value["start"] if value else None
    if kind == "relation":
        return sorted(str(UUID(x["id"])) for x in value)
    return value


def shape(b):
    kind = b["type"]
    value = b[kind]
    if kind == "table":
        return [kind, value["table_width"], value["has_column_header"], value["has_row_header"]]
    if kind == "table_row":
        return [kind, [scalar({"rich_text": c}) for c in value["cells"]]]
    if kind == "embed":
        # 読み戻すと署名付きの一時URLになるため、キャプションだけを照合する。
        return [kind, scalar({"rich_text": value.get("caption", [])})]
    return [kind, scalar({"rich_text": value.get("rich_text", [])})]


def verify_blocks(client, actual, expected):
    if len(actual) != len(expected):
        raise ResearchError("Notionレポートのブロック件数が一致しません")
    for got, wanted in zip(actual, expected, strict=True):
        if shape(got) != shape(wanted):
            raise ResearchError("Notionレポート本文が一致しません")
        if wanted["type"] == "table":
            verify_blocks(client, client.children(got["id"]), wanted["table"]["children"])


def upload_attachment(client, attachment):
    """HTMLレポートをNotionへ送り、埋め込みブロックを返す。失敗しても本文の保存は止めない。"""
    if attachment is None:
        return None, None
    path = Path(attachment)
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ATTACHMENT_BYTES:
            raise ResearchError("添付できないファイルです")
        upload_id = client.upload(path.name, "text/html", path.read_bytes())
    except ResearchError, OSError:
        return None, block(
            "paragraph",
            "実装レポートHTMLは添付できませんでした。Slackの朝の報告を参照してください。",
        )
    return html_block(upload_id, "実装レポート（HTML）：" + path.name), None


def deliver(
    store, project, experiment, destination, source, research_page, client=None, attachment=None
):
    source = str(UUID(source))
    exported = export_notion(store, project, experiment, destination, source, research_page)
    ledger = Outbox(store)
    if exported["status"] == "SUCCEEDED":
        return {"status": "SUCCEEDED", "event_id": exported["event_id"]}
    client = client or client_for(store)
    schema = client.call("GET", f"data_sources/{source}")["properties"]
    event = ledger.claim(destination, lease_seconds=1800, event_id=exported["event_id"])
    if event is None:
        return {"status": "BLOCKED", "event_id": exported["event_id"]}
    try:
        record = next(
            r
            for r in store.records()
            if r["snapshot_hash"] == event["snapshot_hash"]
            and r["spec"]["project_id"] == project
            and r["spec"]["experiment_id"] == experiment
            and r["spec"]["revision"] == event["revision"]
        )
        store.verify(record)
        # 同じ実験のページは台帳の外部IDで特定する（Notion側に照合用の項目は持たない）。
        page = None
        if event["target_external_id"]:
            page = client.call("GET", f"pages/{UUID(event['target_external_id'])}")
            if str(UUID(page["parent"]["data_source_id"])) != source or page.get("in_trash"):
                raise ResearchError("Notionページの保存先または削除状態が一致しません")
        props = properties(
            exported["request"]["pages"][0]["properties"], schema, initial=page is None
        )
        attached, note = upload_attachment(client, attachment)
        children = report_blocks(record, attached or note)
        if page is None:
            page = client.call(
                "POST",
                "pages",
                {
                    "parent": {"type": "data_source_id", "data_source_id": source},
                    "properties": props,
                    "children": [DIVIDER],
                },
            )
        page_id = str(UUID(page["id"]))
        # 自動レポート部分だけを最新版に置き換える。区切り線より下には触れない。
        replace_report(store, client, page_id, children)
        client.call("PATCH", f"pages/{page_id}", {"properties": props})
        saved = client.call("GET", f"pages/{page_id}")
        if str(UUID(saved["parent"]["data_source_id"])) != source:
            raise ResearchError("Notionの保存先が一致しません")
        for name, wanted in props.items():
            if scalar(saved["properties"][name]) != scalar(wanted):
                raise ResearchError("Notionの保存内容が一致しません: " + name)
        return ledger.finish(
            event["event_id"],
            event["attempt_token"],
            "SUCCEEDED",
            external_id=page_id,
            detail="HTTP保存後、プロパティ・自動レポート全文・数値表を照合済み",
        )
    except ResearchError, KeyError, ValueError, TypeError, StopIteration:
        # Any step may have written. Never automatically repeat a partially completed delivery.
        return ledger.finish(
            event["event_id"],
            event["attempt_token"],
            "UNKNOWN",
            detail="Notion同期が完了しませんでした。外部の版・本文と照合が必要です",
        )
