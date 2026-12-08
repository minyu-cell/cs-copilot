# -*- coding: utf-8 -*-
"""Collect customer inquiries from Naver Smartstore via the Naver Commerce API."""
import base64
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import config
import store

API = "https://api.commerce.naver.com/external"
APP_ID = os.environ.get("NAVER_COMMERCE_APP_ID") or getattr(config, "NAVER_COMMERCE_APP_ID", "your-app-id")
KEYCHAIN_SERVICE = getattr(config, "NAVER_COMMERCE_KEYCHAIN", "naver-commerce")
KST = dt.timezone(dt.timedelta(hours=9))
RECENT_DAYS = getattr(config, "SMARTSTORE_RECENT_DAYS", 89)
PAGE_SIZE = 50
MAX_PAGES = 5

_TOKEN = {"tok": None, "exp": 0}


class ApiError(Exception):
    pass


def _secret():
    r = None
    for to in (10, 30):
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", APP_ID, "-w"],
                               capture_output=True, text=True, timeout=to)
            break
        except subprocess.TimeoutExpired:
            if to == 30:
                raise ApiError("키체인 응답 없음(30초)") from None
    s = r.stdout.strip()
    if r.returncode != 0 or not s:
        raise ApiError("키체인에 커머스API 시크릿 없음")
    return s


def token():
    if _TOKEN["tok"] and time.time() < _TOKEN["exp"] - 300:
        return _TOKEN["tok"]
    import bcrypt
    ts = str(int(time.time() * 1000))
    sign = base64.b64encode(bcrypt.hashpw(f"{APP_ID}_{ts}".encode(), _secret().encode())).decode()
    form = {"client_id": APP_ID, "timestamp": ts, "client_secret_sign": sign, "grant_type": "client_credentials", "type": "SELF"}
    req = urllib.request.Request(API + "/v1/oauth2/token", data=urllib.parse.urlencode(form).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ApiError(f"토큰 발급 실패 http {e.code}") from None
    if not d.get("access_token"):
        raise ApiError("토큰 발급 실패(응답에 토큰 없음)")
    _TOKEN.update(tok=d["access_token"], exp=time.time() + int(d.get("expires_in") or 3600))
    return _TOKEN["tok"]


def call(method, path, params=None, body=None):
    """반환 (status, json 또는 None). 4xx/5xx 는 ApiError(코드·메시지 앞부분만)."""
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    h = {"Authorization": "Bearer " + token()}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode("utf-8")
            return r.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read().decode("utf-8"))
        except Exception:
            j = {}
        raise ApiError(f"{method} {path.split('?')[0]} http {e.code} {str(j.get('code') or '')} {str(j.get('message') or '')[:80]}") from None


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%S.000+09:00")


def list_qnas(days=RECENT_DAYS):
    now = dt.datetime.now(KST)
    out = []
    for page in range(1, MAX_PAGES + 1):
        _, d = call("GET", "/v1/contents/qnas", {"page": page, "size": PAGE_SIZE, "fromDate": _iso(now - dt.timedelta(days=days)), "toDate": _iso(now)})
        rows = (d or {}).get("contents") or []
        out += rows
        if (d or {}).get("last", True) or not rows:
            break
    return out


def list_inquiries(days=RECENT_DAYS):
    now = dt.datetime.now(KST)
    out = []
    for page in range(1, MAX_PAGES + 1):
        _, d = call("GET", "/v1/pay-user/inquiries", {"startSearchDate": (now - dt.timedelta(days=days)).strftime("%Y-%m-%d"),
                                                      "endSearchDate": now.strftime("%Y-%m-%d"), "page": page, "size": PAGE_SIZE})
        rows = (d or {}).get("content") or []
        out += rows
        if (d or {}).get("last", True) or not rows:
            break
    return out


def _ts(v):
    s = str(v or "")
    return s[:19].replace("T", " ")


def _raw(name, obj):
    fd = os.open(os.path.join(config.RAW, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def qna_rec(x):
    return {"channel": "smartstore", "ext_id": f"qna:{x['questionId']}", "created_at": _ts(x.get("createDate")),
            "title": f"[상품문의] {x.get('productName') or ''}"[:150], "body": x.get("question") or "",
            "customer_masked": x.get("maskedWriterId") or "",
            "order_json": {"match": "smartstore", "kind": "qna", "question_id": x["questionId"], "product": x.get("productName"),
                           "product_id": x.get("productId")}}


def inq_rec(x):
    return {"channel": "smartstore", "ext_id": f"inq:{x['inquiryNo']}", "created_at": _ts(x.get("inquiryRegistrationDateTime")),
            "title": f"[{x.get('category') or '고객문의'}] {x.get('title') or ''}"[:150], "body": x.get("inquiryContent") or "",
            "customer_masked": store.mask_name(x.get("customerName")), "order_no": x.get("orderId"),
            "order_json": {"match": "smartstore", "kind": "inq", "inquiry_no": x["inquiryNo"], "category": x.get("category"),
                           "product": x.get("productName"), "product_no": x.get("productNo"), "option": x.get("productOrderOption"),
                           "order_id": x.get("orderId"), "product_order_ids": x.get("productOrderIdList")}}


def collect(con, verbose=True):
    qnas, inqs = list_qnas(), list_inquiries()
    _raw("smartstore_last.json", {"qnas": qnas, "inquiries": inqs, "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    stat = {"fetched": len(qnas) + len(inqs), "unanswered": 0, "new": 0, "skipped_new": 0, "closed": 0, "updated": 0, "same": 0}
    for x, rec in [(q, qna_rec(q)) for q in qnas] + [(i, inq_rec(i)) for i in inqs]:
        answered = bool(x.get("answered"))
        if not answered:
            stat["unanswered"] += 1
        r = store.upsert(con, rec, answered=answered)
        stat[r] = stat.get(r, 0) + 1
    store.log(con, "collect_smartstore", None, **stat)
    if verbose:
        print("[smartstore]", json.dumps(stat, ensure_ascii=False))
    return stat


def is_answered(row):
    """등록 뒤 재조회용: 그 문의가 목록에서 answered=True 인가 (None = 목록에서 못 찾음)."""
    oj = row.get("order_json") or {}
    if oj.get("kind") == "qna":
        for x in list_qnas():
            if str(x.get("questionId")) == str(oj.get("question_id")):
                return bool(x.get("answered"))
    elif oj.get("kind") == "inq":
        for x in list_inquiries():
            if str(x.get("inquiryNo")) == str(oj.get("inquiry_no")):
                return bool(x.get("answered"))
    return None


if __name__ == "__main__":
    if sys.argv[1:2] == ["peek"]:
        q, i = list_qnas(), list_inquiries()
        print("상품문의", len(q), "미답변", sum(1 for x in q if not x.get("answered")), "/ 고객문의", len(i), "미답변", sum(1 for x in i if not x.get("answered")))
    else:
        print(__doc__)
