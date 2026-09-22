CREATE TABLE jobs (
  job_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  scheduled_date TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind = 'nightly'),
  task_id TEXT NOT NULL,
  task_revision INTEGER NOT NULL CHECK(task_revision > 0),
  spec_json TEXT NOT NULL,
  not_before INTEGER NOT NULL,
  deadline INTEGER NOT NULL CHECK(deadline > not_before),
  status TEXT NOT NULL CHECK(status IN ('PENDING','CLAIMED','RUNNING','REPORT_PENDING','COMPLETED','FAILED','CANCELLED','HELD','UNKNOWN')),
  claim_id TEXT UNIQUE,
  owner TEXT,
  attempt_hash TEXT,
  lease_until INTEGER,
  cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK(cancel_requested IN (0,1)),
  completion_json TEXT,
  resolution_note TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  UNIQUE(project_id, scheduled_date, kind)
);
CREATE INDEX jobs_active ON jobs(status, lease_until);
CREATE INDEX jobs_queue ON jobs(project_id, not_before, job_id);
CREATE TABLE job_revisions (
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  task_revision INTEGER NOT NULL,
  spec_json TEXT NOT NULL,
  recorded_at INTEGER NOT NULL,
  PRIMARY KEY(job_id, task_revision)
);
CREATE TABLE job_events (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL REFERENCES jobs(job_id),
  status TEXT NOT NULL,
  task_revision INTEGER NOT NULL,
  cancel_requested INTEGER NOT NULL,
  observed_at INTEGER NOT NULL
);
CREATE TRIGGER job_created AFTER INSERT ON jobs BEGIN
  INSERT INTO job_revisions VALUES (NEW.job_id, NEW.task_revision, NEW.spec_json, NEW.updated_at);
  INSERT INTO job_events(job_id,status,task_revision,cancel_requested,observed_at)
  VALUES (NEW.job_id,NEW.status,NEW.task_revision,NEW.cancel_requested,NEW.updated_at);
END;
CREATE TRIGGER job_changed AFTER UPDATE ON jobs
WHEN OLD.status <> NEW.status OR OLD.task_revision <> NEW.task_revision OR OLD.cancel_requested <> NEW.cancel_requested
BEGIN
  INSERT INTO job_events(job_id,status,task_revision,cancel_requested,observed_at)
  VALUES (NEW.job_id,NEW.status,NEW.task_revision,NEW.cancel_requested,NEW.updated_at);
END;
CREATE TRIGGER job_revised AFTER UPDATE OF task_revision ON jobs
WHEN OLD.task_revision <> NEW.task_revision
BEGIN
  INSERT INTO job_revisions VALUES (NEW.job_id,NEW.task_revision,NEW.spec_json,NEW.updated_at);
END;
