"""Immutable execution proposals. Approval and execution stay disabled until OS isolation."""

from pathlib import Path

from research_os.domain.models.clock import now
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.experiment import validate
from research_os.domain.models.validation import canonical, digest, parse_json
from research_os.infrastructures.git.experiment_sources import verify_sources


class Proposals:
    def __init__(self, store):
        self.store = store

    def register(self, path):
        spec = validate(parse_json(Path(path).read_bytes()))
        checks = verify_sources(spec)
        encoded = canonical(spec)
        fingerprint = digest(encoded.encode())
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            key = (spec["project_id"], spec["experiment_id"], spec["revision"])
            old = db.execute(
                "SELECT spec_hash FROM experiment_proposals WHERE project_id=? AND experiment_id=? AND revision=?",
                key,
            ).fetchone()
            if old and old[0] != fingerprint:
                raise ResearchError(
                    "同じ実験ID・revisionの仕様は変更できません。revisionを増やしてください"
                )
            db.execute(
                "INSERT OR IGNORE INTO experiment_proposals VALUES (?,?,?,?,?,?)",
                (*key, fingerprint, encoded, now()),
            )
            db.commit()
        return {
            "created": old is None,
            "spec_hash": fingerprint,
            "status": "READY_FOR_APPROVAL",
            "checks": checks,
            "executable": False,
        }

    def list(self):
        with self.store.connection() as db:
            return [
                dict(row)
                for row in db.execute("SELECT * FROM experiment_proposals ORDER BY created_at")
            ]

    def check(self, project, experiment, revision):
        row = next(
            (
                r
                for r in self.list()
                if (r["project_id"], r["experiment_id"], r["revision"])
                == (project, experiment, revision)
            ),
            None,
        )
        if not row:
            raise ResearchError("指定した実行仕様がありません")
        spec = validate(parse_json(row["spec_json"]))
        if digest(canonical(spec).encode()) != row["spec_hash"]:
            raise ResearchError("保存された実行仕様のハッシュが一致しません")
        checks = verify_sources(spec)
        return {
            "spec_hash": row["spec_hash"],
            "spec": spec,
            "checks": checks,
            "executable": False,
            "status": "BLOCKED",
            "blockers": [
                "本人承認経路とAgentのOS権限分離が未検証",
                "固定作業領域・入力隔離・ネットワーク遮断を行うRunnerが未接続",
            ],
            "planned_runs": len(spec["runs"]),
        }
