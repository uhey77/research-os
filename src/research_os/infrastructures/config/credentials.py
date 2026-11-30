"""認証情報ファイル（トークン・Webhook URL）の読み込みを一箇所に集約する。"""

import errno
import os
import stat

from research_os.domain.models.errors import ResearchError

LIMIT = 4096


def secret_path(store, name):
    """状態ディレクトリ配下の認証情報ファイル。書き込みは `store.atomic_write`（0600）で行う。"""
    return store.root / "secrets" / name


def read_secret(path, *, label, missing=None, limit=LIMIT):
    """本人所有・0600の通常ファイルだけを読み、前後の空白を除いたASCII文字列を返す。

    symlinkは辿らない。ファイルが無いときは `missing`（省略時は既定の文）で失敗する。
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise ResearchError(missing or f"{label}がありません") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ResearchError(f"{label}にsymlinkは使えません") from None
        raise ResearchError(f"{label}を読めません") from exc
    try:
        # fdopenはディレクトリを開けないため、開いたfdのままで種類と権限を確かめる。
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise ResearchError(f"{label}は本人所有・0600の通常ファイルにしてください")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ResearchError(f"{label}が大きすぎます")
    try:
        return data.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise ResearchError(f"{label}の形式が不正です") from exc
