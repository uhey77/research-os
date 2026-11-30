import re
from uuid import UUID

from injector import inject

from research_os.domain.models.errors import ResearchError
from research_os.domain.models.state_store import IStateStore
from research_os.domain.models.unit_of_work import IUnitOfWorkFactory
from research_os.domain.models.validation import canonical, digest
from research_os.domain.services.notion_report import notion_page_url, notion_report_body
from research_os.domain.services.reports import kind_for, supports_sync
from research_os.usecase.delivery.enqueue_delivery import EnqueueDelivery


class ExportToNotion:
    """最新の取り込み記録をNotion向けの送信待ちに登録し、送る内容を作る。送信はしない。"""

    @inject
    def __init__(self, store: IStateStore, uow: IUnitOfWorkFactory, enqueue: EnqueueDelivery):
        self.store = store
        self.uow = uow
        self.enqueue = enqueue

    def execute(self, project_id, experiment_id, destination, data_source_id, research_page_id):
        try:
            data_source_id = str(UUID(data_source_id))
            research_page_id = str(UUID(research_page_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ResearchError(
                "Notionのdata source ID・研究ページIDはUUIDで指定してください"
            ) from exc
        if not re.fullmatch(r"notion:[A-Za-z0-9_-]{1,64}", destination):
            raise ResearchError("Notionの配送先を指定してください")
        record = self.store.latest(project_id, experiment_id)
        if record is None:
            raise ResearchError("指定した取り込み記録がありません")
        self.store.verify(record)
        if not supports_sync(record):
            raise ResearchError("この記録形式の自動同期には対応していません")
        body = notion_report_body(record)
        binding = canonical(
            {
                "service": "notion",
                "data_source_id": data_source_id,
                "research_page_id": research_page_id,
            }
        )
        with self.uow() as uow:
            existing = uow.destination_bindings.find_config(destination)
            if existing and existing != binding:
                raise ResearchError("配送先の別名は別のdata source・研究ページに登録済みです")
            uow.destination_bindings.add(destination, binding)
            uow.commit()
        item = self.enqueue.execute(project_id, experiment_id, destination)
        if item["snapshot_hash"] != record["snapshot_hash"]:
            raise ResearchError("準備中に新しい結果が登録されました。再度出力してください")
        fields = kind_for(record).notion_fields(record)
        executed = record.get("execution") is not None
        planned, valid = fields["planned"], fields["valid"]
        # Research KnowledgeDBの見える項目だけを使う。照合用の値は本文に書く。
        properties = {
            "Title": (
                "【接続テスト・架空データ】Research Agent同期検証"
                if project_id == "research-os-selftest"
                else fields["title"]
            ),
            # Dailyも研究ページの「実験」ビューに並べる。
            "Explanation": "実験",
            "Research": canonical([notion_page_url(research_page_id)]),
            "date:日付:start": kind_for(record).notion_date(record),
            "date:日付:is_datetime": 0,
        }
        content = body + "\n\n"
        if kind_for(record).notion_provenance:
            content += (
                f"検査済み条件：{valid}/{planned}"
                + (
                    "（コマンド終了後の出力検査）。\n"
                    if executed
                    else "（Research OSによる実験の実行完了件数ではありません）。\n"
                )
                + f"元データのハッシュ：{record['snapshot_hash']}\n\n"
            )
        # 区切り線より下は本人が自由に書く欄。自動更新では触れない。
        content += "---\n"
        request = {
            "parent": {"data_source_id": data_source_id},
            "pages": [{"properties": properties, "content": content}],
        }
        return {
            "event_id": item["event_id"],
            "status": item["status"],
            "existing_page_id": item["target_external_id"],
            "request_hash": digest(canonical(request).encode()),
            "request": request,
            "transport": "ローカル送信データ。配送は別の同期処理が担当",
        }
