class ResearchError(ValueError):
    """本人に見せる業務上のエラー。"""

    pass


class HTTPStatusError(ResearchError):
    """受付APIがエラーの状態コードを返した。404 は「まだ登録されていない」として扱える。"""

    def __init__(self, code):
        super().__init__(f"受付APIがHTTP {code}を返しました")
        self.code = code


class SlackError(ResearchError):
    """Slack APIの失敗。APIのエラーコードだけを持つ（トークン・本文は含まない）。"""

    def __init__(self, message, *, code=None, retry_after=0):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
