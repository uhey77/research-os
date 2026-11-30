"""本人に見せる業務上のエラー。"""


class ResearchError(ValueError):
    pass


class HTTPStatusError(ResearchError):
    """受付APIがエラーの状態コードを返した。404 は「まだ登録されていない」として扱える。"""

    def __init__(self, code):
        super().__init__(f"受付APIがHTTP {code}を返しました")
        self.code = code
