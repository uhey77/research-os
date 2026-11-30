from typing import Any

from pydantic import BaseModel, ConfigDict

from research_os.domain.models.delivery.rules import require_text
from research_os.domain.models.delivery.status import (
    OUTCOMES,
    RESOLUTIONS,
    SUPERSEDABLE,
    DeliveryStatus,
)
from research_os.domain.models.errors import ResearchError
from research_os.domain.models.validation import canonical


class DeliveryAttempt(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    token: str
    event_id: str
    started_at: str
    finished_at: str | None = None
    outcome: str | None = None
    detail: str | None = None

    def close(self, *, outcome, detail, now):
        self.outcome = outcome
        self.finished_at = now
        self.detail = detail

    def to_dict(self):
        return {
            "token": self.token,
            "event_id": self.event_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "outcome": self.outcome,
            "detail": self.detail,
        }


class Delivery(BaseModel):
    """配送の集約。1件の送信待ちと、その送信試行の履歴。

    期限切れの送信試行は再送の許可にならない。旧送信処理を止め、送信先と照合してから閉じる。
    """

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    event_id: str
    destination: str
    project_id: str
    experiment_id: str
    revision: int
    snapshot_hash: str
    payload: dict[str, Any]
    status: DeliveryStatus
    attempts: int = 0
    external_id: str | None = None
    attempt_token: str | None = None
    lease_until: str | None = None
    available_at: str
    created_at: str
    updated_at: str
    # 送信試行の履歴（開始順）。
    history: list[DeliveryAttempt] = []

    @classmethod
    def enqueue(cls, *, event_id, destination, project_id, experiment_id, record, payload, now):
        return cls(
            event_id=event_id,
            destination=destination,
            project_id=project_id,
            experiment_id=experiment_id,
            revision=record["spec"]["revision"],
            snapshot_hash=record["snapshot_hash"],
            payload=payload,
            status=DeliveryStatus.PENDING,
            available_at=now,
            created_at=now,
            updated_at=now,
        )

    @property
    def key(self) -> tuple[str, str, str]:
        """同じ送信先・実験。この単位で1件ずつ送る。"""
        return (self.destination, self.project_id, self.experiment_id)

    def _current_attempt(self):
        return next((a for a in self.history if a.token == self.attempt_token), None)

    def supersede(self, now):
        self.status = DeliveryStatus.SUPERSEDED
        self.updated_at = now

    def is_stale(self, latest_revision):
        """未送信のまま、より新しい版が取り込まれている。"""
        return (
            self.status in SUPERSEDABLE
            and latest_revision is not None
            and latest_revision > self.revision
        )

    def claimable(self, *, now, event_id=None):
        return (
            self.status == DeliveryStatus.PENDING
            and self.available_at <= now
            and (event_id is None or self.event_id == event_id)
        )

    def start_attempt(self, *, token, lease_until, now):
        self.status = DeliveryStatus.IN_FLIGHT
        self.attempts += 1
        self.attempt_token = token
        self.lease_until = lease_until
        self.updated_at = now
        self.history = [
            *self.history,
            DeliveryAttempt(token=token, event_id=self.event_id, started_at=now),
        ]

    def lease_expired(self, now):
        return (
            self.status == DeliveryStatus.IN_FLIGHT
            and self.lease_until is not None
            and self.lease_until <= now
        )

    def expire_lease(self, now):
        self.status = DeliveryStatus.UNKNOWN
        self.updated_at = now
        attempt = self._current_attempt()
        if attempt is not None:
            attempt.close(
                outcome="UNKNOWN", detail="配送中断または期限切れ。送信先で照合が必要", now=now
            )

    def _require_current(self, token, message):
        if self.status != DeliveryStatus.IN_FLIGHT or self.attempt_token != token:
            raise ResearchError(message)

    @staticmethod
    def check_outcome(outcome):
        if outcome not in OUTCOMES:
            raise ResearchError("不正な配送結果です")

    def finish(self, *, token, outcome, external_id, detail, available_at, now, target_external_id):
        """送信処理が結果を報告する。成功したら外部ID（送信先の対応付け）を返す。"""
        self.check_outcome(outcome)
        self._require_current(token, "現在の配送試行と一致しません。照合してください")
        return self._close(outcome, external_id, detail, available_at, now, target_external_id)

    def acknowledge_webhook(self, *, token, detail, now):
        """SlackのWebhookはHTTPの受理だけを返し、メッセージIDを返さない。"""
        if not self.destination.startswith("slack:"):
            raise ResearchError("現在のSlack配送試行と一致しません")
        self._require_current(token, "現在のSlack配送試行と一致しません")
        self.status = DeliveryStatus.SUCCEEDED
        self.lease_until = None
        self.updated_at = now
        attempt = self._current_attempt()
        if attempt is not None:
            attempt.close(
                outcome="SUCCEEDED",
                detail=canonical(
                    {"note": detail, "receipt_type": "slack_webhook_ack", "external_id": None}
                ),
                now=now,
            )

    def retry(self, *, latest_revision, now):
        if self.status != DeliveryStatus.FAILED:
            raise ResearchError("再試行できるのは未配送が確認されたFAILEDだけです")
        stale = latest_revision > self.revision
        self.status = DeliveryStatus.SUPERSEDED if stale else DeliveryStatus.PENDING
        self.updated_at = now

    @staticmethod
    def check_resolution(outcome, note):
        require_text(note, "照合の根拠（旧送信処理の停止確認を含む）")
        if outcome not in RESOLUTIONS:
            raise ResearchError("照合結果はSUCCEEDEDまたはFAILEDを指定してください")

    def resolve(self, *, outcome, note, external_id, now, target_external_id):
        """本人が、旧送信処理の停止と送信先での照合を済ませて結果を確定する。"""
        if self.status != DeliveryStatus.UNKNOWN:
            raise ResearchError("照合できるのはUNKNOWNだけです")
        # 元の不明な結果も、照合の記録と一緒に残す
        detail = canonical({"previous": self.history[-1].to_dict(), "reconciliation": note})
        return self._close(outcome, external_id, detail, self.available_at, now, target_external_id)

    def _close(self, outcome, external_id, detail, available_at, now, target_external_id):
        if outcome == DeliveryStatus.SUCCEEDED:
            require_text(external_id, "確認済みの外部ID")
            # Notionは実験ごとに1ページ。SlackのIDはメッセージごとに異なる
            if (
                self.destination.startswith("notion:")
                and target_external_id
                and target_external_id != external_id
            ):
                raise ResearchError("既存のNotionページIDと一致しません")
        succeeded = outcome == DeliveryStatus.SUCCEEDED
        self.status = outcome
        self.lease_until = None
        self.available_at = available_at
        self.updated_at = now
        self.external_id = external_id if succeeded else None
        attempt = self._current_attempt()
        if attempt is not None:
            attempt.close(
                outcome=str(outcome),
                detail=canonical({"note": detail, "external_id": external_id}),
                now=now,
            )
        return external_id if succeeded else None
