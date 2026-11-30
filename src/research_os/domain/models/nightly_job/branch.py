"""夜間ジョブが研究リポジトリに作るブランチ・レポート・commitの決まり。"""

# 夜間Codexが実験仕様のcode_commitに書く目印。実装をcommitした後、ランナーが実際のcommitへ置き換える。
NIGHTLY_HEAD = "NIGHTLY_HEAD"

# 実装レポートHTMLの写し。研究リポジトリを元のブランチへ戻した後も朝の報告で添付できるようにする。
REPORT_COPY = "report.html"


def branch_name(job_id):
    """夜間ジョブが研究リポジトリに作るブランチ名。朝のPRのheadにもなる。"""
    return f"research-os/{job_id}"


def report_path(job_id):
    """夜間Codexが作る実装レポートHTMLの、研究リポジトリ内の相対パス。"""
    return f"experiments/reports/nightly/{job_id}.html"


def commit_message(spec, stage="実装"):
    return f"nightly: {spec['task_id']} rev {spec['task_revision']}の{stage}（{spec['job_id']}）"
