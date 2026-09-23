"""研究固有の記録種別とCLIコマンド。

研究はproject ID（Cloudflareの受付API・Macの接続設定・Taskと共通）で識別する。
新しい研究を追加するときは `studies/<研究>/` に PROJECT_ID・TITLE・KINDS
（summary.kind→記録種別）・COMMANDS（StudyCommandの並び）を定義し、下に加える。
共通モジュールは研究名で分岐しない。
"""

from . import multilingual_embedding_geometry

STUDIES = {study.PROJECT_ID: study for study in (multilingual_embedding_geometry,)}
KINDS = {name: kind for study in STUDIES.values() for name, kind in study.KINDS.items()}
