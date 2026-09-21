"""Bounded Notion REST delivery; append revision reports, preserve personal notes."""

import getpass
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, cast
from uuid import UUID

from .notion_export import export_notion
from .outbox import Outbox
from .reports import render_report
from .slack import _NoRedirect
from .store import atomic_write, now
from .validation import ResearchError, canonical

VERSION = "2025-09-03"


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
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise NotionFailure(f"Notion HTTP {code}。再送前に照合してください") from None
        except OSError, ValueError, http.client.HTTPException:
            raise NotionFailure("Notion通信または応答の検査に失敗しました") from None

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
    return store.root / "secrets" / "notion.token"


def client_for(store):
    path = secret_path(store)
    if not path.exists():
        raise ResearchError("Notion認証が未設定です。notion configureを実行してください")
    if path.stat().st_mode & 0o077:
        raise ResearchError("Notion認証ファイルには0600の権限が必要です")
    return Client(path.read_text().strip())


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


def report_blocks(record, event_id):
    text = render_report(record).split("## 本人の考察・判断", 1)[0]
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1（出典はローカル保存）", text)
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
            rows.append(
                block("heading_" + str(len(match[1])), match[2])
                if match
                else block("paragraph", line)
            )
    if len(rows) >= 100:
        raise ResearchError("Notionレポートが100ブロックを超えました")
    # A single append operation avoids partial batches and never replaces user blocks.
    return rows + [block("paragraph", "配送イベントID：" + event_id)]


def properties(flat, schema, *, initial):
    result = {}
    for name, value in flat.items():
        if name.startswith("date:"):
            if name.endswith(":start"):
                result[name.split(":")[1]] = {"date": {"start": value}}
            continue
        if not initial and name in {"Review Status", "Name"}:
            continue
        kind = schema[name]["type"]
        if kind in {"title", "rich_text"}:
            result[name] = {kind: rich(value or "")}
        elif kind == "number":
            result[name] = {kind: value}
        elif kind in {"select", "status"}:
            result[name] = {kind: {"name": value} if value is not None else None}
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
    return value


def shape(b):
    kind = b["type"]
    value = b[kind]
    if kind == "table":
        return [kind, value["table_width"], value["has_column_header"], value["has_row_header"]]
    if kind == "table_row":
        return [kind, [scalar({"rich_text": c}) for c in value["cells"]]]
    return [kind, scalar({"rich_text": value.get("rich_text", [])})]


def verify_blocks(client, actual, expected):
    if len(actual) != len(expected):
        raise ResearchError("Notionレポートのブロック件数が一致しません")
    for got, wanted in zip(actual, expected, strict=True):
        if shape(got) != shape(wanted):
            raise ResearchError("Notionレポート本文が一致しません")
        if wanted["type"] == "table":
            verify_blocks(client, client.children(got["id"]), wanted["table"]["children"])


def deliver(store, project, experiment, destination, source, client=None):
    source = str(UUID(source))
    exported = export_notion(store, project, experiment, destination, source)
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
        query = client.call(
            "POST",
            f"data_sources/{source}/query",
            {
                "filter": {
                    "and": [
                        {"property": "Project ID", "rich_text": {"equals": project}},
                        {"property": "Experiment ID", "rich_text": {"equals": experiment}},
                    ]
                },
                "page_size": 100,
            },
        )
        if query.get("has_more") or len(query["results"]) > 1:
            raise ResearchError("同じ実験のNotionページが複数あります")
        page = query["results"][0] if query["results"] else None
        if event["target_external_id"] and (
            not page or UUID(page["id"]) != UUID(event["target_external_id"])
        ):
            raise ResearchError("登録済みNotionページと検索結果が一致しません")
        if page:
            if str(UUID(page["parent"]["data_source_id"])) != source or page.get("in_trash"):
                raise ResearchError("Notionページの保存先または削除状態が一致しません")
            old_revision = scalar(page["properties"]["Revision"])
            if old_revision is None or old_revision >= event["revision"]:
                raise ResearchError("同じ版または新しい版がNotionにあります。照合してください")
        props = properties(
            exported["request"]["pages"][0]["properties"], schema, initial=page is None
        )
        children = report_blocks(record, event["event_id"])
        marker = f"自動レポート revision {event['revision']} / {event['event_id']}"
        # Tables nested in a toggle require two appends (Notion nesting limit).
        toggle = block("toggle", marker)
        if page is None:
            page = client.call(
                "POST",
                "pages",
                {
                    "parent": {"type": "data_source_id", "data_source_id": source},
                    "properties": props,
                    "children": [block("heading_2", "本人メモ")],
                },
            )
        page_id = str(UUID(page["id"]))
        existing = client.children(page_id)
        if any(b["type"] == "toggle" and shape(b)[1] == marker for b in existing):
            raise ResearchError("同じ配送のレポートが既にあります。照合してください")
        added = client.call("PATCH", f"blocks/{page_id}/children", {"children": [toggle]})
        toggle_id = str(UUID(added["results"][0]["id"]))
        client.call("PATCH", f"blocks/{toggle_id}/children", {"children": children})
        verify_blocks(client, client.children(toggle_id), children)
        props["Last Synced"] = {"date": {"start": now()}}
        client.call("PATCH", f"pages/{page_id}", {"properties": props})
        saved = client.call("GET", f"pages/{page_id}")
        if str(UUID(saved["parent"]["data_source_id"])) != source:
            raise ResearchError("Notionの保存先が一致しません")
        for name, wanted in props.items():
            got = scalar(saved["properties"][name])
            expected = scalar(wanted)
            # Notion may normalize timestamp offsets and fractional precision.
            if name in {"Last Observed", "Last Synced"}:
                from datetime import datetime

                if (
                    abs(
                        (
                            datetime.fromisoformat(got) - datetime.fromisoformat(expected)
                        ).total_seconds()
                    )
                    >= 60
                ):
                    raise ResearchError("Notionの同期日時が一致しません")
            elif got != expected:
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
