"""Slackへ投稿する本文の組み立て。"""


def markdown_blocks(text, mention=None):
    """標準のMarkdown（`- `の箇条書き・`**太字**`・見出し）をSlackで描画するブロック。

    markdownブロックはユーザーへのメンションに対応しないため、メンションは先頭の
    mrkdwnのsectionに分けて置く。`text`引数は通知・非対応クライアント向けの代替文になる。
    """
    blocks = []
    if mention:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"<@{mention}>"}})
    blocks.append({"type": "markdown", "text": text})
    return blocks


def split_text(text, limit=3500):
    """Slackの1メッセージに収まる長さへ、段落・行の区切りを優先して分割する。"""
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            head, line = line[:limit], line[limit:]
            if current:
                chunks.append(current)
                current = ""
            chunks.append(head)
        candidate = current + ("\n" if current else "") + line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current or not chunks:
        chunks.append(current)
    return chunks
