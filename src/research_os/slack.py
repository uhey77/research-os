"""Explicit, one-shot Slack Incoming Webhook transport. Never retries a POST."""

import getpass
import http.client
import json
import re
import urllib.error
import urllib.request

from .outbox import Outbox
from .store import atomic_write
from .validation import ResearchError, canonical, digest


def _secret_path(store, destination):
    if not re.fullmatch(r"slack:[A-Za-z0-9_-]{1,64}", destination):
        raise ResearchError("Slackの送信先名が不正です")
    return store.root / "secrets" / (destination.replace(":", "-") + ".webhook")


def _validate(url, team_id):
    if not re.fullmatch(
        r"https://hooks\.slack\.com/services/" + re.escape(team_id) + r"/[A-Za-z0-9]+/[A-Za-z0-9]+",
        url,
    ):
        raise ResearchError("Webhookの形式またはワークスペースIDが一致しません")


def configure(store, destination, team_id, channel_id, url=None):
    path = _secret_path(store, destination)
    if not re.fullmatch(r"T[A-Z0-9]+", team_id) or not re.fullmatch(r"C[A-Z0-9]+", channel_id):
        raise ResearchError("Slackのワークスペース・チャンネルIDが不正です")
    url = (url if url is not None else getpass.getpass("Incoming Webhook URL（非表示）: ")).strip()
    _validate(url, team_id)
    binding = canonical({"service": "slack", "team_id": team_id, "channel_id": channel_id})
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute(
            "SELECT config_json FROM destination_bindings WHERE destination=?", (destination,)
        ).fetchone()
        if old and old[0] != binding:
            raise ResearchError("送信先は既存のワークスペース・チャンネルに固定されています")
        if path.exists() and path.read_text().strip() != url:
            raise ResearchError("既存Webhookと異なります。別の送信先名で設定してください")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path, url.encode())
        db.execute(
            "INSERT OR IGNORE INTO destination_bindings VALUES (?,?)", (destination, binding)
        )
        db.commit()
    return {"destination": destination, "configured": True, "channel_id": channel_id}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post(url, body):
    """Return sanitized outcome; neither response bodies nor exceptions reach logs."""
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=30) as response:
            if response.status == 200 and response.read(32).strip() == b"ok":
                return "SUCCEEDED", "Slack HTTP 200 / ok（メッセージID未取得）", 0
            return "UNKNOWN", "Slack応答を成功と判定できません。外部照合が必要", 0
    except urllib.error.HTTPError as exc:
        code = exc.code
        delay = exc.headers.get("Retry-After", "60") if exc.headers else "60"
        exc.close()
        if code == 429:
            seconds = min(int(delay), 86400) if delay.isdecimal() else 60
            return "FAILED", "Slack HTTP 429（送信拒否）", seconds
        if code in {400, 403, 404, 410}:
            return "FAILED", f"Slack HTTP {code}（送信拒否）", 0
        return "UNKNOWN", f"Slack HTTP {code}。外部照合が必要", 0
    except OSError, ValueError, http.client.HTTPException:
        return "UNKNOWN", "Slack通信中断。外部照合が必要", 0


def message(event):
    p = event["payload"]
    # Explicit whitelist: no source paths, raw files, free-form research text, or code.
    kind = p.get("record_type")
    description = (
        "Dailyを更新しました。考察・次の作業はNotionを確認してください。"
        if kind == "DAILY"
        else "自動実験のコマンド終了後に出力を検査しました。"
        if kind == "AUTOMATED_EXECUTION"
        else "既存結果の記録です。実験の再実行・AI分析は行っていません。"
    )
    text = (
        f"Research Agent：保存済み結果の登録\n"
        f"実験: {event['experiment_id']} / revision {event['revision']}\n"
        f"検査: {p['summary'].get('validation_status', '未確認')}\n"
        f"{description}\n"
        f"Event: {event['event_id']}"
    )
    return {"text": text, "mrkdwn": False, "unfurl_links": False, "unfurl_media": False}


def send_one(store, destination, *, event_id=None, notion_url=None):
    path = _secret_path(store, destination)
    if not path.exists():
        raise ResearchError("Webhook未設定です。slack configureを実行してください")
    if path.stat().st_mode & 0o077:
        raise ResearchError("Webhookファイルは所有者のみ読み書き可能にしてください（0600）")
    with store.connection() as db:
        row = db.execute(
            "SELECT config_json FROM destination_bindings WHERE destination=?", (destination,)
        ).fetchone()
    if not row:
        raise ResearchError("送信先の登録がありません")
    config = json.loads(row[0])
    url = path.read_text().strip()
    _validate(url, config["team_id"])
    ledger = Outbox(store)
    event = ledger.claim(destination, event_id=event_id)
    if event is None:
        return {"sent": False, "reason": "送信可能なPENDINGなし"}
    payload = message(event)
    if notion_url:
        payload["text"] += "\nNotion: " + notion_url
    body = canonical(payload).encode()
    outcome, detail, delay = post(url, body)
    detail += "; request_sha256=" + digest(body)
    if outcome == "SUCCEEDED":
        result = ledger.acknowledge_webhook(event["event_id"], event["attempt_token"], detail)
    else:
        result = ledger.finish(
            event["event_id"], event["attempt_token"], outcome, detail=detail, retry_after=delay
        )
    return {
        "event_id": event["event_id"],
        "status": result["status"],
        "external_id": result["external_id"],
    }
