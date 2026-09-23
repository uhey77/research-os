"""Single-job intake adapter. Durable start intent is never replayed as execution."""

import fcntl
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from . import codex_runner, task_refs
from .nightly_jobs import NightlyJobs, timestamp
from .store import atomic_write, now
from .validation import ResearchError, canonical, digest, identifier, parse_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_bridge (
 job_id TEXT PRIMARY KEY, base_url TEXT NOT NULL, spec_json TEXT NOT NULL,
 claim_id TEXT NOT NULL, attempt_token TEXT, phase TEXT NOT NULL,
 receipt_json TEXT, evidence_json TEXT, detail TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
);
"""


def configuration(path):
    value = parse_json(Path(path).read_bytes())
    if not isinstance(value, dict) or set(value) != {"base_url", "mac_id", "projects"}:
        raise ResearchError("接続設定はbase_url・mac_id・projectsを指定してください")
    base = value["base_url"]
    if not isinstance(base, str):
        raise ResearchError("base_urlが不正です")
    url = urllib.parse.urlsplit(base)
    if (
        url.username
        or url.password
        or url.query
        or url.fragment
        or url.path not in {"", "/"}
        or not url.hostname
        or (
            url.scheme != "https"
            and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"})
        )
    ):
        raise ResearchError("接続先はHTTPS origin、ローカル検証のみloopback HTTPです")
    value["base_url"] = base.rstrip("/")
    identifier(value["mac_id"], "mac_id")
    if not isinstance(value["projects"], dict) or not value["projects"]:
        raise ResearchError("許可projectとローカルrepository・code_commitが必要です")
    for project, local in value["projects"].items():
        identifier(project, "project_id")
        if not isinstance(local, dict) or set(local) != {"repository", "code_commit"}:
            raise ResearchError("projectにはrepositoryとcode_commitだけを指定してください")
    return value


class HTTPStatusError(ResearchError):
    def __init__(self, code):
        super().__init__(f"受付APIがHTTP {code}を返しました")
        self.code = code


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, base_url, token, *, token_name="RESEARCH_OS_MAC_TOKEN"):
        if (
            not isinstance(token, str)
            or len(token) < 32
            or not token.isascii()
            or any(c.isspace() for c in token)
        ):
            raise ResearchError(f"{token_name}に32文字以上の秘密値を設定してください")
        self.base_url = base_url
        self.token = token
        # No redirects or environment proxy: do not forward authentication elsewhere.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, path, payload=None):
        req = urllib.request.Request(
            self.base_url + "/v1/" + path,
            data=None if payload is None else canonical(payload).encode(),
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "User-Agent": "ResearchOS/0.1",
            },
        )
        try:
            with self.opener.open(req, timeout=5) as response:
                raw = response.read(128 * 1024 + 1)
                if len(raw) > 128 * 1024:
                    raise ResearchError("受付API応答が上限を超えました")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ResearchError("受付API応答が不正です")
                return result
        except urllib.error.HTTPError as exc:
            exc.close()
            raise HTTPStatusError(exc.code) from None
        except (OSError, ValueError, urllib.error.URLError) as exc:
            # Never echo URLs, bearer tokens, remote bodies or exception details.
            raise ResearchError("受付APIの通信・認証・状態確認に失敗しました") from exc


class Journal:
    def __init__(self, store):
        self.store = store
        with store.connection() as db:
            db.executescript(SCHEMA)
        (store.root / "state.sqlite3").chmod(0o600)

    def get(self, job_id):
        with self.store.connection() as db:
            row = db.execute("SELECT * FROM cloud_bridge WHERE job_id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def reserve(self, job_id, base_url, spec):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM cloud_bridge WHERE phase<>'ACK'").fetchone():
                raise ResearchError("未照合または未送信のクラウド接続ジョブがあります")
            db.execute(
                "INSERT INTO cloud_bridge(job_id,base_url,spec_json,claim_id,phase,updated_at) "
                "VALUES (?,?,?,?,'RESERVED',?)",
                (job_id, base_url, canonical(spec), str(uuid4()), now()),
            )
            db.commit()

    def save(self, job_id, phase, *, token=None, receipt=None, evidence=None, detail=""):
        with self.store.connection() as db:
            db.execute(
                "UPDATE cloud_bridge SET phase=?,attempt_token=COALESCE(?,attempt_token),"
                "receipt_json=COALESCE(?,receipt_json),evidence_json=COALESCE(?,evidence_json),"
                "detail=?,updated_at=? WHERE job_id=?",
                (
                    phase,
                    token,
                    canonical(receipt) if receipt else None,
                    canonical(evidence) if evidence else None,
                    detail,
                    now(),
                    job_id,
                ),
            )
            db.commit()

    def public(self, job_id):
        row = self.get(job_id)
        if row is None:
            raise ResearchError("接続台帳にジョブがありません")
        return {
            "job_id": job_id,
            "status": row["phase"],
            "detail": row["detail"],
            "local_outcome": json.loads(row["receipt_json"])["outcome"]
            if row["receipt_json"]
            else None,
        }


@contextmanager
def exclusive(store):
    store.root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (store.root / "cloud-bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ResearchError("別のクラウド接続処理が動作中です") from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def check_remote(response, spec, config, *, status=None, token_required=False):
    job = response.get("job")
    cloud_spec = task_refs.reference(spec)
    if (
        not isinstance(job, dict)
        or job.get("spec") != cloud_spec
        or job.get("owner") != config["mac_id"]
        or job.get("cancel_requested") is not False
        or (status is not None and job.get("status") != status)
        or type(job.get("lease_until")) not in {int, float}
        or job["lease_until"] <= time.time() * 1000 + 5000
    ):
        raise ResearchError("受付APIのTask・所有者・取消・有効期限を照合できません")
    if token_required:
        token = response.get("attempt_token")
        if (
            not isinstance(token, str)
            or len(token) != 64
            or any(c not in "0123456789abcdef" for c in token)
        ):
            raise ResearchError("受付APIの試行トークンが不正です")
    return job


class Monitor:
    """Keep the cloud lease while clone/preflight/report block the main thread."""

    def __init__(self, client, job_id, token, spec, config):
        self.client, self.job_id, self.token = client, job_id, token
        self.spec, self.config = spec, config
        self.stopped, self.failed = threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.valid_until = 0.0
        self.wall_valid_until = 0.0

    def beat(self):
        sent = time.monotonic()
        response = self.client.request(
            f"jobs/{self.job_id}/heartbeat",
            {
                "attempt_token": self.token,
                "phase": "RUNNING",
            },
        )
        job = check_remote(response, self.spec, self.config, status="RUNNING")
        if response.get("stop_requested") is not False:
            raise ResearchError("取消要求または応答不正")
        self.wall_valid_until = job["lease_until"] / 1000 - 5
        self.valid_until = min(
            sent + 45, time.monotonic() + (job["lease_until"] / 1000 - time.time()) - 5
        )

    def _loop(self):
        while not self.stopped.wait(10):
            try:
                self.beat()
            except Exception:
                self.failed.set()
                return

    def cancelled(self):
        return (
            self.failed.is_set()
            or time.monotonic() >= self.valid_until
            or time.time() >= self.wall_valid_until
        )

    def start(self):
        self.beat()
        self.thread.start()

    def close(self):
        self.stopped.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=7)
        if self.thread.is_alive():
            self.failed.set()


def quarantine(jobs, job_id):
    # No process restart. A local pending import must not escape through nightly run.
    with jobs.store.connection() as db:
        db.execute(
            "UPDATE nightly_jobs SET status='UNKNOWN',detail=?,updated_at=? "
            "WHERE job_id=? AND status IN ('PENDING','CLAIMED','RUNNING','REPORT_PENDING')",
            ("クラウド接続中断。元のプロセスと両台帳を照合してください", now(), job_id),
        )
        db.commit()


def deliver(client, journal, row):
    receipt = json.loads(row["receipt_json"])
    evidence = row["evidence_json"]
    if not evidence or digest(evidence.encode()) != receipt["evidence_sha256"]:
        raise ResearchError("保存済み完了証拠のハッシュが一致しません")
    try:
        response = client.request(
            f"jobs/{row['job_id']}/finish",
            {
                "attempt_token": row["attempt_token"],
                "report": receipt,
            },
        )
        job = response.get("job", {})
        cloud_spec = task_refs.reference(json.loads(row["spec_json"]))
        if (
            response.get("recorded") is not True
            or job.get("completion") != receipt
            or job.get("spec") != cloud_spec
            or job.get("status") != receipt["outcome"]
        ):
            raise ResearchError("完了受領を照合できません")
    except ResearchError:
        return journal.public(row["job_id"])
    journal.save(
        row["job_id"],
        "UNKNOWN" if receipt["outcome"] == "UNKNOWN" else "ACK",
        detail="完了受領済み"
        if receipt["outcome"] != "UNKNOWN"
        else "クラウド・Mac両方の手動照合が必要",
    )
    return journal.public(row["job_id"])


def publish_daily(store, result):
    """完了受領後にDailyをNotion・Slackへ配送する。失敗してもジョブ結果は変えない。"""
    if result.get("status") != "ACK":
        return result
    job_id = result["job_id"]
    try:
        job = NightlyJobs(store).get(job_id)
        if "daily" not in job["result"]:
            sync = {"status": "NO_DAILY"}
        else:
            # outboxが送信済みを記録するため、再呼出しでも二重投稿しない。
            published = codex_runner.report(store, job_id, publish=True)
            sync = published["result"]["daily"]["sync"]
    except Exception as exc:  # 配送の失敗は朝のnightly report --publishで再送する
        sync = {"status": "ERROR", "detail": str(exc)[:300]}
    return {**result, "daily_sync": sync}


def run(
    store,
    job_id,
    config_path,
    *,
    executable="codex",
    subscription_only_confirmed=False,
    run_experiments=False,
    publish=False,
    client=None,
    expected_spec=None,
):
    result = _run(
        store,
        job_id,
        config_path,
        executable=executable,
        subscription_only_confirmed=subscription_only_confirmed,
        run_experiments=run_experiments,
        client=client,
        expected_spec=expected_spec,
    )
    return publish_daily(store, result) if publish else result


def _run(
    store,
    job_id,
    config_path,
    *,
    executable="codex",
    subscription_only_confirmed=False,
    run_experiments=False,
    client=None,
    expected_spec=None,
):
    identifier(job_id, "job_id")
    config = configuration(config_path)
    client = client or Client(config["base_url"], os.environ.get("RESEARCH_OS_MAC_TOKEN"))
    with exclusive(store):
        journal, jobs = Journal(store), NightlyJobs(store)
        previous = journal.get(job_id)
        if previous:
            if previous["base_url"] != config["base_url"]:
                raise ResearchError("保存済み接続先と設定が異なります")
            if previous["phase"] == "FINISH_PENDING":
                return deliver(client, journal, previous)
            if previous["phase"] != "ACK":
                quarantine(jobs, job_id)
                journal.save(
                    job_id,
                    "UNKNOWN",
                    detail="開始意図を再実行しません。元プロセスと両台帳の照合が必要",
                )
            return journal.public(job_id)
        if not subscription_only_confirmed:
            raise ResearchError("--subscription-only-confirmedが必要です")
        remote = client.request(f"jobs/{job_id}").get("job", {})
        cloud_spec = remote.get("spec", {})
        if not isinstance(cloud_spec, dict):
            raise ResearchError("Taskの形式が不正です")
        if expected_spec is not None and cloud_spec != expected_spec:
            raise ResearchError("一覧取得後にTaskが変更されました。次回の取得で再確認します")
        spec = task_refs.materialize(cloud_spec, config)
        if (
            spec["job_id"] != job_id
            or remote.get("status") != "PENDING"
            or remote.get("cancel_requested") is not False
            or not timestamp(spec["not_before"]) <= time.time() < timestamp(spec["deadline"])
        ):
            raise ResearchError("開始可能なTaskではありません")
        if any(j["job_id"] == job_id for j in jobs.list()):
            raise ResearchError("同名のローカルジョブがあります。自動で紐付けません")
        journal.reserve(job_id, config["base_url"], spec)
        monitor = None
        try:
            path = store.root / "nightly" / job_id / "cloud-spec.json"
            atomic_write(path, canonical(spec).encode())
            jobs.register(path)
            local_job = jobs.claim(job_id, cloud_reserved=True)
            if local_job["status"] != "CLAIMED":
                raise ResearchError("ローカル取得に失敗しました")
            row = journal.get(job_id)
            claimed = client.request(
                f"jobs/{job_id}/claim",
                {
                    "claim_id": row["claim_id"],
                    "task_revision": spec["task_revision"],
                },
            )
            check_remote(claimed, spec, config, status="CLAIMED", token_required=True)
            token = claimed["attempt_token"]
            journal.save(job_id, "START_INTENT", token=token)
            started = client.request(
                f"jobs/{job_id}/start",
                {
                    "attempt_token": token,
                    "task_revision": spec["task_revision"],
                },
            )
            check_remote(started, spec, config, status="RUNNING")
            if started.get("execution_authorized") is not True:
                raise ResearchError("開始許可を受領できません")
            journal.save(job_id, "RUNNING")
            monitor = Monitor(client, job_id, token, spec, config)
            monitor.start()
            result = codex_runner.run(
                store,
                job_id,
                executable=executable,
                subscription_only_confirmed=True,
                run_experiments=run_experiments,
                claimed_token=local_job["attempt_token"],
                cancelled=monitor.cancelled,
            )
            if not monitor.cancelled() and result["status"] != "UNKNOWN":
                result = codex_runner.report(store, job_id)
            monitor.close()
            if monitor.cancelled():
                quarantine(jobs, job_id)
                outcome = "UNKNOWN"
            else:
                outcome = result["status"]
            if outcome not in {"COMPLETED", "FAILED", "CANCELLED", "HELD", "UNKNOWN"}:
                outcome = "UNKNOWN"
            evidence = jobs.get(job_id)
            receipt = {
                "report_id": str(uuid4()),
                "outcome": outcome,
                "local_attempt_id": local_job["attempt_token"],
                "evidence_sha256": digest(canonical(evidence).encode()),
                "note": "Local evidence recorded; no external publication",
            }
            journal.save(
                job_id,
                "FINISH_PENDING",
                receipt=receipt,
                evidence=evidence,
                detail="保存済みの完了報告のみ再送可能",
            )
            return deliver(client, journal, journal.get(job_id))
        except BaseException as exc:
            if monitor:
                monitor.close()
            quarantine(jobs, job_id)
            journal.save(job_id, "UNKNOWN", detail="通信・状態不一致または中断。自動再実行なし")
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            return journal.public(job_id)


def resolve(store, job_id, config_path, note, *, client=None):
    """Operator has stopped old processes and resolved both ledgers; never requeue."""
    identifier(job_id, "job_id")
    if not isinstance(note, str) or not note.strip() or len(note) > 1000:
        raise ResearchError("停止・照合結果を1〜1000文字のnoteで記録してください")
    config = configuration(config_path)
    client = client or Client(config["base_url"], os.environ.get("RESEARCH_OS_MAC_TOKEN"))
    with exclusive(store):
        journal = Journal(store)
        row = journal.get(job_id)
        if not row or row["base_url"] != config["base_url"] or row["phase"] == "ACK":
            raise ResearchError("照合対象の接続記録がありません")
        local = next((j for j in NightlyJobs(store).list() if j["job_id"] == job_id), None)
        if local is not None and local["status"] not in {
            "COMPLETED",
            "FAILED",
            "CANCELLED",
            "HELD",
        }:
            raise ResearchError(
                "先に元プロセスを停止・照合し、ローカルUNKNOWNをresolveしてください"
            )
        remote = client.request(f"jobs/{job_id}").get("job", {})
        cloud_spec = task_refs.reference(json.loads(row["spec_json"]))
        if remote.get("spec") != cloud_spec or remote.get("status") not in {
            "FAILED",
            "CANCELLED",
            "HELD",
        }:
            raise ResearchError("先に受付側の取消・UNKNOWN確定とTaskの照合が必要です")
        journal.save(job_id, "ACK", detail="手動で停止・両台帳を照合: " + note)
        return journal.public(job_id)
