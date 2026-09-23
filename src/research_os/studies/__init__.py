"""研究固有の記録種別とCLIコマンド。

新しい研究を追加するときは `studies/<研究名>/` に KINDS（summary.kind→記録種別）と
COMMANDS（StudyCommandの並び）を定義し、下の STUDIES に加える。共通モジュールは
研究名で分岐しない。
"""

from . import dclg

STUDIES = (dclg,)
KINDS = {name: kind for study in STUDIES for name, kind in study.KINDS.items()}
COMMANDS = tuple(command for study in STUDIES for command in study.COMMANDS)
