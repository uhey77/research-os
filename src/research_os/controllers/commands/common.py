"""サブコマンドに共通の部品：ユースケースの取り出し・終了コードの判定。"""

from research_os.controllers.container import build_container

# 長時間の処理（自動実験・Daily・夜間ジョブ）で「完了していない」とみなす状態。
UNFINISHED = {"FAILED", "CANCELLED", "UNKNOWN", "HELD", "FINISH_PENDING", "BLOCKED"}
UNFINISHED_LOCAL = {"FAILED", "CANCELLED", "UNKNOWN", "HELD"}


def use(store, cls):
    """ユースケース・読み取り用リポジトリを、組み立ての場所から取り出す。"""
    return build_container(store).get(cls)


def operation_exit_code(result, sync_of=lambda result: result.get("sync")):
    """未完了は2、ローカルは完了したが外部同期が未完了なら3。"""
    if not isinstance(result, dict):
        return 0
    if result.get("status") in UNFINISHED or result.get("local_outcome") in UNFINISHED_LOCAL:
        return 2
    synchronization = sync_of(result)
    if isinstance(synchronization, dict) and synchronization.get("status") not in {
        "DONE",
        "LOCAL_ONLY",
    }:
        return 3
    return 0


def disable(store, name):
    (store.root / name).unlink(missing_ok=True)
    return {"enabled": False}
