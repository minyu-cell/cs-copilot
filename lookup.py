# -*- coding: utf-8 -*-
"""카페24 주문 조회 확장 (v2) — GET만. 토큰은 읽기만(refresh 금지, collect_cafe24._token 그대로)."""
import datetime as dt
import json
import re
import sys

import collect_cafe24 as c24

ORDNO_RX = c24.ORDNO_RX
NP_RX = re.compile(r"(?<!\d)(20\d{14})(?!\d)")
PHONE_RX = re.compile(r"(?<!\d)(01[016789])[-\s.]?(\d{3,4})[-\s.]?(\d{4})(?!\d)")
MEMBER_RX = re.compile(r"(?:아이디|회원\s*ID|ID)\s*[:：]?\s*([A-Za-z][A-Za-z0-9_\-]{3,19})", re.I)
HANGUL_NAME_RX = re.compile(r"(?<![가-힣])([가-힣]{2,4})(?![가-힣])")

LATIN_NAME_RX = re.compile(r"^[A-Za-z]{2,}(?:\s+[A-Za-z]{2,}){1,3}$")


def _name_eq(a, b):
    """공백·대소문자 무시 비교(영문 이름 HONG GILDONG = Hong Gildong)."""
    return re.sub(r"\s+", "", a or "").upper() == re.sub(r"\s+", "", b or "").upper() != ""
NOT_NAME = set("주문자 주문 주문번호 이름 성함 연락처 번호 전화 휴대폰 핸드폰 고객 수령인 받는분 보내는분 입니다 이에요 예요 에요 "
               "안녕하세요 감사합니다 부탁드려요 부탁드립니다 브랜드A 제품 교환 반품 환불 배송 문의 확인".split())
MAX_NAME_TRIES = 3


def _digits(s):
    return re.sub(r"\D", "", s or "")


def _window(around=None, days=89):
    end = dt.date.fromisoformat(around[:10]) if around else dt.date.today()
    end = min(end, dt.date.today())
    return (end - dt.timedelta(days=days)).isoformat(), end.isoformat()


def by_order_no(no):
    return c24.order_by_id(no)


def by_np_no(no, around=None):
    """(summary, how) — 주문번호(market_order_no) 먼저, 없으면 상품주문번호(items[].naver_pay_order_id)."""
    s, e = _window(around)
    d = c24.api_get("orders", {"start_date": s, "end_date": e, "market_order_no": no, "embed": "items", "limit": 10})
    hits = [o for o in d.get("orders", []) if o.get("market_order_no") == no]
    if hits:
        return c24.summarize_order(hits[0]), "np_order_no"
    d = c24.api_get("orders", {"start_date": s, "end_date": e, "market_id": "NCHECKOUT", "embed": "items", "limit": 100})
    for o in d.get("orders", []):
        if any(str(it.get("naver_pay_order_id") or "") == no for it in (o.get("items") or [])):
            return c24.summarize_order(o), "np_product_order_no"
    return None, None


def by_member(member_id, around=None, n=3):
    return c24.orders_by_member(member_id, around or dt.date.today().isoformat(), n=n)


DEPOSIT_RX = re.compile(r"송금|입금|이체|계좌로\s*보냈|돈\s*보냈")


LONG_LOOK_RX = re.compile(r"파손|부서|부러|깨졌|깨짐|깨져|금\s*갔|고장|보증\s*플랜|A/?S|수리|교환")
LONG_LOOK_DAYS = 1100


SHIP_ASK_RX = re.compile(r"배송|발송|출고|송장|택배|도착|언제\s*(와|오|받|보내)|안\s*왔|안\s*와|못\s*받|왔나|오나|보내\s*주|보냈")


def by_name_only(name, around=None, days=14):
    if not (re.fullmatch(r"[가-힣]{2,4}", name or "") or LATIN_NAME_RX.match(name or "")):
        return []
    s, e = _window(around, days=days)
    hits = {}
    for who, param, embed in (("buyer", "buyer_name", "items,buyer"), ("receiver", "receiver_name", "items,receivers")):
        d = c24.api_get("orders", {"start_date": s, "end_date": e, param: name, "embed": embed, "limit": 100})
        for o in d.get("orders", []):
            people = [o.get("buyer") or {}] if who == "buyer" else (o.get("receivers") or [])
            if o.get("canceled") != "T" and any(_name_eq(p.get("name"), name) for p in people):
                hits.setdefault(o.get("order_id"), o)
    return [c24.summarize_order(o) for o in hits.values()]


def by_name_cash(name, around=None, n=3):
    if not (re.fullmatch(r"[가-힣]{2,4}", name or "") or LATIN_NAME_RX.match(name or "")):
        return []
    s, e = _window(around, days=7)
    d = c24.api_get("orders", {"start_date": s, "end_date": e, "buyer_name": name, "embed": "items,buyer", "limit": 100})
    hits = [o for o in d.get("orders", []) if _name_eq((o.get("buyer") or {}).get("name"), name)]
    if not any("cash" in (o.get("payment_method") or []) for o in hits):
        return []

    hits.sort(key=lambda o: o.get("order_date") or "", reverse=True)
    return [c24.summarize_order(o) for o in hits[:max(n, 5)]]


def _kakaopay_by_phone(want, s, e):
    try:

        d = c24.api_get("orders", {"start_date": s, "end_date": e, "buyer_cellphone": want, "embed": "items,buyer", "limit": 100})
    except Exception:
        return []
    return [o for o in d.get("orders", [])
            if o.get("market_id") == "KAKAOPAY" and _digits((o.get("buyer") or {}).get("cellphone")) == want]


def by_phone_kakaopay(phone, around=None, n=3):
    """이름 없이 휴대폰만 온 카톡 — 카카오페이 구매 주문만 휴대폰으로 찾는다(다른 주문 경로는 이름이 있어야 찾는다)."""
    want = _digits(phone)
    if len(want) < 10:
        return []
    s, e = _window(around)
    hits = _kakaopay_by_phone(want, s, e)
    hits.sort(key=lambda o: o.get("order_date") or "", reverse=True)
    return [c24.summarize_order(o) for o in hits[:n]]


def _windows(around=None, days=89):
    if days <= 89:
        yield _window(around, days)
        return
    end = min(dt.date.fromisoformat(around[:10]) if around else dt.date.today(), dt.date.today())
    left = days
    while left > 0:
        start = end - dt.timedelta(days=min(85, left - 1))
        yield start.isoformat(), end.isoformat()
        left -= (end - start).days + 1
        end = start - dt.timedelta(days=1)


def by_name_phone(name, phone, around=None, n=3, days=89):
    """(summaries, who) — who: buyer | receiver. 이름은 정확히 같고 휴대폰은 숫자만 비교."""
    want = _digits(phone)
    if not name or len(want) < 10:
        return [], None
    s, e = _window(around)
    kp = _kakaopay_by_phone(want, s, e)
    for who, param, embed in (("buyer", "buyer_name", "items,buyer"), ("receiver", "receiver_name", "items,receivers")):
        hits, seen = [], set()
        for s_, e_ in _windows(around, days):
            try:
                d = c24.api_get("orders", {"start_date": s_, "end_date": e_, param: name, "embed": embed, "limit": 100})
            except c24.ApiError:
                if days <= 89:
                    raise
                break
            for o in d.get("orders", []):
                people = [o.get("buyer") or {}] if who == "buyer" else (o.get("receivers") or [])
                if o.get("order_id") not in seen and any(_name_eq(p.get("name"), name) and _digits(p.get("cellphone")) == want for p in people):
                    seen.add(o.get("order_id"))
                    hits.append(o)
            if len(hits) >= n:
                break
        if hits:
            seen = {o.get("order_id") for o in hits}
            hits += [o for o in kp if o.get("order_id") not in seen]
            hits.sort(key=lambda o: o.get("order_date") or "", reverse=True)
            return [c24.summarize_order(o) for o in hits[:n]], who
    if kp:
        kp.sort(key=lambda o: o.get("order_date") or "", reverse=True)
        return [c24.summarize_order(o) for o in kp[:n]], "kakaopay_phone"
    return [], None


ALIMTALK_SAME_SEC = 60
ALIMTALK_MIN_HITS = 2


def _alimtalk_events(times_ms, others_ms=()):
    """방 알림톡 시각(ms) → 다른 방과 겹치는 시각(±60초) 뺀 뒤, 60초 안의 것은 한 묶음으로 본 대표 시각(초) 목록."""
    others = sorted({int(t) // 1000 for t in others_ms or () if t})
    ts = sorted({int(t) // 1000 for t in times_ms or () if t})
    ts = [t for t in ts if not any(abs(t - o) <= ALIMTALK_SAME_SEC for o in others)]
    ev = []
    for t in ts:
        if not ev or t - ev[-1][-1] > ALIMTALK_SAME_SEC:
            ev.append([t])
        else:
            ev[-1].append(t)
    return ev


def by_alimtalk_times(times_ms, around=None, n=5, others_ms=()):
    import config
    if not getattr(config, "ALIMTALK_MATCH_ENABLED", False):
        return []
    ev = _alimtalk_events(times_ms, others_ms)
    if len(ev) < ALIMTALK_MIN_HITS:
        return []
    s, e = _window(around, days=7)
    d = c24.api_get("orders", {"start_date": s, "end_date": e, "embed": "items,buyer", "limit": 1000})
    return _alimtalk_pick(ev, d.get("orders", []), n)


def _alimtalk_pick(ev, orders, n=5):
    """순수 판단(시험용 분리). ev = _alimtalk_events 결과."""
    def _epoch(o):
        try:
            return int(dt.datetime.fromisoformat(o.get("order_date")).timestamp())
        except (TypeError, ValueError):
            return None
    who = lambda o: ((o.get("buyer") or {}).get("name") or "", _digits((o.get("buyer") or {}).get("cellphone") or ""))
    seen = {}
    for grp in ev:
        hit = {who(o) for o in orders if (oe := _epoch(o)) and any(-60 <= t - oe <= 180 for t in grp)}
        if len(hit) > 1:
            return []
        for k in hit:
            seen[k] = seen.get(k, 0) + 1
    if len(seen) != 1:
        return []
    key, cnt = next(iter(seen.items()))
    if cnt < ALIMTALK_MIN_HITS or not key[0]:
        return []
    mine = sorted((o for o in orders if who(o) == key), key=lambda o: o.get("order_date") or "", reverse=True)
    return [c24.summarize_order(o) for o in mine[:n]]


def name_candidates(text, phone_match=None, hints=()):
    """휴대폰 번호가 있는 줄의 한글 2~4자 + 힌트(카카오 닉네임·게시판 작성자). 최대 MAX_NAME_TRIES개."""
    out = []
    if phone_match is None:
        for ln in text.splitlines():
            w = ln.strip()
            if re.fullmatch(r"[가-힣]{2,4}", w) and w not in NOT_NAME and w not in out:
                out.append(w)
    for h in hints or ():
        hl = re.sub(r"\s+", " ", (h or "").strip())
        if LATIN_NAME_RX.match(hl) and hl not in out:
            out.append(hl.upper())
        h = (h or "").strip()
        for w in [h] + list(reversed(re.split(r"[^가-힣]+", h))):
            if re.fullmatch(r"[가-힣]{2,4}", w) and w not in NOT_NAME and w not in out:
                out.append(w)
    if phone_match is not None:
        line_start = text.rfind("\n", 0, phone_match.start()) + 1
        line_end = text.find("\n", phone_match.end())
        line = text[line_start: line_end if line_end != -1 else len(text)]

        prev = text[:max(line_start - 1, 0)].rsplit("\n", 1)[-1].strip() if line_start else ""
        rest = PHONE_RX.sub("", line).strip()
        for cand in ([rest] if rest else []) + ([prev] if prev and not HANGUL_NAME_RX.search(rest) else []):
            cl = re.sub(r"\s+", " ", cand).upper()
            if LATIN_NAME_RX.match(cl) and cl not in out:
                out.append(cl)
        if not HANGUL_NAME_RX.search(rest) and prev:
            line = line + " " + prev
        for m in HANGUL_NAME_RX.finditer(line):
            w = m.group(1)
            if w not in NOT_NAME and not w.endswith(("입니다", "이에요", "예요", "에요", "합니다", "해요", "드려요")) and w not in out:
                out.append(w)
    return out[:MAX_NAME_TRIES]


def find_orders(text="", member_id=None, name_hints=(), order_ids=(), around=None, alimtalk_times=(), alimtalk_others=()):
    """문의 글(+이전 대화)에서 주문을 찾는다. 반환 {"match", "orders", "tried"} — order_json에 그대로 넣는다."""
    text = text or ""
    tried = []
    try:
        nos = [x for x in order_ids if x] + [x for x in ORDNO_RX.findall(text) if x not in order_ids]
        for no in nos[:2]:
            tried.append("order_no")
            o = by_order_no(no)
            if o:
                return {"match": "order_no", "orders": [o], "tried": tried}
        for no in list(dict.fromkeys(NP_RX.findall(text)))[:2]:
            tried.append("np_no")
            o, how = by_np_no(no, around)
            if o:
                return {"match": how, "orders": [o], "tried": tried}
        mids = [member_id] if member_id else []
        mids += [m for m in MEMBER_RX.findall(text) if m not in mids]
        for mid in mids[:2]:
            tried.append("member")
            os_ = by_member(mid, around)
            if os_:
                return {"match": "member_recent", "orders": os_, "tried": tried}
        for pm in list(PHONE_RX.finditer(text))[:2]:
            phone = "".join(pm.groups())
            for name in name_candidates(text, pm, name_hints):
                tried.append("name_phone")
                os_, who = by_name_phone(name, phone, around, days=LONG_LOOK_DAYS if LONG_LOOK_RX.search(text) else 89)
                if os_:
                    return {"match": f"name_phone_{who}", "orders": os_, "tried": tried}
            if not name_candidates(text, pm, name_hints):
                tried.append("phone_kakaopay")
                os_ = by_phone_kakaopay(phone, around)
                if os_:
                    return {"match": "phone_kakaopay", "orders": os_, "tried": tried}
        if DEPOSIT_RX.search(text) and not PHONE_RX.search(text):
            for name in name_candidates(text, None, name_hints):
                tried.append("name_cash")
                os_ = by_name_cash(name, around)
                if os_:
                    return {"match": "name_cash", "orders": os_, "tried": tried}
        if alimtalk_times:
            tried.append("alimtalk_time")
            os_ = by_alimtalk_times(alimtalk_times, around, others_ms=alimtalk_others)
            if os_:
                return {"match": "alimtalk_time", "orders": os_, "tried": tried}
        if not member_id and SHIP_ASK_RX.search(text):
            for name in name_candidates(text, None, name_hints):
                tried.append("name_only")
                os_ = by_name_only(name, around)
                if len(os_) == 1:
                    return {"match": "name_only", "orders": os_, "tried": tried, "name_only_count": 1}
                if len(os_) > 1:
                    tried.append(f"name_only_{len(os_)}건_동명·여러주문")
                    break
        if member_id:
            return {"match": "member_no_orders", "orders": [], "tried": tried}
        return {"match": "none", "orders": [], "tried": tried}
    except c24.TokenExpired:
        return {"match": "error:token_expired", "orders": [], "tried": tried}
    except (c24.ApiError, KeyError, ValueError) as e:
        return {"match": "error:" + type(e).__name__, "orders": [], "tried": tried}


def _brief(res):
    """시험 출력용: 건수·방식·필드 유무만(값 없음)."""
    os_ = res.get("orders") or []
    o = os_[0] if os_ else {}
    it = (o.get("items") or [{}])[0]
    has = {k: bool(it.get(k)) for k in ("product_name", "status_text", "shipped_date", "tracking_no")}
    has["payment_method_name"] = bool(o.get("payment_method_name"))
    return {"match": res.get("match"), "n_orders": len(os_), "n_items": len(o.get("items") or []), "fields_present": has,
            "tried": res.get("tried")}


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 2:
        print(__doc__)
        sys.exit(0)
    kind = a[0]
    if kind == "order":
        r = find_orders(order_ids=(a[1],))
    elif kind == "np":
        r = find_orders(text=a[1])
    elif kind == "member":
        r = find_orders(member_id=a[1])
    elif kind == "namephone":
        r = find_orders(text=f"{a[1]} {a[2]}")
    else:
        print(__doc__)
        sys.exit(0)
    print("[lookup]", kind, json.dumps(_brief(r), ensure_ascii=False))
