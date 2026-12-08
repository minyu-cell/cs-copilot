# -*- coding: utf-8 -*-
"""Post approved replies to the second Coupang seller account via the Coupang Open API."""
import json
import os
import re
import time

import collect_coupang2 as ca
import config

MAX_CHARS = getattr(config, "COUPANG_MAX_CHARS", 2000)
REPLY_BY = getattr(config, "COUPANG2_WING_ID", "your-wing-id")


def request_for(row, text):
    oj = row.get("order_json") or {}
    v = ca.cp_api.VENDOR
    iid = int(oj["inquiry_id"])
    if oj.get("kind") == "inq":
        return f"/v2/providers/openapi/apis/api/v4/vendors/{v}/onlineInquiries/{iid}/replies", \
            {"content": text, "vendorId": v, "replyBy": REPLY_BY}
    if oj.get("kind") == "cc":
        if not oj.get("parent_answer_id"):
            raise ValueError("고객센터 문의에 이어 달 답변 id(parentAnswerId)가 없음 — Wing에서 직접 답해야 함")
        return f"/v2/providers/openapi/apis/api/v4/vendors/{v}/callCenterInquiries/{iid}/replies", \
            {"vendorId": v, "inquiryId": iid, "content": text, "replyBy": REPLY_BY, "parentAnswerId": int(oj["parent_answer_id"])}
    raise ValueError("쿠팡(2번 계정) 문의 종류를 모름")


def post(row, dry_run=True, text=None):
    text = (text if text is not None else (row.get("final_text") or row.get("draft") or "")).strip()
    if not text:
        raise ValueError("보낼 답장이 비어 있음")
    if len(text) > MAX_CHARS:
        raise ValueError(f"쿠팡 답장 {len(text)}자 > {MAX_CHARS}자")
    path, body = request_for(row, text)
    live = (not dry_run) and config.POST_ENABLED and "coupang2" in getattr(config, "POST_CHANNELS", set())
    if not live:
        name = "coupang2_" + re.sub(r"[^0-9A-Za-z_-]", "_", row["id"]) + ".json"
        fd = os.open(os.path.join(config.DRY_DIR, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "dry_run": True, "path": path, "body": body}, f, ensure_ascii=False, indent=1)
        return {"dry_run": True, "path": path, "chars": len(text), "file": name}
    if ca.is_answered(row):
        raise RuntimeError("ALREADY: 이미 답변된 문의 — 등록 안 함")
    status, js = ca.cp_api.call("POST", path, body=body)
    if status not in (200, 201):
        raise RuntimeError(f"쿠팡 답변 등록 실패 {status}: {str(js)[:200]}")
    time.sleep(2)
    if not ca.is_answered(row) and (row.get("order_json") or {}).get("kind") == "cc":


        iid = int((row.get("order_json") or {})["inquiry_id"])
        c2, j2 = ca.cp_api.call("POST", f"/v2/providers/openapi/apis/api/v4/vendors/{ca.cp_api.VENDOR}/callCenterInquiries/{iid}/confirms",
                                body={"confirmBy": REPLY_BY})
        time.sleep(2)
        if ca.is_answered(row):
            return {"dry_run": False, "status": c2, "verified": True, "confirmed": True, "reply_msg": str(js.get("message"))[:20]}
    if not ca.is_answered(row):
        raise RuntimeError(f"등록 요청 {status}({str(js.get('message'))[:20]}) 뒤 재조회에서 답변 확인 안 됨 — 확인 처리(confirms)도 안 닫힘")
    return {"dry_run": False, "status": status, "verified": True}
