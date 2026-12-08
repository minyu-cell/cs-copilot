# -*- coding: utf-8 -*-
"""Collect inquiries from a second Coupang seller account via the Coupang Open API."""
import datetime as dt
import json
import os
import sys
import time



import coupang_api as cp_api

import config
import store

DAYS = 7
PRODUCT = "브랜드B 제품"


def _range():
    kst = dt.timezone(dt.timedelta(hours=9))
    to = dt.datetime.now(kst).date()
    return (to - dt.timedelta(days=DAYS - 1)).isoformat(), to.isoformat()


GAP_SEC = 0.6
RETRY_WAIT = (3, 8, 20)
_last = [0.0]


def _call(path, params):
    for i in range(len(RETRY_WAIT) + 1):
        w = GAP_SEC - (time.time() - _last[0])
        if w > 0:
            time.sleep(w)
        try:
            code, js = cp_api.call("GET", path, params)
        except (TimeoutError, OSError) as e:
            code, js = 0, {"err": str(e)[:120]}
        _last[0] = time.time()
        if code == 200 or not (code in (0, 403, 429) or code >= 500) or i == len(RETRY_WAIT):
            return code, js
        time.sleep(RETRY_WAIT[i])
    return code, js


def _pages(path, params):
    out = []
    for pg in range(1, 20):
        code, js = _call(path, dict(params, pageNum=pg, pageSize=50 if "online" in path else 30))
        if code != 200:
            raise RuntimeError(f"쿠팡(2번 계정) 문의 조회 {code}: {str(js)[:200]}")
        d = js.get("data") or {}
        items = d.get("content") if isinstance(d, dict) else d
        out += items or []
        tp = (d.get("pagination") or {}).get("totalPages") if isinstance(d, dict) else None
        if not tp or pg >= tp:
            return out
    return out


def list_online():
    frm, to = _range()
    path = f"/v2/providers/openapi/apis/api/v5/vendors/{cp_api.VENDOR}/onlineInquiries"
    allx = _pages(path, {"inquiryStartAt": frm, "inquiryEndAt": to, "answeredType": "ALL"})
    open_ids = {str(x.get("inquiryId")) for x in _pages(path, {"inquiryStartAt": frm, "inquiryEndAt": to, "answeredType": "NOANSWER"})}
    return allx, open_ids


def list_callcenter():
    frm, to = _range()
    path = f"/v2/providers/openapi/apis/api/v5/vendors/{cp_api.VENDOR}/callCenterInquiries"
    allx = _pages(path, {"inquiryStartAt": frm, "inquiryEndAt": to, "partnerCounselingStatus": "NONE"})
    open_ids = set()
    for st in ("NO_ANSWER", "TRANSFER"):
        open_ids |= {str(x.get("inquiryId")) for x in _pages(path, {"inquiryStartAt": frm, "inquiryEndAt": to, "partnerCounselingStatus": st})}
    return allx, open_ids


def _ts(v):
    if isinstance(v, (int, float)) and v > 1e11:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(v / 1000))
    return str(v or "")[:19].replace("T", " ")


def _order_no(x):
    o = x.get("orderId") or x.get("orderIds")
    if isinstance(o, list):
        o = o[0] if o else None
    return str(o) if o else None


def online_rec(x):
    return {"channel": "coupang2", "ext_id": f"inq:{x['inquiryId']}", "created_at": _ts(x.get("inquiryAt")),
            "title": f"[쿠팡 상품문의] {x.get('sellerProductName') or x.get('productName') or PRODUCT}"[:150],
            "body": x.get("content") or "", "customer_masked": "", "order_no": _order_no(x),
            "order_json": {"match": "market", "market": "coupang", "kind": "inq", "inquiry_id": x["inquiryId"],
                           "inquiry_type": "상품문의", "product": x.get("sellerProductName") or PRODUCT,
                           "vendor_item_id": x.get("vendorItemId"), "market_order_no": _order_no(x)}}


def cc_rec(x):
    reps = x.get("replies") or []
    return {"channel": "coupang2", "ext_id": f"cc:{x['inquiryId']}", "created_at": _ts(x.get("inquiryAt")),
            "title": f"[쿠팡 고객센터 문의] {x.get('vendorItemName') or PRODUCT}"[:150],

            "body": "\n\n".join([t for t in [str(x.get("content") or "").strip()] if t and t != "상담이력"]
                                  + ["[쿠팡 상담원] " + str(r.get("content") or "").strip() for r in reps if isinstance(r, dict) and r.get("content")])[:3000],
            "customer_masked": store.mask_name(x.get("buyerName") or x.get("receiptName")) if (x.get("buyerName") or x.get("receiptName")) else "",
            "order_no": _order_no(x),
            "order_json": {"match": "market", "market": "coupang", "kind": "cc", "inquiry_id": x["inquiryId"],
                           "inquiry_type": "고객센터 이관 문의", "product": x.get("vendorItemName") or PRODUCT,
                           "market_order_no": _order_no(x),
                           "parent_answer_id": next((r.get("answerId") for r in reversed(reps) if isinstance(r, dict) and r.get("answerId")), None)}}


def _raw(obj):
    fd = os.open(os.path.join(config.RAW, "coupang2_last.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def collect(con, verbose=True):
    on, on_open = list_online()
    cc, cc_open = list_callcenter()
    _raw({"online": on, "callcenter": cc, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    stat = {"fetched": len(on) + len(cc), "unanswered": 0, "new": 0, "skipped_new": 0, "closed": 0, "updated": 0, "same": 0}
    for x, rec, open_ids in [(x, online_rec(x), on_open) for x in on] + [(x, cc_rec(x), cc_open) for x in cc]:
        answered = str(x.get("inquiryId")) not in open_ids
        if not answered:
            stat["unanswered"] += 1
        r = store.upsert(con, rec, answered=answered)
        stat[r] = stat.get(r, 0) + 1
    store.log(con, "collect_coupang2", None, **stat)
    if verbose:
        print("[coupang2]", json.dumps(stat, ensure_ascii=False))
    return stat


def is_answered(row):
    """등록 뒤 재조회: 미답변 목록에서 빠졌으면 True."""
    oj = row.get("order_json") or {}
    iid = str(oj.get("inquiry_id"))
    open_ids = list_online()[1] if oj.get("kind") == "inq" else list_callcenter()[1]
    return iid not in open_ids


if __name__ == "__main__":
    if sys.argv[1:2] == ["peek"]:
        on, oo = list_online()
        cc, co = list_callcenter()
        print("상품문의", len(on), "미답변", len(oo), "/ 고객센터", len(cc), "미답변", len(co))
    else:
        print(__doc__)
