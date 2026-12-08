# -*- coding: utf-8 -*-
"""Detect messages that are only an acknowledgement/thanks (close without replying)."""
import re


_ACK_WORDS = ("네", "넵", "넹", "예", "응", "알겠습니다", "알겠어요", "알겠슴다", "알겟습니다", "알았어요", "알았습니다", "확인했습니다", "확인했어요",
              "확인했습니당", "확인요", "확인", "감사합니다", "감사해요", "감사드립니다", "감사합니당", "고맙습니다", "고마워요", "수고하세요",
              "수고하셨습니다", "수고많으세요", "좋은하루보내세요", "좋은하루되세요", "ㅇㅋ", "오케이", "ok", "okay", "그렇게할게요", "그럴게요", "알겠습니다감사합니다")


def is_ack_only(text):
    t = re.sub(r"\s+", "", (text or "").lower())
    if not t or len(t) > 40 or "?" in t or "?" in t:
        return False
    t = re.sub(r"[.!~^ㅎㅋㅠㅜ,♡♥:)(\-]+", "", t)
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]+", "", t)
    if not t:
        return True
    for w in sorted(_ACK_WORDS, key=len, reverse=True):
        t = t.replace(w, "")
    return t == ""
