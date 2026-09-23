"""研究固有のCLIコマンドの定義。"""

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StudyCommand:
    name: str
    help: str
    add_arguments: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace], Any]
    # Trueのとき run は (spec, summary, blobs, snapshot) を返し、
    # 保存・登録直後の同期・終了コードの判定は import-results と同じ処理に任せる。
    imports_result: bool = False
