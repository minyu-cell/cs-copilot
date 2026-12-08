# -*- coding: utf-8 -*-
"""카페24 '문의하기'(board 6) 수집 — 읽기 전용(GET만)."""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import config
import store

API = f"https://{config.CAFE24_MALL_ID}.cafe24api.com/api/v2/admin/"
ORDNO_RX = re.compile(r"(?<!\d)(20\d{6}-\d{7})(?!\d)")


class TokenExpired(Exception):
    pass


class ApiError(Exception):
    pass


def _token():
    if not os.path.exists(config.CAFE24_TOKEN_FILE):
        raise TokenExpired("카페24 토큰 파일 없음 — 인증 전, 이번 회차 건너뜀")
    d = json.load(open(config.CAFE24_TOKEN_FILE, encoding="utf-8"))
    tok, exp = d.get("token"), d.get("expiresAt") or 0

    real = max(exp / 1000, os.path.getmtime(config.CAFE24_TOKEN_FILE) + config.CAFE24_TOKEN_REAL_LIFE_SEC)
    left = real - time.time()
    if not tok or left < config.CAFE24_TOKEN_MARGIN_SEC:
        raise TokenExpired(f"카페24 토큰 만료/임박(남은 {int(left)}초) — refresh는 대시보드 담당, 이번 회차 건너뜀")
    return tok


def api_get(path, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(3):
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + _token(), "Content-Type": "application/json",
                                                   "X-Cafe24-Api-Version": config.CAFE24_API_VERSION})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace")
            if e.code == 429 and attempt < 2:
                time.sleep(2 + attempt * 3)
                continue
            if e.code == 401:
                raise TokenExpired(f"401 invalid token — 이번 회차 건너뜀")
            raise ApiError(f"{e.code} {path.split('?')[0]} {body[:150]}")
        except urllib.error.URLError as e:
            if attempt < 2:
                time.sleep(2)
                continue
            raise ApiError(f"URLError {e.reason}")
        except (TimeoutError, OSError) as e:
            if attempt < 2:
                time.sleep(3 + attempt * 3)
                continue
            raise ApiError(f"읽기 시간초과 {path.split('?')[0]} {e}")


def html_to_text(s):
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", s or "")
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


ITEM_KEYS = ("product_name", "option_value", "quantity", "order_status", "status_text", "shipping_company_name",
             "tracking_no", "shipped_date", "delivered_date", "claim_reason", "naver_pay_order_id")


def summarize_order(o):
    items = [{k: it.get(k) for k in ITEM_KEYS} for it in (o.get("items") or [])]
    delivered = [i["delivered_date"] for i in items if i.get("delivered_date")]
    deadline = None
    if delivered:
        d0 = dt.date.fromisoformat(max(delivered)[:10])
        deadline = (d0 + dt.timedelta(days=7)).isoformat()
    return {"order_id": o.get("order_id"), "order_date": (o.get("order_date") or "")[:16],
            "market_id": o.get("market_id"), "market_order_no": o.get("market_order_no"),
            "payment_method_name": o.get("payment_method_name"), "paid": o.get("paid"), "canceled": o.get("canceled"),
            "items": items, "return_deadline": deadline}


def order_by_id(order_id):
    try:
        return summarize_order(api_get(f"orders/{order_id}", {"embed": "items"})["order"])
    except ApiError:
        return None


def orders_by_member(member_id, until, n=3, days=1100):
    end = min(dt.date.fromisoformat(until[:10]), dt.date.today())
    hits, seen = [], set()
    while days > 0 and len(hits) < n:
        start = end - dt.timedelta(days=min(85, days - 1))
        try:
            d = api_get("orders", {"start_date": start.isoformat(), "end_date": end.isoformat(),
                                   "member_id": member_id, "embed": "items", "limit": 50})
        except ApiError:
            if hits:
                break
            raise
        for o in d.get("orders", []):
            if o.get("member_id") == member_id and o.get("order_id") not in seen:
                seen.add(o.get("order_id"))
                hits.append(o)
        days -= (end - start).days + 1
        end = start - dt.timedelta(days=1)
    hits.sort(key=lambda o: o.get("order_date") or "", reverse=True)
    return [summarize_order(o) for o in hits[:n]]


def order_by_market_no(market_no, around):
    """네이버페이 주문번호(16자리) → 카페24 주문 (market_order_no 파라미터 실측 동작, 결과 재검증)."""
    end = dt.date.fromisoformat(around[:10])
    start = end - dt.timedelta(days=89)
    d = api_get("orders", {"start_date": start.isoformat(), "end_date": min(end, dt.date.today()).isoformat(),
                           "market_order_no": market_no, "embed": "items", "limit": 10})
    hits = [o for o in d.get("orders", []) if o.get("market_order_no") == market_no]
    return summarize_order(hits[0]) if hits else None


def match_orders(body, article):
    """(order_no, order_json, how) — v2: lookup.find_orders"""
    import lookup
    res = lookup.find_orders(text=body or "", member_id=article.get("member_id"), name_hints=[article.get("writer")],
                             order_ids=[article["order_id"]] if article.get("order_id") else [],
                             around=article.get("created_date") or dt.date.today().isoformat())
    os_ = res.get("orders") or []
    return (os_[0]["order_id"] if os_ else None), res, res.get("match")


def fetch_articles():
    d = api_get(f"boards/{config.CAFE24_BOARD_NO}/articles", {"limit": config.CAFE24_FETCH_LIMIT, "offset": 0})
    return d.get("articles", [])


def is_admin(a):
    """우리(관리자) 글인가 — 답글 작성 계정 member_id 기준."""
    if bool(a.get("member_id")) and a.get("member_id") == config.CAFE24_REPLY["member_id"]:
        return True
    w = getattr(config, "CAFE24_ADMIN_WRITER", None)
    if isinstance(w, str): w = (w,)
    return bool(w) and (a.get("writer") or "").strip() in w


def thread_root(a, byno, fallback=None):
    """답글 → 원글 번호. parent_article_no 를 위로 따라간다(답글의 답글 대비). 부모가 목록에 없으면 depth 1 은 그 부모,"""
    cur = a
    for _ in range(8):
        if not cur.get("reply_depth"):
            return cur.get("article_no")
        p = cur.get("parent_article_no")
        nxt = byno.get(p) if p is not None else None
        if nxt is None:
            return p if (p is not None and int(cur.get("reply_depth") or 0) == 1) else fallback
        cur = nxt
    return fallback


def threads(arts):
    """{원글번호: [답글…(글번호 순)]} — 지운 글 제외."""
    byno = {a.get("article_no"): a for a in arts}
    out, last_root = {}, None
    for a in arts:
        if not a.get("reply_depth"):
            last_root = a.get("article_no")
            continue
        if a.get("deleted") == "T":
            continue
        r = thread_root(a, byno, fallback=last_root)
        if r is not None:
            out.setdefault(r, []).append(a)
    for v in out.values():
        v.sort(key=lambda x: int(x.get("article_no") or 0))
    return out


def _ack_only(a):
    if a.get("attach_file_urls"):
        return False
    try:
        import ack
        return ack.is_ack_only(html_to_text(a.get("content")))
    except Exception:
        return False


def thread_state(root, replies):
    """(answered, pending, body_extra) — pending = 우리 마지막 답글 뒤의 고객 글 중 인사만이 아닌 것."""
    admin = [r for r in replies if is_admin(r)]
    cust = [r for r in replies if not is_admin(r)]
    last_admin = max((int(r.get("article_no") or 0) for r in admin), default=0)
    after = [r for r in cust if int(r.get("article_no") or 0) > last_admin]
    pending = [r for r in after if not _ack_only(r)]
    base = bool(admin) or (root.get("reply_status") == "C" and not cust)
    extra = ""
    if cust:
        parts = []
        for r in replies:
            when = (r.get("created_date") or "")[5:16].replace("T", " ")
            head = f"[{config.BRAND_NAME} 답변 {when}]" if is_admin(r) else f"[고객 추가 글 {when}]"
            parts.append(head + "\n" + html_to_text(r.get("content")))
        extra = "\n\n" + "\n\n".join(parts)
    return base and not pending, pending, after, extra


REOPEN_FROM = ("sent", "approved", "skipped", "carded", "drafted", "error")


def _fetch_with_fallback(con):
    try:
        return fetch_articles(), "api"
    except ApiError as e:
        if not str(e).startswith("403"):
            raise
        store.log(con, "cafe24_api403_fallback", None, err=str(e)[:160])
        try:
            import c24_admin_board
            known = {r[0] for r in con.execute("select ext_id from inquiries where channel=?", ("cafe24",))}
            return c24_admin_board.fetch_articles(known), "admin_html"
        except Exception as e2:
            raise ApiError(f"403 API + 관리자 화면 폴백 실패: {type(e2).__name__} {str(e2)[:150]}") from e2


def collect(con, verbose=True):
    arts, source = _fetch_with_fallback(con)
    roots = [a for a in arts if not a.get("reply_depth") and a.get("deleted") != "T" and a.get("notice") != "T"]
    kids = threads(arts)
    stat = {"source": source, "fetched": len(arts), "roots": len(roots), "unanswered": 0, "new": 0, "skipped_new": 0, "closed": 0,
            "updated": 0, "same": 0, "order_matched": 0, "order_match_how": {}, "errors": 0,
            "cust_replies": 0, "followup": 0, "followup_ack": 0}
    for a in roots:
        answered, pending, after, extra = thread_state(a, kids.get(a["article_no"]) or [])
        stat["cust_replies"] += sum(1 for r in (kids.get(a["article_no"]) or []) if not is_admin(r))
        body = html_to_text(a.get("content")) + extra
        rec = {"channel": "cafe24", "ext_id": str(a["article_no"]), "created_at": (a.get("created_date") or "")[:19].replace("T", " "),
               "title": a.get("title"), "body": body, "customer_masked": store.mask_name(a.get("writer"))}
        iid = f"cafe24:{a['article_no']}"
        cur = store.get(con, iid)
        need_order = not answered and (cur is None or cur["status"] in ("new",) and not cur.get("order_json"))
        if need_order:
            stat["unanswered"] += 1
            try:
                no, oj, how = match_orders(body, a)
                oj["article"] = {"secret": a.get("secret"), "board_category_no": a.get("board_category_no"),
                                 "category_no": a.get("category_no"), "product_no": a.get("product_no"),
                                 "attach_count": len(a.get("attach_file_urls") or []), "member": bool(a.get("member_id"))}
                rec["order_no"], rec["order_json"] = no, oj
                stat["order_match_how"][how] = stat["order_match_how"].get(how, 0) + 1
                if no:
                    stat["order_matched"] += 1
            except (ApiError, KeyError, ValueError) as e:
                stat["errors"] += 1
                store.log(con, "cafe24_order_match_error", iid, err=str(e)[:200])
        elif not answered:
            stat["unanswered"] += 1
        r = store.upsert(con, rec, answered=answered)
        stat[r] = stat.get(r, 0) + 1
        if after and not pending:
            stat["followup_ack"] += 1
        if pending and cur is None:
            store.kv_set(con, f"c24_followup:{a['article_no']}", max(int(x.get("article_no") or 0) for x in pending))
            stat["followup"] += 1
        if pending and cur is not None:
            top = max(int(x.get("article_no") or 0) for x in pending)
            key = f"c24_followup:{a['article_no']}"
            if top > int(store.kv_get(con, key, 0) or 0):
                row = store.get(con, iid)
                if row["status"] in REOPEN_FROM:
                    store.update(con, iid, status="new", draft=None, final_text=None)
                    store.kv_set(con, key, top)
                    store.log(con, "cafe24_followup", iid, prev=row["status"], replies=[int(x.get("article_no") or 0) for x in pending])
                    stat["followup"] += 1
                elif row["status"] == "new":
                    store.kv_set(con, key, top)
                    store.log(con, "cafe24_followup", iid, prev="new", replies=[int(x.get("article_no") or 0) for x in pending])
                    stat["followup"] += 1
    store.log(con, "collect_cafe24", None, **{k: v for k, v in stat.items()})
    if verbose:
        print("[cafe24]", json.dumps(stat, ensure_ascii=False))
    return stat


def scan(pages=2):
    """실제 목록 조회만(GET) — 고객 재답글 감지 결과를 건수·글번호로만 출력. DB 쓰기 0."""
    arts = []
    for k in range(pages):
        page = api_get(f"boards/{config.CAFE24_BOARD_NO}/articles", {"limit": 100, "offset": k * 100}).get("articles", [])
        arts += page
        if len(page) < 100:
            break
    th = threads(arts)
    roots = [a for a in arts if not a.get("reply_depth") and a.get("deleted") != "T" and a.get("notice") != "T"]
    window = arts[:config.CAFE24_FETCH_LIMIT]
    wroots = [a for a in window if not a.get("reply_depth")]
    out = {"fetched": len(arts), "roots": len(roots), "admin_replies": 0, "cust_replies": 0, "depth2": 0, "pending_threads": [],
           "ack_only_threads": [], "orphan_replies": 0,
           "fetch_window_oldest_root": (min((a.get("created_date") or "") for a in wroots) or "")[:10] if wroots else None}
    byno = {a.get("article_no"): a for a in arts}
    for a in arts:
        if a.get("reply_depth"):
            out["admin_replies" if is_admin(a) else "cust_replies"] += 1
            out["depth2"] += int(int(a.get("reply_depth") or 0) >= 2)
            out["orphan_replies"] += int(thread_root(a, byno) is None)
    for a in roots:
        answered, pending, after, _ = thread_state(a, th.get(a["article_no"]) or [])
        if pending:
            out["pending_threads"].append(a["article_no"])
        elif after:
            out["ack_only_threads"].append(a["article_no"])
    return out


def _selftest():
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="c24fu_")
    config.DB_PATH = os.path.join(tmp, "cs.db")
    if os.path.exists(os.path.join(config.DATA, "cs.db")):
        shutil.copy(os.path.join(config.DATA, "cs.db"), config.DB_PATH)
    con = store.connect()
    g = globals()
    g["match_orders"] = lambda body, a: (None, {"orders": [], "match": "none"}, "none")
    ADM = config.CAFE24_REPLY["member_id"]
    R = 900100

    def art(no, depth=0, parent=None, admin=False, text="", t="2026-10-01T10:00", member="cust1", secret="T", status=None, files=None):
        return {"article_no": no, "reply_depth": depth, "parent_article_no": parent, "member_id": ADM if admin else member,
                "writer": "운영자" if admin else "홍길동", "content": text, "created_date": t + ":00+09:00", "title": "문의",
                "secret": secret, "reply_status": status, "deleted": "F", "notice": "F", "attach_file_urls": files or []}
    ok = []

    def check(name, cond):
        ok.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name)

    A = [art(R + 1, text="배송 언제 와요?", status="C"), art(R + 2, 1, R + 1, True, "내일 출고됩니다.")]
    B = [art(R + 10, text="2개 주문했는데 1개는 다른 곳으로 보내 주세요", status="C"), art(R + 11, 1, R + 10, True, "주소를 남겨 주세요.", "2026-10-01T11:00")]
    C = [art(R + 20, text="교환 문의", status="C"), art(R + 21, 1, R + 20, True, "접수했습니다.", "2026-10-01T11:00")]
    D = [art(R + 30, text="반품 문의", status="C"), art(R + 31, 1, R + 30, True, "회수 접수했습니다.", "2026-10-01T11:00")]
    arts = A + B + C + D
    g["fetch_articles"] = lambda: list(arts)
    collect(con, verbose=False)
    for n in (1, 10, 20, 30):
        store.update(con, f"cafe24:{R + n}", status="sent", draft="옛 초안", final_text="옛 답장")
    st0 = {n: store.get(con, f"cafe24:{R + n}")["status"] for n in (1, 10, 20, 30)}
    check("① 처음 수집: 답변된 스레드 4개 → 초안 안 씀(skipped) 뒤 시험용 sent", all(v == "sent" for v in st0.values()))

    arts[:] = A + B + [art(R + 12, 2, R + 11, False, "받는 분 김철수 010-1234-5678 서울 강남구 테헤란로 1", "2026-10-01T12:00")] + \
        C + [art(R + 22, 2, R + 21, False, "네 알겠습니다 감사합니다!", "2026-10-01T12:00")] + \
        D + [art(R + 32, 2, 999999, False, "회수 기사님이 안 왔어요. 언제 오나요?", "2026-10-01T12:30")]
    s1 = collect(con, verbose=False)
    b, c, d, a = (store.get(con, f"cafe24:{R + n}") for n in (10, 20, 30, 1))
    check("② 우리 답글 아래 고객 재답글(depth2) → status new·초안 비움", b["status"] == "new" and not b.get("draft") and not b.get("final_text"))
    check("③ 본문에 원글+우리 답변+고객 추가 글이 순서대로", b["body"].index("1개는 다른 곳") < b["body"].index("[브랜드A 답변") < b["body"].index("[고객 추가 글") and "테헤란로" in b["body"])
    check("④ '네 알겠습니다'만 → 그대로 sent", c["status"] == "sent" and s1["followup_ack"] == 1)
    check("⑤ 부모가 목록에 없는 고객 답글 → 앞 원글 스레드로 묶여 new", d["status"] == "new" and "회수 기사님" in d["body"])
    check("⑥ 답변 끝난 스레드는 그대로", a["status"] == "sent" and s1["followup"] == 2 and s1["cust_replies"] == 3)
    s2 = collect(con, verbose=False)
    check("⑦ 다시 수집해도 같은 글로 두 번 안 열고 닫지도 않음", store.get(con, f"cafe24:{R + 10}")["status"] == "new" and s2["followup"] == 0 and s2["closed"] == 0)

    store.update(con, f"cafe24:{R + 10}", status="sent", draft="새 초안")
    arts.insert(arts.index(next(x for x in arts if x["article_no"] == R + 12)) + 1, art(R + 13, 1, R + 10, True, "두 곳으로 보내드립니다.", "2026-10-01T13:00"))
    s3 = collect(con, verbose=False)
    check("⑧ 우리가 다시 답한 뒤 → sent 유지(재오픈 안 함)", store.get(con, f"cafe24:{R + 10}")["status"] == "sent" and s3["followup"] == 0)

    arts.append(art(R + 33, 1, R + 30, True, "내일 회수됩니다.", "2026-10-01T14:00"))
    s4 = collect(con, verbose=False)
    check("⑨ 재오픈된 문의에 운영자가 직접 답글 → skipped", store.get(con, f"cafe24:{R + 30}")["status"] == "skipped" and s4["closed"] == 1)

    arts.extend([art(R + 40, text="파손됐어요", status="C"), art(R + 41, 1, R + 40, True, "사진 부탁드립니다.", "2026-10-01T11:00")])
    collect(con, verbose=False)
    store.update(con, f"cafe24:{R + 40}", status="sent")
    arts.append(art(R + 42, 2, R + 41, False, "네", "2026-10-01T12:00", files=[{"src": "x.jpg"}]))
    collect(con, verbose=False)
    check("⑩ 사진 붙인 '네' → 새 내용으로 봄(new)", store.get(con, f"cafe24:{R + 40}")["status"] == "new")

    import post_cafe24 as pc
    g2 = vars(pc)
    real_find = g2["_find_article"]
    g2["_latest_admin_reply"] = lambda: {"client_ip": "1.2.3.4"}
    try:
        g2["_find_article"] = lambda no: (art(R + 50, text="q", secret="F"), [art(R + 51, 1, R + 50, True, "a"), art(R + 52, 2, R + 51, False, "추가")])
        body, _ = pc.build_request({"ext_id": str(R + 50), "draft": "답"})
        r1 = body["requests"][0]["reply_article_no"] == R + 50
        g2["_find_article"] = lambda no: (art(R + 50, text="q", secret="F"), [art(R + 51, 1, R + 50, True, "a")])
        try:
            pc.build_request({"ext_id": str(R + 50), "draft": "답"})
            r2 = False
        except ValueError:
            r2 = True
        body3, _ = pc.build_request({"ext_id": str(R + 50), "draft": "송장"}, followup=True)
        r3 = body3["requests"][0]["secret"] == "T"
        g2["_find_article"] = lambda no: (art(R + 50, text="q", secret="F", member=""), [art(R + 51, 1, R + 50, True, "a")])
        try:
            pc.build_request({"ext_id": str(R + 50), "draft": "송장"}, followup=True)
            r4 = False
        except pc.FollowupPublic:
            r4 = True
    finally:
        g2["_find_article"] = real_find
    check("⑪ post_cafe24: 고객 재답글엔 답장 허용·우리 답글이 마지막이면 중복 막음", r1 and r2)
    check("⑫ post_cafe24 송장 안내: 공개글이어도 비밀 답글, 비회원 공개글은 안 함", r3 and r4)

    print(f"{sum(ok)}/{len(ok)}")
    shutil.rmtree(tmp, ignore_errors=True)
    return all(ok)


if __name__ == "__main__":
    if sys.argv[1:2] == ["selftest"]:
        sys.exit(0 if _selftest() else 1)
    if sys.argv[1:2] == ["scan"]:
        print(json.dumps(scan(int(sys.argv[2]) if len(sys.argv) > 2 else 2), ensure_ascii=False))
        sys.exit(0)
    c = store.connect()
    try:
        collect(c)
    except TokenExpired as e:
        store.log(c, "cafe24_token_expired", None, msg=str(e))
        print("[cafe24] 건너뜀:", e)
        sys.exit(0)
