import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """リダイレクトに従わない。認証情報を別の宛先へ転送しないため。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def opener(*, ignore_proxy_environment=False):
    """リダイレクトに従わないopenerを返す。必要なら環境変数のproxyも無視する。"""
    handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
    if ignore_proxy_environment:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)
