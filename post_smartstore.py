# -*- coding: utf-8 -*-
"""Post approved replies to Naver Smartstore inquiries via the Naver Commerce API."""
import json
import os
import re
import sys
import time

import collect_smartstore as ss
import config
import store

MAX_CHARS = getattr(config, "SMARTSTORE_MAX_CHARS", 1000)


def request_for(row, text):
    oj = row.get("order_json") or {}
    if oj.get("kind") == "qna":
        return "PUT", f"/v1/contents/qnas/{int(oj['question_id'])}", {"commentContent": text}
    if oj.get("kind") == "inq":
        return "POST", f"/v1/pay-merchant/inquiries/{int(oj['inquiry_no'])}/answer", {"answerComment": text}
    raise ValueError("스마트스토어 문의 종류를 모름")


def post(row, dry_run=True, text=None):
    text = (text if text is not None else (row.get("final_text") or row.get("draft") or "")).strip()
    if not text:
        raise ValueError("보낼 답장이 비어 있음")
    if len(text) > MAX_CHARS:
        raise ValueError(f"스마트스토어 답장 {len(text)}자 > {MAX_CHARS}자")
    method, path, body = request_for(row, text)
    live = (not dry_run) and config.POST_ENABLED and "smartstore" in getattr(config, "POST_CHANNELS", set())
    if not live:
        name = "smartstore_" + re.sub(r"[^0-9A-Za-z_-]", "_", row["id"]) + ".json"
        fd = os.open(os.path.join(config.DRY_DIR, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "dry_run": True, "method": method, "path": path, "body": body},
                      f, ensure_ascii=False, indent=1)
        return {"dry_run": True, "method": method, "path": path, "chars": len(text), "file": name}
    if ss.is_answered(row):
        raise RuntimeError("ALREADY: 이미 답변된 문의 — 등록 안 함")
    status, _ = ss.call(method, path, body=body)
    time.sleep(2)
    ok = ss.is_answered(row)
    if not ok:
        raise RuntimeError(f"등록 요청 {status} 뒤 재조회에서 답변 확인 안 됨 — 스마트스토어에서 직접 확인(자동 재시도 안 함)")
    return {"dry_run": False, "status": status, "verified": True}


if __name__ == "__main__":
    ids = [a for a in sys.argv[1:] if a.startswith("smartstore:")]
    if not ids:
        print(__doc__)
        sys.exit(0)
    con = store.connect()
    for i in ids:
        r = store.get(con, i)
        if not r:
            print(i, "없음")
            continue
        print(i, json.dumps(post(r, dry_run=True, text=r.get("final_text") or r.get("draft") or "(dry 시험 본문)"), ensure_ascii=False))
