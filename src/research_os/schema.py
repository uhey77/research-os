"""SQLiteの全テーブル定義。Store.connection が接続のたびに適用する。"""

# 取り込み・自動実験・Dailyの記録（store）
HISTORICAL_IMPORTS = """
CREATE TABLE IF NOT EXISTS historical_imports (
 project_id TEXT NOT NULL, experiment_id TEXT NOT NULL, revision INTEGER NOT NULL,
 snapshot_hash TEXT NOT NULL, imported_at TEXT NOT NULL, record_json TEXT NOT NULL,
 PRIMARY KEY (project_id, experiment_id, revision));
"""

# 配送台帳（outbox）
DELIVERIES = """
CREATE TABLE IF NOT EXISTS destination_bindings (
    destination TEXT PRIMARY KEY,
    config_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    event_id TEXT PRIMARY KEY,
    destination TEXT NOT NULL,
    project_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    snapshot_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN
        ('PENDING','IN_FLIGHT','SUCCEEDED','FAILED','UNKNOWN','SUPERSEDED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    external_id TEXT,
    attempt_token TEXT,
    lease_until TEXT,
    available_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(destination, project_id, experiment_id, revision),
    FOREIGN KEY(project_id, experiment_id, revision)
        REFERENCES historical_imports(project_id, experiment_id, revision)
);
CREATE TABLE IF NOT EXISTS delivery_attempts (
    token TEXT PRIMARY KEY,
    event_id TEXT NOT NULL REFERENCES outbox(event_id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS external_objects (
    destination TEXT NOT NULL,
    project_id TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(destination, project_id, experiment_id)
);
"""

# 隔離実行の試行（runner）
EXECUTIONS = """
CREATE TABLE IF NOT EXISTS execution_attempts (
 attempt_id TEXT PRIMARY KEY, spec_hash TEXT NOT NULL, run_key TEXT NOT NULL,
 status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
 exit_code INTEGER, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id TEXT NOT NULL,
 observed_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL
);
"""

# 実行候補（experiments）
PROPOSALS = """
CREATE TABLE IF NOT EXISTS experiment_proposals (
 project_id TEXT NOT NULL, experiment_id TEXT NOT NULL, revision INTEGER NOT NULL,
 spec_hash TEXT NOT NULL, spec_json TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(project_id, experiment_id, revision)
);
"""

# 自動実験の時間予約（autonomy）
RESERVATIONS = """
CREATE TABLE IF NOT EXISTS autonomy_reservations (
 spec_hash TEXT PRIMARY KEY, day TEXT NOT NULL, seconds INTEGER NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL
);
"""

# 夜間ジョブ（nightly_jobs）
NIGHTLY_JOBS = """
CREATE TABLE IF NOT EXISTS nightly_jobs (
 job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, scheduled_date TEXT NOT NULL,
 kind TEXT NOT NULL, spec_json TEXT NOT NULL, status TEXT NOT NULL,
 attempt_token TEXT, lease_until REAL, cancel_requested INTEGER NOT NULL DEFAULT 0,
 detail TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(project_id, scheduled_date, kind)
);
CREATE TABLE IF NOT EXISTS nightly_events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL,
 observed_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL
);
"""

# 受付APIとの接続台帳（cloud_bridge）
CLOUD_BRIDGE = """
CREATE TABLE IF NOT EXISTS cloud_bridge (
 job_id TEXT PRIMARY KEY, base_url TEXT NOT NULL, spec_json TEXT NOT NULL,
 claim_id TEXT NOT NULL, attempt_token TEXT, phase TEXT NOT NULL,
 receipt_json TEXT, evidence_json TEXT, detail TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
);
"""

# Slack上のDaily（slack_daily）：受信した本人の投稿、会話履歴、Task案、朝の報告。
# 研究ごとにチャンネルを分ける。受信箱はチャンネル、朝の報告はprojectで区別する。
SLACK_DAILY = """
CREATE TABLE IF NOT EXISTS slack_inbox (
 ts TEXT PRIMARY KEY, thread_ts TEXT NOT NULL, user_id TEXT NOT NULL, text TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('PENDING','DONE','FAILED')),
 detail TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 channel_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS slack_messages (
 ts TEXT PRIMARY KEY, thread_ts TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant')),
 text TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slack_proposals (
 proposal_id INTEGER PRIMARY KEY AUTOINCREMENT, thread_ts TEXT NOT NULL, body_json TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('PROPOSED','SUPERSEDED','PUSHED','REGISTERED')),
 task_id TEXT, task_revision INTEGER, commit_sha TEXT, job_id TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slack_morning_reports (
 project_id TEXT NOT NULL, day TEXT NOT NULL, ts TEXT NOT NULL, job_id TEXT,
 created_at TEXT NOT NULL, PRIMARY KEY (project_id, day)
);
CREATE TABLE IF NOT EXISTS slack_pull_requests (
 job_id TEXT PRIMARY KEY, branch TEXT NOT NULL, commit_sha TEXT NOT NULL, url TEXT NOT NULL,
 created_at TEXT NOT NULL
);
"""

ALL = (
    HISTORICAL_IMPORTS,
    DELIVERIES,
    EXECUTIONS,
    PROPOSALS,
    RESERVATIONS,
    NIGHTLY_JOBS,
    CLOUD_BRIDGE,
    SLACK_DAILY,
)


def apply(db):
    """全テーブルを作成し、既存の状態DBを現在の定義へ移行する。"""
    db.executescript("".join(ALL))
    _migrate(db)


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _migrate(db):
    """Slack Dailyが1研究・1チャンネルだった頃の状態DBを、研究ごとに区別できる形へ移す。

    旧い行のチャンネル・projectは空文字にする。空文字の行は、Slack Dailyの起動時に
    設定の先頭の研究のものとして引き継ぐ（`slack_daily.adopt_legacy`）。
    """
    if "channel_id" in _columns(db, "slack_inbox") and "project_id" in _columns(
        db, "slack_morning_reports"
    ):
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        # 別のプロセスが先に移行した場合に備え、ロックを取ってから確かめ直す。
        if "channel_id" not in _columns(db, "slack_inbox"):
            db.execute("ALTER TABLE slack_inbox ADD COLUMN channel_id TEXT NOT NULL DEFAULT ''")
        if "project_id" not in _columns(db, "slack_morning_reports"):
            db.execute("ALTER TABLE slack_morning_reports RENAME TO slack_morning_reports_legacy")
            db.execute(
                "CREATE TABLE slack_morning_reports ("
                " project_id TEXT NOT NULL, day TEXT NOT NULL, ts TEXT NOT NULL, job_id TEXT,"
                " created_at TEXT NOT NULL, PRIMARY KEY (project_id, day))"
            )
            # 夜間ジョブが分かる行は、そのジョブのprojectに割り当てる。
            db.execute(
                "INSERT INTO slack_morning_reports "
                "SELECT COALESCE((SELECT project_id FROM nightly_jobs n WHERE n.job_id=r.job_id),''),"
                " r.day, r.ts, r.job_id, r.created_at FROM slack_morning_reports_legacy r"
            )
            db.execute("DROP TABLE slack_morning_reports_legacy")
        db.commit()
    except BaseException:
        db.rollback()
        raise
