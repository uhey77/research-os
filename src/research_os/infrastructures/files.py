"""ファイルの原子的な書き込み。"""

import os
import tempfile
from pathlib import Path

from research_os.domain.services.file_writer import IFileWriter


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class AtomicFileWriter(IFileWriter):
    def write(self, path, data):
        atomic_write(path, data)
