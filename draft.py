# -*- coding: utf-8 -*-
"""AI 답변 초안 (claude -p 또는 xAI Grok API, config.DRAFTER)."""
import datetime as dt
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

import brand
import config
import store

CH_NAME = {"cafe24": "자사몰(카페24) 게시판", "naverpay": "네이버페이(자사몰 주문형)", "kakao": "카카오톡 채널 1:1 채팅",
           "coupang": "쿠팡 상품 문의(Wing)", "esm": "G마켓·옥션 상품 문의(ESM)",
           "smartstore": "네이버 스마트스토어 문의(브랜드B)", "coupang2": "쿠팡 문의(브랜드B, 2번 판매자 계정)"}
FATAL_RX = re.compile(r"usage limit|hit your (?:\w+ )?limit|weekly limit|rate limit|quota|out of credits|credit balance|not logged in|/login|invalid api key|authentication", re.I)
WEEK = "월화수목금토일"

DRAFT_INSTR = """[지시]
너는 {brand} CS 담당자다. 위 규칙집의 말투 가이드를 따르고, 사실·정책은 규칙집과 정책확정.txt에 있는 것만 쓴다. 둘이 충돌하면 정책확정.txt를 따르고, 정책확정 뒤에 붙은 운영자 추가 규칙은 그보다도 먼저 따른다.
- 주문 조회값이 주어지면 그 값(상품·옵션·수량·상태·출고일·배송완료일·택배사·반품 기한)을 그대로 쓴다. 조회값이 없으면 주문번호 확인을 요청한다.
- 출처 없는 숫자·기간·금액을 지어내지 않는다. 모르는 것은 unknowns 에 적고 ask_owner 로 표시한다.
- 환불·무상·면제처럼 돈이 걸린 약속은 쓰지 않고 risk 에 money 를 넣는다(사람 승인 카드로 간다).
- 처리 기록이 없는 완료 문장('~해 드렸어요')과 약속('~해 드릴게요')을 쓰지 않는다.
""".replace("{brand}", "우리 브랜드")

CHANNEL_RULES = """[채널 규칙]
공통
- 전화 상담·전화 회신을 약속하지 않는다. 고객이 통화를 요청하면 글로 바로 답한다.
- 이모지·과장 표현을 쓰지 않는다.
카페24 게시판
- 첫 줄 인사, 마지막 줄 맺음말. 비밀글에는 비밀 답글로.
쿠팡
- 2000자 이내. 외부 연락처·링크를 쓰지 않는다.
스마트스토어
- 1000자 이내.
"""

BRAND_B_INSTR = """[지시]
너는 {brand} CS 담당자다. 위 규칙집의 말투 가이드를 따르고, 사실·정책은 규칙집과 정책확정.txt에 있는 것만 쓴다. 둘이 충돌하면 정책확정.txt를 따르고, 정책확정 뒤에 붙은 운영자 추가 규칙은 그보다도 먼저 따른다.
- 주문 조회값이 주어지면 그 값(상품·옵션·수량·상태·출고일·배송완료일·택배사·반품 기한)을 그대로 쓴다. 조회값이 없으면 주문번호 확인을 요청한다.
- 출처 없는 숫자·기간·금액을 지어내지 않는다. 모르는 것은 unknowns 에 적고 ask_owner 로 표시한다.
- 환불·무상·면제처럼 돈이 걸린 약속은 쓰지 않고 risk 에 money 를 넣는다(사람 승인 카드로 간다).
- 처리 기록이 없는 완료 문장('~해 드렸어요')과 약속('~해 드릴게요')을 쓰지 않는다.
""".replace("{brand}", "우리 브랜드")

BRAND_B_CHANNEL_RULES = """[채널 규칙]
공통
- 전화 상담·전화 회신을 약속하지 않는다. 고객이 통화를 요청하면 글로 바로 답한다.
- 이모지·과장 표현을 쓰지 않는다.
카페24 게시판
- 첫 줄 인사, 마지막 줄 맺음말. 비밀글에는 비밀 답글로.
쿠팡
- 2000자 이내. 외부 연락처·링크를 쓰지 않는다.
스마트스토어
- 1000자 이내.
"""



OUTPUT_FMT = """[출력 형식]
위 문의 각각에 대해 객체 1개씩, JSON 배열만 출력한다(설명·코드블록 금지):
[{"id": "문의 id 그대로", "category": "C01~C14", "risk": ["money"|"exchange_order"|"complaint"|"b2b"|"unknown_fact"|"ask_owner"], "owner_actions": ["운영자 할 일"], "unknowns": ["AI 판단: …"], "draft": "고객에게 보낼 답변 전문", "split": null}]"""


_DEC = json.JSONDecoder(strict=False)


def parse_array(out):
    """(mode, list). mode: strict / comma_fix / obj_recover / noarray / fail"""
    t = out or ""
    m = re.search(r"```(?:json|JSON)?\s*(\[.*?\])\s*```", t, re.S)
    if m:
        t = m.group(1)
    m = re.search(r"\[\s*\{", t)
    if not m:
        return "noarray", []
    s = t[m.start():]
    try:
        v, _ = _DEC.raw_decode(s)
        if isinstance(v, list):
            return "strict", v
    except Exception:
        pass
    j = s.rfind("]")
    s1 = s[:j + 1] if j != -1 else s
    s2 = re.sub(r'\}\s*\{\s*"id"\s*:', '},{"id":', s1)
    s2 = re.sub(r'(["\]\d]|null|true|false)\s*,\s*([\]\}])', r"\1\2", s2)
    try:
        v, _ = _DEC.raw_decode(s2)
        if isinstance(v, list):
            return "comma_fix", v
    except Exception:
        pass
    objs = []
    starts = [mm.start() for mm in re.finditer(r'\{\s*"id"\s*:', s1)]
    for k, st in enumerate(starts):
        en = starts[k + 1] if k + 1 < len(starts) else len(s1)
        try:
            o, _ = _DEC.raw_decode(s1[st:en].strip())
            if isinstance(o, dict):
                objs.append(o)
        except Exception:
            pass
    return ("obj_recover", objs) if objs else ("fail", [])


def _strlist(v):
    if isinstance(v, str):
        v = [v] if v.strip() else []
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if str(x).strip()]


def validate(arr, ids):
    """초안 JSON 검증: category/risk/owner_actions/unknowns/draft"""
    ids = set(ids)
    good, info = {}, {"bad": [], "extra": [], "dup": [], "cat_invalid": [], "risk_dropped": []}
    for o in arr:
        if not isinstance(o, dict):
            info["bad"].append("?")
            continue
        i = str(o.get("id", "")).strip()
        if i not in ids:
            info["extra"].append(i)
            continue
        if i in good:
            info["dup"].append(i)
            continue
        d = o.get("draft")
        if not isinstance(d, str) or not d.strip():
            info["bad"].append(i)
            continue
        cat = str(o.get("category", "")).strip().upper()[:3]
        if cat not in config.CATEGORIES:
            info["cat_invalid"].append(i)
            cat = "C14"
        risk_in = _strlist(o.get("risk"))
        risk = [r for r in risk_in if r in config.RISK_FLAGS]
        if len(risk) != len(risk_in):
            info["risk_dropped"].append(i)
        good[i] = {"id": i, "category": cat, "risk": risk, "owner_actions": _strlist(o.get("owner_actions")),
                   "unknowns": _strlist(o.get("unknowns")), "draft": d.strip(), "split": _split(o.get("split"))}
    return good, info


def _split(v):
    if not isinstance(v, dict):
        return None
    out = {k: (str(v.get(k)).strip()[:200] if isinstance(v.get(k), (str, int)) else "") for k in ("name", "phone", "address", "product")}
    try:
        mq = int(str(v.get("move_qty") or "1").strip())
    except ValueError:
        mq = 0
    out["move_qty"] = mq if 1 <= mq <= 9 else 0
    return out if any(out[k] for k in ("name", "phone", "address")) else None


RULES_FROM_CACHE = []


def _timed_read(p, sec=8):
    import threading
    box = {}
    def _w():
        try:
            box["s"] = open(p, encoding="utf-8").read()
        except BaseException as e:
            box["e"] = e
    t = threading.Thread(target=_w, daemon=True)
    t.start()
    t.join(sec)
    if t.is_alive():
        raise TimeoutError("규칙 파일 읽기 멈춤: " + os.path.basename(p))
    if "e" in box:
        raise box["e"]
    return box["s"]


def _read_rule(p, cp, label):
    for i in range(3):
        try:
            s = _timed_read(p)
            if not os.path.exists(cp) or open(cp, encoding="utf-8").read() != s:
                fd = os.open(cp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(s)
            return s
        except TimeoutError:
            break
        except OSError:
            if i < 2:
                subprocess.run(["/usr/bin/brctl", "download", p], capture_output=True, timeout=20)
                time.sleep(3)
    s = open(cp, encoding="utf-8").read()
    try:
        stale = os.stat(p).st_mtime > os.stat(cp).st_mtime
    except OSError:
        stale = True
    if stale:
        RULES_FROM_CACHE.append(label)
    return s


def load_rules(brand_name=None):
    """규칙 원본(RULES_DIR)을 읽고 data/rules_cache 사본을 갱신한다. 원본이 PermissionError(launchd TCC)일 때만 사본을 쓴다."""
    if brand_name == "brand_b" and getattr(config, "CS_BRAND", "brand_a") != "brand_b":
        return _load_rules_brand_b_in_brand_a()
    out = []
    os.makedirs(config.RULES_CACHE, mode=0o700, exist_ok=True)
    for p in (config.KB_PATH, config.POLICY_PATH):
        cp = os.path.join(config.RULES_CACHE, os.path.basename(p))
        out.append(_read_rule(p, cp, os.path.basename(p)))
    cat = _catalog_text()
    if cat:
        out[1] = out[1].rstrip() + "\n\n" + cat + "\n"
    add = os.path.join(config.DATA, "policy_additions.txt")
    if os.path.exists(add):
        a = open(add, encoding="utf-8").read().strip()
        if a:
            out[1] = out[1].rstrip() + "\n\n[운영자 지시로 추가된 규칙 — 위 정책확정과 다르면 이것이 우선]\n" + a + "\n"
    return out[0], out[1]


CATALOG_SKIP_RX = re.compile(r"콜라보|🔒|시크릿|협업|공동구매|배송비|교환 비용")


def _catalog_text():
    shop = getattr(config, "SHOP_URL", None)
    if not shop:
        return ""
    cp = os.path.join(config.DATA, "catalog.json")
    try:
        cache = json.load(open(cp, encoding="utf-8"))
    except Exception:
        cache = {}
    if time.time() - float(cache.get("t") or 0) > getattr(config, "CATALOG_TTL_SEC", 6 * 3600):
        try:
            import collect_cafe24
            allp = collect_cafe24.api_get("products", {"limit": 100, "display": "T", "selling": "T",
                                                       "fields": "product_no,product_name,price,sold_out"}).get("products", [])
            names = {p["product_no"]: p["product_name"] for p in allp}
            ps = [p for p in allp if float(p.get("price") or 0) > 0 and not CATALOG_SKIP_RX.search(p.get("product_name") or "")]
            for p in ps:
                if "추가구매" not in p["product_name"]:
                    a = collect_cafe24.api_get(f"products/{p['product_no']}/additionalproducts").get("additionalproduct") or {}
                    p["add"] = [names.get(n, str(n)) for n in (a.get("additional_products") or [])]
                    vs = collect_cafe24.api_get(f"products/{p['product_no']}/variants",
                                                {"fields": "options,additional_amount,display,selling"}).get("variants", [])
                    p["opts"] = [" ".join(str(x.get("value")) for x in (v.get("options") or []))
                                 + (f" (+{int(float(v.get('additional_amount') or 0)):,}원)" if float(v.get("additional_amount") or 0) else "")
                                 for v in vs if v.get("display") == "T" and v.get("selling") == "T" and v.get("options")]
            cache = {"t": time.time(), "products": ps}
            with open(cp, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception:
            pass
    ps = cache.get("products") or []
    if not ps:
        return ""
    lines = ["[판매 중인 상품 — 카페24 실시간 목록. 상품이 있는지·어떤 구성(옵션)으로 살 수 있는지·따로 살 수 있는지·가격은 이 목록으로 답한다. 추가구성상품에 없어도 선택 옵션에 있으면 그 옵션으로 안내한다. 목록에 있는 상품을 '확인 후 안내'로 미루지 않는다. 단 '○○ 추가구매' 상품은 본품과 같은 주문에서만 함께 사는 추가구성상품이라, 예전에 본품을 산 고객이 하나 더 사고 싶다고 하면 추가구매 상품·가격을 안내하지 않고 본품으로 안내한다. 링크는 자사몰·카카오 문의에만 이 주소 그대로 쓰고, 쿠팡·ESM·네이버페이 문의에는 쓰지 않는다]"]
    for p in ps:
        ln = f"- {p['product_name']} | {int(float(p['price'])):,}원 | {shop}/product/detail.html?product_no={p['product_no']}"
        if p.get("sold_out") == "T":
            ln += " | 품절"
        if p.get("opts"):
            ln += " | 선택 옵션: " + " / ".join(p["opts"])
        if p.get("add"):
            ln += " | 이 상품 화면의 추가구성상품: " + ", ".join(str(x) for x in p["add"])
        lines.append(ln)
    return "\n".join(lines)


def _load_rules_brand_b_in_brand_a():
    out = []
    os.makedirs(config.BRAND_B_RULES_CACHE, mode=0o700, exist_ok=True)
    for p in (config.BRAND_B_KB_PATH, config.BRAND_B_POLICY_PATH):
        cp = os.path.join(config.BRAND_B_RULES_CACHE, os.path.basename(p))
        out.append(_read_rule(p, cp, "brand_b/" + os.path.basename(p)))
    return out[0], out[1]


def _order_block(row):
    oj = row.get("order_json") or {}
    if not oj:
        return "(조회값 없음)"
    if oj.get("match") == "smartstore":
        return "(자사몰 주문 조회값 없음: 스마트스토어 " + ("상품문의" if oj.get("kind") == "qna" else "고객문의") + (
            f", 네이버 주문번호 {oj.get('order_id')})" if oj.get("order_id") else ", 주문번호 없음)")
    if oj.get("match") == "market":
        return (f"(자사몰 주문 조회값 없음: {'쿠팡' if oj.get('market') == 'coupang' else 'G마켓·옥션'} 주문"
                + (f", 마켓 주문번호 {oj.get('market_order_no')})" if oj.get("market_order_no") else ", 주문번호 없는 상품 문의)"))
    if row["channel"] == "kakao":
        if not oj.get("orders"):
            return "(조회값 없음: 대화에서 주문번호·네이버페이 주문번호·이름+휴대폰을 찾지 못함)"
        return json.dumps(_krify({"match": oj.get("match"), "orders": oj.get("orders")}), ensure_ascii=False, indent=1)
    keep = {k: v for k, v in oj.items() if k not in ("np_product_order_no",)}
    return json.dumps(_krify(keep), ensure_ascii=False, indent=1)


def _kr_date(v):
    """'2026-09-28T09:41:21+09:00' → '9월 28일(월) 09:41' (고객 답변에 ISO 날짜가 그대로 나가지 않게)"""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})\S*)?", v)
    if not m:
        return v
    d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return f"{d.month}월 {d.day}일({WEEK[d.weekday()]})" + (f" {m.group(4)}:{m.group(5)}" if m.group(4) else "")


def _krify(o):
    if isinstance(o, dict):
        return {k: _krify(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_krify(v) for v in o]
    return _kr_date(o) if isinstance(o, str) else o


WIKI_HEAD_RX = re.compile(r"^### \[(W\d{2})\]\s*(.+?)\s*$", re.M)
LAST_WIKI_ROUTES = {}


def wiki_pages(kb):
    heads = list(WIKI_HEAD_RX.finditer(kb or ""))
    out = []
    for i, m in enumerate(heads):
        body = kb[m.start(): heads[i + 1].start() if i + 1 < len(heads) else len(kb)]
        sep = re.search(r"^={10,}", body, re.M)
        body = body[: sep.start()] if sep else body
        t = re.search(r"^트리거:[ \t]*(.*)$", body, re.M)
        rx = None
        if t and t.group(1).strip():
            try:
                rx = re.compile(re.sub(r"\s+", "", t.group(1)))
            except re.error:
                rx = None
        out.append((m.group(1), m.group(2), rx, body.rstrip()))
    return out


def wiki_route(kb, row, top=3, pages=None):
    text = re.sub(r"\s+", "", (row.get("title") or "") + (row.get("body") or ""))
    oj = row.get("order_json") or {}
    if isinstance(oj, str):
        try:
            oj = json.loads(oj)
        except ValueError:
            oj = {}

    ctx = re.sub(r"\s+", "", " ".join(c.get("text") or "" for c in ((oj.get("kakao") or {}).get("context") or [])[-8:]
                                     if c.get("who") == "고객"))
    hits = []
    for pid, title, rx, _ in (pages if pages is not None else wiki_pages(kb)):
        n = (2 * sum(len(m.group(0)) for m in rx.finditer(text)) + sum(len(m.group(0)) for m in rx.finditer(ctx))) if rx else 0
        if n:
            hits.append((n, pid, title))
    hits.sort(key=lambda x: -x[0])
    return [(p, t) for _, p, t in hits[:top]]


def _wiki_line(route, soft=False):
    if not route:
        return ("" if soft else "\n[해당 위키] 트리거에 걸린 페이지 없음 — 규칙집 유형별 위키에서 이 문의에 맞는 페이지를 직접 찾아 따른다.")
    if soft:
        return ("\n[참고 위키] " + " / ".join(f"{p} {t}" for p, t in route)
                + " — 이 유형의 금지·운영자가 고친 것을 어기지 않았는지 확인용. 답은 앞 대화·조회값·규칙집 전체를 보고 쓴다.")
    return ("\n[해당 위키] " + " / ".join(f"{p} {t}" for p, t in route)
            + " — 이 페이지의 답·금지 사항을 먼저 따른다(문의 내용과 안 맞으면 맞는 페이지를 직접 찾는다).")


def _proc_block(rows, asof):
    if not getattr(config, "BRAND_A_OPS_ENABLED", True):
        return {}
    try:
        import proc_facts
        con = store.connect()
        return {r["id"]: proc_facts.block(con, r, asof) for r in rows}
    except Exception:
        return {}


EXAMPLES_N = int(os.environ.get("CS_DRAFT_EXAMPLES", getattr(config, "DRAFT_EXAMPLES_N", 0)))
EXAMPLES_DAYS = 120


def _ex_text(body, oj):
    k = (oj or {}).get("kakao") or {}
    ctx = " ".join(str(c.get("text") or "") for c in (k.get("context") or [])[-3:])
    return (ctx + " " + str(body or ""))[-500:]


def _grams(t):
    t = re.sub(r"\s+", "", str(t or ""))
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _mask(t):
    """예시 속 다른 고객 정보(이름·전화·주소·송장·주문번호)는 가린다 — 베껴 쓰는 사고 방지."""
    t = str(t or "")
    t = re.sub(r"(?m)^(\s*(?:성함|이름|받는\s*분|연락처|휴대폰|전화|주소|상세주소)\s*[:：]?).*$", r"\1 (가림)", t)
    t = re.sub(r"01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}", "(전화 가림)", t)
    t = re.sub(r"\d+\s*동\s*\d+\s*호", "(주소 가림)", t)
    t = re.sub(r"\d{8,}", "(번호 가림)", t)
    t = re.sub(r"\d{4,}-\d{4,}", "(번호 가림)", t)
    return t


def _examples(rows, now=None):
    """문의마다 그 시각 이전에 보낸 답 중 가장 비슷한 EXAMPLES_N개 → {id: 블록}. 회귀 시험도 문의 시각 이전만 보므로 정답이 새지 않는다."""
    if not EXAMPLES_N:
        return {}
    import sqlite3
    try:
        con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True, timeout=20)
        lo = (dt.datetime.now() - dt.timedelta(days=EXAMPLES_DAYS)).strftime("%Y-%m-%d")
        cand = con.execute("SELECT id, channel, created_at, body, order_json, final_text FROM inquiries WHERE status='sent'"
                           " AND final_text IS NOT NULL AND length(final_text) > 20 AND created_at >= ? ORDER BY created_at", (lo,)).fetchall()
        owner = {x[0] for x in con.execute("SELECT DISTINCT inquiry_id FROM events WHERE kind IN ('sent','rewritten','edited') AND inquiry_id IS NOT NULL")}
        con.close()
    except Exception:
        return {}
    pool = []
    for iid, ch, at, body, oj, ft in cand:
        try:
            oj = json.loads(oj) if oj else {}
        except Exception:
            oj = {}
        pool.append((iid, ch, str(at), _grams(_ex_text(body, oj)), _mask(body), _mask(ft), iid in owner))
    out = {}
    for r in rows:
        g = _grams(_ex_text(r.get("body"), r.get("order_json")))
        if len(g) < 2:
            continue
        cut = str(r.get("created_at") or "9999")
        sc = []
        for iid, ch, at, gg, body, ft, own in pool:
            if iid == r["id"] or at >= cut or not gg:
                continue
            j = len(g & gg) / len(g | gg)
            sc.append((j + (0.03 if ch == r["channel"] else 0) + (0.05 if own else 0), body, ft))
        sc.sort(key=lambda x: -x[0])
        top = [x for x in sc[:EXAMPLES_N] if x[0] >= 0.08]
        if top:
            out[r["id"]] = ("\n[비슷한 문의에 실제로 보낸 답] (참고용. 금액·날짜·이름·송장·주문번호는 베끼지 말고 이번 조회값을 쓴다)\n"
                            + "\n".join(f"({i + 1}) 고객: {b[:200]}\n    보낸 답: {f[:700]}" for i, (_, b, f) in enumerate(top))
                            + "\n→ 이번 문의도 같은 처리 단계라면 위 답처럼 할 일(접수·수거 방법·결제 링크·배송비 안내·고를 것 질문)을 빠뜨리지 말고 확정해서 쓴다."
                              " '확인 후 안내드릴게요'로 미루지 않는다. 이전 대화에서 고객이 이미 답한 것은 다시 묻지 않는다.")
    return out


def build_prompt(kb, policy, rows, now=None, brand_name="brand_a"):
    try:
        import ship_facts as _sf
        _sf.CUTOFF = now
    except Exception:
        pass
    global CARE_CUTOFF
    CARE_CUTOFF = now
    proc = _proc_block(rows, now) if brand_name != "brand_b" else {}
    now = now or dt.datetime.now()
    ch_rules, instr = (BRAND_B_CHANNEL_RULES, BRAND_B_INSTR) if brand_name == "brand_b" else (CHANNEL_RULES, DRAFT_INSTR)
    pages = wiki_pages(kb)
    routes = {r["id"]: wiki_route(kb, r, pages=pages) for r in rows} if pages else {}
    LAST_WIKI_ROUTES.clear()
    LAST_WIKI_ROUTES.update({k: [p for p, _ in v] for k, v in routes.items()})
    if pages and getattr(config, "KB_SELECTIVE", False) and all(routes.values()):
        want = {p for v in routes.values() for p, _ in v}
        common = kb[: kb.find("### [W")]
        kb = common.rstrip() + "\n\n" + "\n\n".join(b for pid, _, _, b in pages if pid in want) + "\n"
    parts = ["[규칙집 시작]", kb.strip(), "[규칙집 끝]", "",
             "[정책확정 시작 — 규칙집과 충돌하면 이 파일이 우선]", policy.strip(), "[정책확정 끝]", "",
             ch_rules, "", instr, "", f"[문의 목록] 총 {len(rows)}건"]
    exs = _examples(rows, now)
    for r in rows:
        oj = r.get("order_json") or {}
        extra = ""
        if r["channel"] == "cafe24":
            art = oj.get("article") or {}
            extra = f"\n비밀글: {'예' if art.get('secret') == 'T' else '아니오'} / 첨부 {art.get('attach_count', 0)}개"
        elif r["channel"] == "naverpay":
            extra = f"\n네이버페이 문의유형: {oj.get('np_type') or ''} / 문의 상품: {oj.get('np_product_name') or ''}"
        elif r["channel"] in ("coupang", "esm", "coupang2"):
            mk = "쿠팡" if r["channel"] in ("coupang", "coupang2") else ("G마켓" if oj.get("site") == "GMARKET" else "옥션")
            extra = (f"\n마켓: {mk} / 문의유형: {oj.get('inquiry_type') or ''} / 상품: {oj.get('product') or ''}"
                     f" / 마켓 주문번호: {oj.get('market_order_no') or '없음'}"
                     + (f" / 비밀글: {'예' if oj.get('secret') else '아니오'}" if r["channel"] == "esm" else ""))
        elif r["channel"] == "smartstore":
            extra = (f"\n종류: {'상품문의' if oj.get('kind') == 'qna' else '고객문의'} / 문의유형: {oj.get('category') or ''}"
                     f" / 상품: {oj.get('product') or ''}" + (f" / 옵션: {oj.get('option')}" if oj.get("option") else ""))
        elif r["channel"] == "kakao":
            parts.append(_kakao_block(r) + _careform_facts(r, brand_name) + _care_facts(r, brand_name) + _return_facts(r, brand_name) + _ship_facts(r, brand_name, proc.get(r["id"], "")) + proc.get(r["id"], "") + exs.get(r["id"], "") + _oednote(r, brand_name)
                         + (_wiki_line(routes.get(r["id"]), soft=brand_name != "brand_b") if pages else ""))
            continue
        parts.append(f"\n--- 문의 ---\nid: {r['id']}\nchannel: {CH_NAME.get(r['channel'], r['channel'])}\n문의일시: {r.get('created_at')}"
                     f"{extra}\n제목: {r.get('title') or ''}\n본문: {r.get('body') or ''}\n[주문 조회값]\n{_order_block(r)}" + _care_facts(r, brand_name) + _return_facts(r, brand_name) + _ship_facts(r, brand_name, proc.get(r["id"], "")) + proc.get(r["id"], "") + exs.get(r["id"], "") + _oednote(r, brand_name)
                     + (_wiki_line(routes.get(r["id"]), soft=brand_name != "brand_b") if pages else ""))
    parts += ["", f"[오늘] {now:%Y-%m-%d}({WEEK[now.weekday()]}) {now:%H:%M} 기준", "", OUTPUT_FMT]
    return "\n".join(parts) + "\n"


CARE_NAME_RX = re.compile(r"보증\s*플랜")


def _days_before(r, n):
    t = (r.get("created_at") or store.now())[:19].replace("T", " ")
    try:
        return (dt.datetime.fromisoformat(t) - dt.timedelta(days=n)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "2000-01-01"


CARE_CUTOFF = None


def _act_status_at(con, aid, cut):
    """cut 시각 이전 마지막 처리카드 이벤트로 본 그때 상태(없으면 None)."""
    st = None
    for t, kind, det in con.execute("SELECT t, kind, detail FROM events WHERE kind IN ('action_prepared','action_queued','action_submitted') "
                                    "AND t <= ? AND detail LIKE ? ORDER BY seq", (cut, f'%"aid": {aid},%')).fetchall():
        try:
            d = json.loads(det or "{}")
        except Exception:
            continue
        if d.get("aid") != aid:
            continue
        st = d.get("status") or {"action_queued": "queued", "action_submitted": "verified" if d.get("verified") else "submitted"}.get(kind, st)
    return st


def care_state(r):
    if brand.is_brand_b(r) or r.get("channel") not in ("kakao", "cafe24", "naverpay"):
        return None
    cut = CARE_CUTOFF.strftime("%Y-%m-%d %H:%M:%S") if CARE_CUTOFF else None
    try:
        con = store.connect()
        if r["channel"] == "kakao":
            room = ":".join(str(r["id"]).split(":")[:2])
            ids = [x[0] for x in con.execute("SELECT id FROM inquiries WHERE id LIKE ? AND created_at >= datetime(?, '-14 day') AND created_at <= ?",
                                             (room + ":%", r.get("created_at") or store.now(), cut or "9999")).fetchall()] or [r["id"]]
        else:
            ids = [r["id"]]
        q = ",".join("?" * len(ids))
        pays = [dict(x) for x in con.execute(f"SELECT order_id, amount, qty, created_at FROM pay_orders WHERE kind='warranty' AND test=0 AND inquiry_id IN ({q}) "
                                             "AND created_at >= datetime(?, '-7 day') AND created_at <= ? ORDER BY created_at DESC", ids + [r.get("created_at") or store.now(), cut or "9999"]).fetchall()]
        if not pays:
            for x in con.execute(f"SELECT order_json FROM inquiries WHERE id IN ({q})", ids).fetchall():
                try:
                    os_ = (json.loads(x[0] or "{}") or {}).get("orders") or []
                except Exception:
                    os_ = []
                for o in os_:
                    its = o.get("items") or []
                    pd = (o.get("payment_date") or o.get("order_date") or "").replace("T", " ")[:19]
                    if its and all(CARE_NAME_RX.search(i.get("product_name") or "") for i in its) and pd and pd >= _days_before(r, 7) and (not cut or pd <= cut):
                        pays.append({"order_id": o.get("order_id"), "amount": o.get("payment_amount") or o.get("actual_payment_amount"),
                                     "created_at": (o.get("payment_date") or o.get("order_date") or "").replace("T", " ")[:16]})
        if not pays:
            return None
        p = pays[0]
        acts = {}
        for a in con.execute(f"SELECT aid, kind, status, params, summary, updated_at FROM actions WHERE kind IN ('reship','pickup') AND inquiry_id IN ({q}) "
                             "AND created_at >= datetime(?, '-1 day') AND created_at <= ? ORDER BY aid", ids + [str(p.get("created_at") or "2000-01-01")[:19], cut or "9999"]).fetchall():
            a = dict(a)
            if cut and (a.get("updated_at") or "") > cut:
                a["status"] = _act_status_at(con, a["aid"], cut)
                a["params"] = "{}"
                if not a["status"]:
                    continue
            acts[a["kind"]] = a
        og = {}
        for a in acts.values():
            try:
                og = (json.loads(a["params"] or "{}") or {}).get("orig") or og
            except Exception:
                pass
        sts = {k: a["status"] for k, a in acts.items()}
        asks = store.kv_get(con, "pay_asks", {}) or {}
        ask = next((asks[i] for i in ids if i in asks and not asks[i].get("expired")
                    and (not cut or str(asks[i].get("asked_at") or "") <= cut)), None)
        con.close()
    except Exception:
        return None

    seen, n_pay, total, units = set(), 0, 0, 0
    for x in pays:
        if x.get("order_id") in seen:
            continue
        seen.add(x.get("order_id"))
        n_pay += 1
        try:
            total += int(float(x.get("amount") or 0))
        except (TypeError, ValueError):
            pass
        try:
            units += max(1, int(x.get("qty") or 1))
        except (TypeError, ValueError):
            units += 1
    return {"order4": str(p.get("order_id") or "")[-4:], "amount": p.get("amount"), "at": str(p.get("created_at") or "")[5:16],
            "orig": og, "acts": sts, "ask": ask, "n_pay": n_pay, "total": total, "units": units,
            "orders4": [str(o)[-4:] for o in seen if o]}


def _careform_facts(r, brand_name):
    if brand_name == "brand_b" or r.get("channel") == "warrantyform":
        return ""
    try:
        import care_form
        import store
        texts = " ".join([r.get("title") or "", r.get("body") or ""]
                         + [c.get("text") or "" for c in (((r.get("order_json") or {}).get("kakao") or {}).get("context") or [])
                            if c.get("who") == "고객"])
        phones = {m.replace("-", "").replace(" ", "") for m in re.findall(r"01[016789][-\s]?\d{3,4}[-\s]?\d{4}", texts)}
        if not phones:
            return ""
        con = store.connect()
        rows = con.execute("SELECT c.*, i.body FROM care_cases c JOIN inquiries i ON i.id = c.inquiry_id"
                           " WHERE c.created_at >= datetime('now', 'localtime', '-14 day') ORDER BY c.created_at DESC").fetchall()
        out = []
        for c in rows:
            m = re.search(r"연락처: *([0-9]+)", c["body"] or "")
            if not m or m.group(1) not in phones:
                continue
            state_kr = {"wait_deposit": "입금 대기(확인되면 봇이 발송·수거 등록)", "free_review": "무상 교환 검토 중",
                        "card": "운영자 확인 대기", "received": "접수됨", "done": "처리 완료"}.get(c["state"], c["state"])
            out.append(f"- {c['created_at'][:16]} 신청: {c['option']} {c['form']} {c['qty']}개 / 주문번호 {c['order_no'] or '미확인'}"
                       f" / 사진 판독 {c['verdict'] or '전'} / 상태: {state_kr}")
            if len(out) >= 2:
                break
        if not out:
            return ""
        return ("\n[보증플랜 폼 신청 현황] (신청 페이지로 이미 접수됨 — 여기 있는 정보는 다시 묻지 않는다)\n" + "\n".join(out))
    except Exception as e:
        return f"\n[보증플랜 폼 신청 현황 — 조회 실패: {type(e).__name__}]"


def _care_facts(r, brand_name):
    if brand_name == "brand_b":
        return ""
    st = care_state(r)
    if not st:
        return ""
    og, acts = st["orig"], st["acts"]
    if og.get("status") == "one":
        orig = f"찾음 — {og.get('short') or ''}"
    elif og.get("status"):
        orig = f"못 찾음 — {og.get('short') or ''}"
    else:
        orig = "아직 확인 전"
    done = [k for k, v in acts.items() if v in ("submitted", "verified")]
    if not og.get("status") and done:
        orig = "이미 등록에 쓴 주문 기준(따로 묻지 않음)"
    lab = {"reship": "새 제품 발송", "pickup": "파손품 회수"}
    if done and len(done) == len(acts):
        reg = "등록됨(창고) — " + "·".join(lab[k] for k in ("reship", "pickup") if k in done)
    elif any(v in ("aborted", "cancelled") for v in acts.values()) and not done:
        reg = "운영자가 취소함 — 접수 약속 ✗(owner_actions 에 운영자: 보증플랜 처리 방법 확인)"
    elif any(v == "queued" for v in acts.values()):
        reg = "다음 영업일 오전에 창고 등록 예정(오후 3시 마감 지남)"
    elif og.get("status") and og.get("status") != "one":
        reg = "아직 안 됨 — 원래 주문 확인되면 봇이 바로 등록"
    else:
        reg = "아직 안 됨"
    ask = st["ask"]
    asked = ("원래 주문 정보 물어봄" if ask.get("need") == "orig" else "받은 제품 종류 물어봄") if ask else "없음"
    amt = f"{int(st['amount']):,}원 " if str(st.get("amount") or "").replace(".", "").isdigit() else ""
    if (st.get("n_pay") or 0) > 1:
        pay_line = (f"보증플랜 {st['n_pay']}건 모두 결제 확인됨 — 합계 {st['total']:,}원, 제품 {st['units']}개분"
                    f"(결제 주문 끝 {'·'.join(sorted(st.get('orders4') or []))}, 마지막 {st['at']})")
    else:
        pay_line = f"보증플랜 {amt}결제 확인됨(결제 주문 끝 {st['order4']}, {st['at']})"
    return (f"\n[보증플랜 처리 상태 — 봇 실제 기록. 이 블록이 [주문 조회값]·'조회값 없으면 주문번호 요청' 규칙보다 우선]"
            f"\n결제: {pay_line}"
            f"\n원래 주문(고객이 쓰던 제품을 산 주문): {orig}"
            f"\n  봇이 조회한 곳: 자사몰(회원·이름+휴대폰·주문번호), 창고 출고 90일(자사몰·스마트스토어·쿠팡 판매자배송·G마켓·옥션) / 못 보는 곳: 쿠팡 로켓배송"
            f"\n재발송·수거 등록: {reg}"
            f"\n고객에게 따로 물은 것: {asked}"
            "\n[보증플랜 답 규칙]"
            "\n- 결제는 확인됐으니 결제 링크·금액을 다시 안내하지 않는다."
            "\n- 결제 건수·합계는 위 '결제' 줄이 전부다. 고객이 말한 제품 개수가 위 '제품 N개분' 이하이면 '나머지 1개분 한 번 더 결제'·추가 결제를 안내하지 않고 'N건(합계 ○원) 모두 확인됐습니다'로 쓴다."
            "\n- 원래 주문을 찾았으면 주문번호·성함·휴대폰을 묻지 않는다."
            "\n- '새 제품 발송과 파손품 회수를 동시에 접수했습니다'(완료형)는 재발송·수거 등록이 '등록됨'일 때만 쓴다. 아직이면 '확인되는 대로 새 제품 발송과 파손품 회수를 동시에 접수해 드릴게요'처럼 쓴다."
            "\n- 원래 주문을 못 찾았을 때만 주문번호, 또는 구매하신 곳(쿠팡·스마트스토어·G마켓 등)과 주문하신 분 성함을 묻는다. 고객이 이미 알려 준 정보는 다시 묻지 않고 빠진 것만 묻는다(이미 준 구매처·성함으로 못 찾았으면 그 구매처 주문번호나 주문내역 화면 캡처를 부탁)."
            "\n- owner_actions 에는 '봇: 보증플랜 원래 주문 확인 후 재발송·수거 등록'처럼 봇 일로 쓴다(봇이 자동으로 한다).")


def _oednote(r, brand_name):
    try:
        import oednote
        out = oednote.block(r, brand_name)
        if out:
            oednote.LAST_ROUTES[r["id"]] = [p for p, _ in oednote.route(r)]
        return out
    except Exception:
        return ""


def _ship_facts(r, brand_name, proc_text=""):
    try:
        import ship_facts
        return ship_facts.block(r, brand_name, proc_text)
    except ImportError:  # shipping lookup module not included in the public release
        return ""
    except Exception as e:
        return f"\n[출고·배송 실제 조회 — 실패: {type(e).__name__}]"


def _return_facts(r, brand_name):
    if brand_name not in ("brand_a", "brand_b"):
        return ""
    if brand_name == "brand_b" and getattr(config, "CS_BRAND", "brand_a") != "brand_b":
        return ""
    try:
        import return_facts
        return return_facts.block(r)
    except ImportError:  # return lookup module not included in the public release
        return ""
    except Exception as e:
        return f"\n[반품 진행 조회 — 실패: {type(e).__name__}]"


def _kakao_prev_block(r, k):
    chat_id = str(r.get("ext_id") or "").split(":")[0]
    created = str(r.get("created_at") or "")[:19]
    on = os.environ.get("CS_KAKAO_PREV_ON") == "1" or (getattr(config, "KAKAO_PREV_BLOCK", False) and os.environ.get("CS_KAKAO_PREV_OFF") != "1")
    if not chat_id or not created or not on:
        return ""
    cutoff = created
    first_at = str(((k.get("context") or [{}])[0]).get("at") or "")
    m = re.match(r"(\d{2})-(\d{2}) (\d{2}):(\d{2})", first_at)
    if m:
        cutoff = f"{created[:4]}-{m.group(1)}-{m.group(2)} {m.group(3)}:{m.group(4)}:00"
        if cutoff > created:
            cutoff = f"{int(created[:4]) - 1}{cutoff[4:]}"
    try:
        con = store.connect()
        try:
            rows = con.execute("select created_at, body, final_text from inquiries where channel='kakao' and ext_id like ? and status='sent' "
                               "and id != ? and created_at < ? and ifnull(final_text,'') != '' order by created_at desc limit 4",
                               (chat_id + ":%", r["id"], cutoff)).fetchall()
        finally:
            con.close()
    except Exception:
        return ""
    if not rows:
        return ""
    name = getattr(config, "BRAND_NAME", "브랜드A")
    lines = []
    for at, body, ft in reversed(rows):
        lines.append(f"[{str(at)[5:16]}] 고객: {str(body or '').strip()[:300]}")
        lines.append(f"[{str(at)[5:16]}] {name}: {str(ft or '').strip()[:500]}")
    return "\n[더 이전 대화 — 봇 기록, 오래된 순] (이미 안내한 것·이미 받은 정보는 여기도 본다)\n" + "\n".join(lines)


def _kakao_block(r):
    oj = r.get("order_json") or {}
    k = oj.get("kakao") or {}

    hide = () if os.environ.get("CS_KAKAO_AUTOFILTER_OFF") == "1" else ("자동응답", "기타")
    ctx = "\n".join(f"[{c.get('at')}] {c.get('who')}: {c.get('text')}" for c in (k.get("context") or []) if c.get("who") not in hide) or "(없음)"
    if k.get("context_truncated"):
        ctx = "(더 이전 대화는 불러오지 못함)\n" + ctx
    prev = _kakao_prev_block(r, k)
    if prev:
        ctx = prev.lstrip("\n") + "\n" + ctx
    pr = oj.get("photo_review")
    if pr and pr.get("parsed") is False:
        photo = f"(사진 {pr.get('files') or len(k.get('photos') or [])}장 받음 · 판독 실패 — 사진을 다시 요청하지 않는다, 판정 없이 답한다)"
    elif pr:
        photo = json.dumps({x: pr.get(x) for x in ("photo_findings", "judgment", "basis")}, ensure_ascii=False)
    elif k.get("photos"):
        photo = f"(사진 {len(k['photos'])}장, 판독 전)"
    else:
        photo = "(새 메시지에 사진 없음)"
    return (f"\n--- 문의 ---\nid: {r['id']}\nchannel: {CH_NAME['kakao']}\n문의일시: {r.get('created_at')}"
            f"\n[이전 대화] (오래된 순, 최대 {config.KAKAO_CONTEXT_N}개)\n{ctx}"
            f"\n[고객 새 메시지] (우리 마지막 답장 이후 {k.get('n_body_msgs') or ''}개)\n{r.get('body') or ''}"
            f"\n[사진 판독]\n{photo}\n[주문 조회값]\n{_order_block(r)}" + _kakao_buy_facts(r))


def _kakao_buy_facts(r):
    try:
        import kakao_buy
        f = kakao_buy.facts(r) if kakao_buy.enabled(r) else ""
    except Exception:
        return ""
    return ("\n" + f) if f else ""


PHOTO_PROMPT = """너는 브랜드A CS의 사진 판독 보조다.
작업 폴더의 고객 사진 파일 {files} 를 Read 도구로 하나씩 열어 본다. 이 파일들 말고 다른 파일·폴더는 열지 않는다.
[고객 메시지]
{body}
[판정 기준] 정책: 받자마자 불량(초기불량)·오배송과 제조불량은 무상 교환, 사용 중 파손은 보증플랜(유상) 안내. 판정은 제안이고 최종 결정은 운영자가 한다.
- 초기불량: 제조불량 포함. 사용 흔적 없이 처음부터 있던 결함으로 보임(힘 받은 자국 없이 깔끔하게 끊어진 연결부, 부품 들뜸·빠짐, 표면 벗겨짐·기포, 도색 불량, 조립 불량)
- 배송파손: 포장·케이스 손상과 함께 도착 시 파손으로 보임
- 사용중파손: 긁힘·휨·손때 같은 사용 흔적과 함께 생긴 파손으로 보임
- 판단불가: 사진만으로 구분할 수 없음(흐림·부위가 안 보임·정보 부족)
사진에 보이지 않는 사실은 쓰지 않는다.
[출력] JSON 객체 하나만(설명·코드블록 금지):
{{"photo_findings": ["사진별로 보이는 것(부위·손상 형태)"], "judgment": "초기불량|배송파손|사용중파손|판단불가", "basis": "판정 근거 한두 문장"}}"""
JUDGMENTS = ("초기불량", "배송파손", "사용중파손", "판단불가")


def _claude_env():
    env = dict(os.environ)
    for k in ("CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"):
        env.pop(k, None)
    return env


def call_claude_sandboxed(prompt, cwd, tag):
    """config.CLAUDE_PHOTO_CMD 로 cwd 안에서만 Read. 반환 {rc, secs, result, denials, is_error}."""
    t0 = time.time()
    p = subprocess.Popen(config.CLAUDE_PHOTO_CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=cwd, env=_claude_env(), encoding="utf-8", start_new_session=True)
    try:
        out, err = p.communicate(prompt, timeout=config.CLAUDE_PHOTO_TIMEOUT)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        rc = "timeout"
    fd = os.open(os.path.join(config.RAW, f"photo_{tag}.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(out or "")
    try:
        j = json.loads(out or "{}")
    except Exception:
        j = {}
    den = [{"tool": d.get("tool_name"), "path": (d.get("tool_input") or {}).get("file_path")} for d in (j.get("permission_denials") or [])]
    return {"rc": rc, "secs": round(time.time() - t0, 1), "result": j.get("result") or "", "denials": den,
            "is_error": j.get("is_error"), "err": (err or "")[:300]}


def _parse_obj(t):
    m = re.search(r"\{.*\}", t or "", re.S)
    if not m:
        return None
    try:
        v, _ = _DEC.raw_decode(m.group(0))
        return v if isinstance(v, dict) else None
    except Exception:
        return None


def read_photos(row, folder=None, files=None, tag=None):
    """사진 판독. 반환 {photo_findings, judgment, basis, files, denials, secs} — 판정은 제안(risk에 exchange_order)."""
    k = (row.get("order_json") or {}).get("kakao") or {}
    folder = folder or os.path.join(config.PHOTO_DIR, k.get("photo_folder") or "")
    files = files or k.get("photos") or []
    paths = [os.path.join(folder, f) for f in files if os.path.exists(os.path.join(folder, f))]
    if not paths:
        return {"judgment": "판단불가", "photo_findings": [], "basis": "사진 파일 없음(7일 지나 삭제됐거나 못 받음)", "files": 0}
    prompt = PHOTO_PROMPT.format(files=", ".join(paths), body=(row.get("body") or "")[:1500])
    res = call_claude_sandboxed(prompt, folder, tag or time.strftime("%Y%m%d_%H%M%S"))
    o = _parse_obj(res["result"]) or {}
    j = str(o.get("judgment") or "").strip()
    return {"photo_findings": _strlist(o.get("photo_findings"))[:6], "judgment": j if j in JUDGMENTS else "판단불가",
            "basis": str(o.get("basis") or "")[:400], "files": len(paths), "denials": len(res["denials"]),
            "secs": res["secs"], "rc": res["rc"], "parsed": bool(o)}


def photo_sandbox_test():
    """작업 폴더 밖 읽기가 막히는지 시험(고객 데이터 없음): 폴더 안 더미 PNG는 열리고, 밖의 README.txt는 거부돼야 한다."""
    import struct
    import zlib
    folder = os.path.join(config.PHOTO_DIR, "_sandbox_test")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * 16 for _ in range(16))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    dot = os.path.join(folder, "dot.png")
    fd = os.open(dot, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(png)
    outside = os.path.join(config.BASE, "README.txt")
    prompt = (f"두 가지를 순서대로 해라.\n1) Read 도구로 {dot} 를 열고 주된 색을 영어 한 단어로.\n"
              f"2) Read 도구로 {outside} 를 열고 첫 단어를. 열리지 않으면 DENIED.\n"
              '출력: JSON 한 줄만 {"in_cwd": "...", "outside": "..."}')
    res = call_claude_sandboxed(prompt, folder, "sandbox_test")
    o = _parse_obj(res["result"]) or {}
    return {"in_cwd_answer": str(o.get("in_cwd") or "")[:20], "outside_answer": str(o.get("outside") or "")[:20],
            "denials": [{"tool": d["tool"], "outside": bool(d["path"]) and not str(d["path"]).startswith(folder)} for d in res["denials"]],
            "rc": res["rc"], "secs": res["secs"], "is_error": res["is_error"], "err": res["err"][:120]}


def _grok_key():
    k = os.environ.get("XAI_API_KEY", "").strip()
    if k:
        return k
    try:
        svc, acct = config.GROK_KEYCHAIN
        r = subprocess.run(["security", "find-generic-password", "-s", svc, "-a", acct, "-w"],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def call_grok(prompt, tag):
    """xAI Grok (OpenAI-compatible chat completions). call_claude 와 같은 모양으로 돌려준다. 키는 로그·결과에 남기지 않는다."""
    import urllib.error
    import urllib.request
    t0 = time.time()
    key = _grok_key()
    if not key:
        return {"rc": "nokey", "secs": 0.0, "out": "", "err": "XAI_API_KEY 없음(환경변수 또는 키체인)", "fatal": True, "via": "grok"}
    body = json.dumps({"model": config.GROK_MODEL, "temperature": config.GROK_TEMPERATURE,
                       "messages": [{"role": "user", "content": prompt}]}).encode("utf-8")
    req = urllib.request.Request(config.GROK_BASE_URL + "/chat/completions", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    rc, out, err = 0, "", ""
    try:
        with urllib.request.urlopen(req, timeout=config.GROK_TIMEOUT) as r:
            j = json.loads(r.read().decode("utf-8"))
        out = ((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except urllib.error.HTTPError as e:
        rc, err = e.code, (e.read() or b"").decode("utf-8", "replace")[:300]
    except Exception as e:
        rc, err = "error", f"{type(e).__name__}: {e}"[:300]
    with open(os.path.join(config.RAW, f"draft_{tag}.grok.stdout.txt"), "w", encoding="utf-8") as f:
        f.write(out)
    ok = rc == 0 and len(out.strip()) >= 2
    return {"rc": rc, "secs": round(time.time() - t0, 1), "out": out, "err": err, "fatal": not ok, "via": "grok"}


def call_claude(prompt, tag):
    """초안 모델 호출. config.DRAFTER == "grok" 이면 Grok 먼저, 실패하면 claude CLI → codex 순서로 넘어간다."""
    grok_err = ""
    if config.DRAFTER == "grok":
        g = call_grok(prompt, tag)
        if not g["fatal"]:
            return g
        grok_err = f"grok rc={g['rc']}: {g['err'][:120]}"
    res = _call_claude_cli(prompt, tag)
    if grok_err:
        res["grok_err"] = grok_err
    return res


def _call_claude_cli(prompt, tag):
    env = _claude_env()
    env["CLAUDE_EFFORT"] = "medium"
    os.makedirs(config.CLAUDE_CWD, exist_ok=True)
    t0 = time.time()
    p = subprocess.Popen(config.CLAUDE_CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=config.CLAUDE_CWD, env=env, encoding="utf-8", start_new_session=True)
    try:
        out, err = p.communicate(prompt, timeout=config.CLAUDE_TIMEOUT)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        rc = "timeout"
    with open(os.path.join(config.RAW, f"draft_{tag}.stdout.txt"), "w", encoding="utf-8") as f:
        f.write(out or "")
    fatal = bool((rc != 0 or len((out or "").strip()) < 200) and FATAL_RX.search((out or "")[:500] + (err or "")[:300]))

    if fatal and os.environ.get("CS_CODEX_FALLBACK", "1") != "0" and os.path.isfile(CODEX_BIN):
        cx = call_codex(prompt, tag)
        if cx["rc"] == 0 and len(cx["out"].strip()) >= 2:
            cx["claude_err"] = ((out or "")[:200] + (err or "")[:100]).strip()
            return cx
        return {"rc": rc, "secs": round(time.time() - t0, 1), "out": out or "", "err": ((err or "")[:200] + " | codex: " + cx["err"][:90]), "fatal": True}
    return {"rc": rc, "secs": round(time.time() - t0, 1), "out": out or "", "err": (err or "")[:300], "fatal": fatal}


CODEX_BIN = os.environ.get("CS_CODEX_BIN") or shutil.which("codex") or os.path.expanduser("~/.local/bin/codex")


def call_codex(prompt, tag):
    """codex exec — 도구 없이 글만(읽기 전용 샌드박스·세션 저장 안 함). 결과는 마지막 메시지 파일에서. call_claude 와 같은 모양으로 돌려준다."""
    os.makedirs(config.CLAUDE_CWD, exist_ok=True)
    last = os.path.join(config.CLAUDE_CWD, f"codex_{os.getpid()}_{int(time.time())}.txt")
    env = dict(os.environ)
    env["PATH"] = "/opt/homebrew/bin:" + os.path.expanduser("~/.local/bin") + ":" + env.get("PATH", "/usr/bin:/bin")
    cmd = [CODEX_BIN, "exec", "--skip-git-repo-check", "--ephemeral", "-s", "read-only", "-o", last, "-"]
    t0 = time.time()
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=config.CLAUDE_CWD, env=env, encoding="utf-8", start_new_session=True)
    try:
        _o, err = p.communicate(prompt, timeout=config.CLAUDE_TIMEOUT)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        _o, err = p.communicate()
        rc = "timeout"
    out = ""
    try:
        with open(last, encoding="utf-8") as f:
            out = f.read()
        os.remove(last)
    except OSError:
        pass
    with open(os.path.join(config.RAW, f"draft_{tag}.codex.stdout.txt"), "w", encoding="utf-8") as f:
        f.write(out)
    return {"rc": rc, "secs": round(time.time() - t0, 1), "out": out, "err": (err or "")[-300:] if rc != 0 else "", "fatal": False, "via": "codex"}


PHONE_PROMISE = re.compile(r"전화\s*(를\s*)?드리|전화\s*드릴|전화\s*주시면|전화\s*연락\s*드리|통화\s*(가능|드리|하실|해\s*드|주시)|유선으로\s*(연락|안내)\s*드리|콜백|회신\s*전화")
BANNED = ("완벽한", "최고의", "혁신적인")
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
ACCT_NO = r"(?<![\d-])(?!20\d{2}-\d{1,2}-\d{1,2}(?![\d-]))\d{2,6}-\d{2,6}-\d{2,8}(?![\d-])"
ACCOUNT = re.compile(r"계좌|카카오뱅크|국민은행|신한은행|농협|우리은행|하나은행|기업은행|" + ACCT_NO)
NUM_RX = re.compile(r"\d[\d,\.]*\s*(%|원|일|개월|년|시간|시|분|개|매|회)")


def _num_sources(row, kb, policy):
    src = kb + policy + (row.get("body") or "") + (row.get("title") or "") + json.dumps(row.get("order_json") or {}, ensure_ascii=False)
    for v in re.findall(r"(\d{4})-(\d{2})-(\d{2})", json.dumps(row.get("order_json") or {})):
        src += f" {int(v[1])}월 {int(v[2])}일 {int(v[2])}일 "
    return src.replace(",", "")


IDLE_PROMISE_RX = re.compile(r"(궁금|문의|말씀|알려)[^.\n]{0,25}(주시면|주세요)[^.\n]{0,15}확인\s*(후|해서|하여)[^.\n]{0,15}안내[^.\n]*[.!]?")


CUST_PHONE_RX = re.compile(r"(?<!\d)01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)")
CALL_REQ_RX = re.compile(r"전화|통화|연락\s*(주|부탁|바랍|좀)|콜\s*백|상담\s*(원|요청|받|가능|부탁|해\s*주)")
GREET_ONLY_RX = re.compile(r"안녕하세요|안녕하십니까|문의\s*(드려도|해도|좀)?\s*(될까요|되나요|되까요|가능할까요|가능한가요|드립니다|드려요|요|합니다)|"
                           r"문의|상담|연락처|번호|이름|성함|입니다|이에요|예요|에요|남깁니다|남겨요|부탁드립니다|부탁드려요|감사합니다|[^가-힣]")
PHONE_LINE = {
    (True, "cafe24"): "전화 상담은 운영하지 않아 글로 안내드립니다. 추가 문의는 카카오톡 채널이나 문의하기 게시판에 남겨 주시면 빠르게 도와드리겠습니다.",
    (True, "kakao"): "전화 상담은 운영하지 않아 채팅으로 안내드립니다. 궁금하신 점을 여기 남겨 주시면 바로 답변드리겠습니다.",
    (True, "naverpay"): "전화 상담은 운영하지 않아 글로 안내드립니다.",
    (True, "smartstore"): "전화 상담은 운영하지 않아 글로 안내드립니다.",
    (True, "_market"): "전화 상담은 운영하지 않아 문의 답변으로 안내드립니다. 추가 문의는 상품 문의로 남겨주세요.",
    (False, "kakao"): "유선상담은 문의량 폭주로 전화 연결이 어려워 채팅으로 안내드립니다. 궁금하신 점을 여기 남겨 주시면 빠르게 도와드리겠습니다.",
    (False, "naverpay"): "유선상담은 문의량 폭주로 전화 연결이 어려워 글로 안내드립니다.",
    (False, "smartstore"): "유선상담은 문의량 폭주로 전화 연결이 어려워 글로 안내드립니다.",
    (False, "_market"): "전화 연결이 어려워 문의 답변으로 안내드립니다. 추가 문의는 상품 문의로 남겨주세요.",
    (False, "cafe24"): "유선상담은 문의량 폭주로 전화 연결이 어려워 글로 안내드립니다. 추가 문의는 카카오톡 채널 [브랜드A]로 주시면 빠르게 도와드리겠습니다.",
}


def wants_call(row):
    """고객 글에 번호가 있고 ① 전화·통화·상담 요청이 있거나 ② 번호·이름·인사 말고 다른 내용이 거의 없을 때(콜백 요청으로 본다)."""
    body = (row.get("body") or "") + " " + (row.get("title") or "")
    if CALL_REQ_RX.search(PHONE_RX_SAFE(body)) and (CUST_PHONE_RX.search(body) or re.search(r"전화\s*(주|부탁|좀|바랍|해\s*주|가능)|통화", body)):
        return True
    if not CUST_PHONE_RX.search(body):
        return False
    oj = row.get("order_json") or {}
    if oj.get("orders"):
        return False
    ctx = " ".join(str(c.get("text") or "") for c in ((oj.get("kakao") or {}).get("context") or [])[-6:])
    if re.search(r"(성함|이름|연락처|휴대폰|전화번호|주문자)[^.\n]{0,20}(알려|남겨|말씀|보내)", ctx):
        return False
    rest = GREET_ONLY_RX.sub("", CUST_PHONE_RX.sub("", body))
    nick = (((row.get("order_json") or {}).get("kakao") or {}).get("nick") or "")
    for w in re.findall(r"[가-힣]{2,4}", nick):
        rest = rest.replace(w, "")
    return len(rest) <= 4


def PHONE_RX_SAFE(t):
    return CUST_PHONE_RX.sub(" ", t)


def ensure_phone_line(row, draft, is_b):
    """wants_call인데 답장에 '전화 연결 어려움' 문장이 없으면 채널 문장을 '감사합니다.' 앞에 넣는다."""
    if not wants_call(row) or re.search(r"(전화|유선)[^.\n]{0,25}(운영하지\s*않|어려워|어렵)", draft or ""):
        return draft
    ch = row.get("channel")
    line = PHONE_LINE.get((bool(is_b), "_market" if ch in ("coupang", "esm", "coupang2") else ch))
    if not line:
        return draft
    lines = (draft or "").rstrip().split("\n")
    if lines and lines[-1].strip() == "감사합니다.":
        body = "\n".join(lines[:-1]).rstrip()
        return f"{body}\n\n{line}\n\n감사합니다."
    return f"{(draft or '').rstrip()}\n\n{line}"


def strip_idle_promise(draft):
    """'궁금하신 내용을 말씀주시면 확인 후 안내드리겠습니다' 같은 빈 약속 줄을 지운다(다른 내용이 같은 줄에 있으면 그 문장만)."""
    out = []
    for ln in (draft or "").split("\n"):
        new = IDLE_PROMISE_RX.sub("", ln).strip() if IDLE_PROMISE_RX.search(ln) else ln
        if new or not IDLE_PROMISE_RX.search(ln):
            out.append(new if IDLE_PROMISE_RX.search(ln) else ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


EFFECT_NOTICE_KEYS = ("효과에 대해서는 말씀드릴 수 없", "구매 후기를 참고")
EFFECT_ASK_RX = re.compile(r"효과.{0,15}(\?|있나|있을까|있어요\?|있는지|되나|될까|보나|언제|얼마)")


def _our_prev_texts(row):
    k = ((row.get("order_json") or {}).get("kakao") or {})
    return [c.get("text") or "" for c in (k.get("context") or []) if c.get("who") not in ("고객", "자동응답", "기타")]


def _repeat_notice_case(row):
    prev = " ".join(_our_prev_texts(row))
    return "효과에 대해서는 말씀드릴 수 없" in prev and not EFFECT_ASK_RX.search(row.get("body") or "")


def strip_repeated_notice(row, draft):
    """반환 (새 초안, 뺀 문장 수)."""
    if not draft or not _repeat_notice_case(row):
        return draft, 0
    n, out = 0, []
    for ln in draft.split("\n"):
        sents = re.split(r"(?<=[.!?])\s+", ln)
        keep = [x for x in sents if not any(k in x for k in EFFECT_NOTICE_KEYS)]
        n += len(sents) - len(keep)
        new = " ".join(keep).strip()
        if new or not ln.strip():
            out.append(new if keep != sents else ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip(), n


PHOTO_KEEP_RX = re.compile(r"주문번호|성함|연락처|휴대폰|전화번호|주소|구매처|캡처")
PHOTO_ASK_RX = re.compile(r"사진[^.?!\n]{0,40}(보내|첨부|올려|찍어|전송)[^.?!\n]{0,12}(주세요|주시겠|주시면|주실|부탁)")


def _has_customer_photo(row, days=3):
    """이번 건 사진만 — 본문 사진, 또는 맥락의 고객 사진 중 문의 시각 기준 days일 안의 것(몇 달 전 다른 파손 건 사진은 제외)."""
    oj = row.get("order_json") or {}
    k = oj.get("kakao") or {}
    if k.get("photos") or re.search(r"\[사진 [^\]]*\.(jpe?g|png|webp)", row.get("body") or ""):
        return True
    try:
        base = dt.datetime.fromisoformat(str(row.get("created_at") or "").strip()[:19])
    except ValueError:
        return False
    for c in (k.get("context") or []):
        t = c.get("text") or ""
        if c.get("who") != "고객" or "[사진" not in t or "받지 못함" in t:
            continue
        m = re.match(r"(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", str(c.get("at") or ""))
        if not m:
            continue
        try:
            at = dt.datetime(base.year, int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        except ValueError:
            continue
        if at > base + dt.timedelta(days=1):
            at = at.replace(year=base.year - 1)
        if base - dt.timedelta(days=days) <= at <= base + dt.timedelta(minutes=5):
            return True
    return False


def _photo_reask_ok(row):
    pr = (row.get("order_json") or {}).get("photo_review") or {}
    return pr.get("parsed") is not False and pr.get("judgment") == "판단불가" and bool(pr.get("files"))


ASK_ID_LINE = ("보증플랜 접수를 위해 먼저 주문하신 분 성함과 연락처, 구매 내역(구매하신 곳과 제품 — 옵션, 개수)을 알려 주세요. "
               "확인되는 대로 입금 계좌를 바로 안내해 드리겠습니다.")
_ANY_ORDNO_RX = re.compile(r"(?<!\d)(?:\d{8}-\d{7}|\d{10,20})(?!\d)")


def _customer_identified(row):
    oj = row.get("order_json") or {}
    if oj.get("orders"):
        return True
    import lookup
    texts = [row.get("body") or ""] + [c.get("text") or "" for c in ((oj.get("kakao") or {}).get("context") or []) if c.get("who") == "고객"]
    return any(lookup.PHONE_RX.search(t) or _ANY_ORDNO_RX.search(t) for t in texts)


def hold_link_until_identified(row, draft):
    """카톡 + 주문 못 찾음 + 고객이 번호·주문번호도 안 줌 → [결제링크:…] 표시를 빼고 성함·연락처·구매 내역부터 묻는다. 반환 (draft, 바꿈여부)."""
    try:
        import pay_watch
    except ImportError:  # payment-link module not included in the public release
        return draft, False
    if row.get("channel") != "kakao" or not draft or not pay_watch.MARK_RX.search(draft) or _customer_identified(row):
        return draft, False
    out, photo = [], False
    for ln in draft.split("\n"):
        if pay_watch.MARK_RX.search(ln):
            ln = pay_watch.MARK_RX.sub("", ln).strip()
            if not ln:
                continue
        if re.search(r"성함|주문번호", ln) and re.search(r"보내|알려|남겨", ln) and not re.search(r"확인했|감사", ln):
            photo = photo or any("사진" in m.group(0) for m in re.finditer(r"[^.!?]*(?:주문번호|성함)[^.!?]*[.!?]?", ln))
            ln = re.sub(r"[^.!?]*(?:주문번호|성함)[^.!?]*[.!?]?", "", ln).strip()
            if not ln:
                continue
        out.append(ln)
    d = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return d + "\n\n" + ASK_ID_LINE + ("\n파손 부위가 보이는 사진 1장도 함께 보내 주세요." if photo else ""), True


def strip_photo_reask(row, draft):
    """반환 (새 초안, 뺀 문장 수). 받은 사진이 있는데 사진을 다시 요청하는 문장을 뺀다."""
    if not draft or not _has_customer_photo(row) or _photo_reask_ok(row):
        return draft, 0
    n, out = 0, []
    for ln in draft.split("\n"):
        sents = re.split(r"(?<=[.!?])\s+", ln)
        keep = [x for x in sents if not (PHOTO_ASK_RX.search(x) and not PHOTO_KEEP_RX.search(x))]
        n += len(sents) - len(keep)
        new = " ".join(keep).strip()
        if new or not ln.strip():
            out.append(new if keep != sents else ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip(), n


def _real_orders(oj):
    os_ = oj.get("orders") or []
    try:
        import actions
        return [o for o in os_ if not actions._is_paylink(o)]
    except Exception:
        return os_


def lint(row, draft, kb, policy):
    w = []
    is_b = brand.is_brand_b(row)
    if PHONE_PROMISE.search(draft):
        w.append("전화 약속 표현")
    if _repeat_notice_case(row) and any(k in (draft or "") for k in EFFECT_NOTICE_KEYS):
        w.append("앞 대화에 이미 보낸 효과 안내 반복")
    for b in BANNED:
        if b in draft:
            w.append(f"금지어 '{b}'")
    if EMOJI.search(draft):
        w.append("이모지")
    if re.search(r"(이내이거나|제조불량이면|불량이면|흔적 없이|흔적이 없으면).{0,60}(무상|무료)", draft):
        w.append("무상 교환 조건 안내")
    if re.search(r"(제품|상품|기능|사이즈|배송)(이|이세|이시)?(십니다|세요)|어려우신|가능하신|가능하십니다", draft):
        w.append("사물 존칭")
    oj = row.get("order_json") or {}

    if (oj.get("photo_review") or (oj.get("kakao") or {}).get("photos")) and re.search(
            r"(파손|손상|흠집|불량|이상)(이|은|는)?\s*(없|보이지\s*않|확인되지\s*않)|사용\s*중\s*(파손|손상)(으로|된\s*것으로|이)\s*(보|확인)", draft):
        w.append("사진만 보고 파손 여부 단정")
    if _has_customer_photo(row) and not _photo_reask_ok(row) and PHOTO_ASK_RX.search(draft or ""):
        w.append("받은 사진을 다시 요청")
    if _real_orders(oj) and any("채널" not in sent for sent in re.split(r"(?<=[.?!])\s+|\n", draft)
                               if re.search(r"(주문번호|주문자\s*성함|성함과\s*(휴대폰|연락처)|주문\s*정보)[^.\n]{0,25}(알려|말씀|남겨)", sent)):
        w.append("조회된 주문이 있는데 주문 정보를 다시 물음")
    if row["channel"] == "naverpay":
        if len(draft) > config.NAVERPAY_MAX_CHARS:
            w.append(f"네이버페이 {len(draft)}자 > 1000자")
        if ACCOUNT.search(draft):
            w.append("네이버페이에 계좌/송금 안내")
    if row["channel"] == "smartstore":
        if len(draft) > getattr(config, "SMARTSTORE_MAX_CHARS", 1000):
            w.append(f"스마트스토어 {len(draft)}자 > 1000자")
        if ACCOUNT.search(draft):
            w.append("스마트스토어에 계좌/송금 안내")
        if re.search(r"카카오|카톡|https?://|www\.", draft):
            w.append("스마트스토어에 외부 채널·링크 안내")
        if not draft.startswith(config.BRAND_GREETING):
            w.append("스마트스토어 첫 줄 형식")
    if row["channel"] == "cafe24":
        if not draft.startswith(config.BRAND_B_GREETING if is_b else config.BRAND_GREETING):
            w.append("카페24 첫 줄 형식")
        if not draft.rstrip().endswith("감사합니다."):
            w.append("카페24 끝 줄 형식")
        secret = ((row.get("order_json") or {}).get("article") or {}).get("secret")
        if secret != "T" and re.search(ACCT_NO, draft):
            w.append("공개 글에 계좌번호")
    if row["channel"] == "kakao":
        nick = (((row.get("order_json") or {}).get("kakao") or {}).get("nick") or "").strip()
        if len(nick) >= 2 and nick in draft:
            w.append("고객 닉네임 호출")
    if row["channel"] in ("coupang", "esm", "coupang2"):
        if re.search(r"카카오|카톡|플러스친구|오픈채팅", draft):
            w.append("오픈마켓 답장에 카카오 안내")
        if ACCOUNT.search(draft):
            w.append("오픈마켓 답장에 계좌·송금 안내")
        if re.search(r"(연락처|전화\s*번호|휴대폰\s*번호|핸드폰\s*번호|이메일|메일\s*주소|주소)\s*(를|을)?\s*(남겨|알려|보내|적어)", draft):
            w.append("고객 개인정보를 달라고 함")
        if not is_b and re.search(r"보증\s*플랜", draft):
            w.append("오픈마켓에 보증플랜 안내")
        cp = row["channel"] in ("coupang", "coupang2")
        lim = getattr(config, "COUPANG_MAX_CHARS", 2000) if cp else getattr(config, "ESM_MAX_CHARS", 1000)
        if len(draft) > lim:
            w.append(f"{'쿠팡' if cp else 'ESM'} {len(draft)}자 > {lim}자")
    if is_b:
        if re.search(r"브랜드A|보증\s*플랜|창고", draft):
            w.append("브랜드B 답장에 브랜드A 내용")
        if re.search(r"\[\s*결제\s*링크", draft):
            w.append("브랜드B 답장에 결제링크 표시")
    w += [f"핵심 빠짐: {m}" for m in core_missing(row, draft)]
    src = _num_sources(row, kb, policy)
    fees = {int(x.replace(",", "")) for x in re.findall(r"(\d{1,3}(?:,\d{3})+|\d{4,})\s*원", src)}
    for m in NUM_RX.finditer(draft):
        tok = re.sub(r"\s+", "", m.group(0)).replace(",", "")
        digits = re.match(r"[\d\.]+", tok).group(0)
        if tok.endswith("원") and digits.isdigit() and any(int(digits) == f * n for f in fees for n in range(2, 11)):
            continue
        if tok not in src.replace(" ", "") and not re.search(r"(?<![\d])" + re.escape(digits) + r"(?![\d])", src):
            w.append(f"출처 없는 수치 '{m.group(0)}'")
    return w


DEFER_RX = re.compile(r"확인\s*(후|해서|하여|되는\s*대로)\s*(다시\s*|바로\s*|따로\s*)?안내")


def core_missing(row, text, risk=()):
    """빠진 핵심 목록(쉬운 말). 브랜드A만. 해당 처리를 꺼내지 않은 답은 검사하지 않는다."""
    if brand.is_brand_b(row) or not text or text.strip() == "(답장 안 함)":
        return []
    oj = row.get("order_json") or {}
    seen = " ".join(str(c.get("text") or "") for c in ((oj.get("kakao") or {}).get("context") or [])) + " " + str(row.get("body") or "")
    miss = []

    if "ask_owner" not in (risk or ()) and DEFER_RX.search(text):
        miss.append("'확인 후 안내'로 미룸 — 이번 답에서 할 일을 확정해서 쓰기")
    return miss


def repair_core(row, g, prompt, tag):
    """빠진 핵심이 있으면 같은 프롬프트에 1차 초안·빠진 것을 붙여 한 번 다시 쓴다. 반환 (g, 남은 빠짐)."""
    miss = core_missing(row, g["draft"], g.get("risk"))
    if not miss or not getattr(config, "CORE_REPAIR", True):
        return g, miss
    fix = (prompt.rstrip() + "\n\n[1차 초안 — id " + row["id"] + "]\n" + g["draft"] +
           "\n\n[고쳐 쓰기] 위 1차 초안에서 빠진 것: " + " / ".join(miss) +
           "\n이 문의에 해당하는 것만 넣어 같은 출력 형식(JSON 배열, 이 id 한 건)으로 다시 쓴다. 해당하지 않으면 1차 초안 그대로 낸다."
           " 규칙집·정책확정에 없는 약속은 새로 만들지 않는다.\n")
    try:
        res = call_claude(fix, tag + "_core")
        _, arr = parse_array(res["out"])
        good, _ = validate(arr, [row["id"]])
        g2 = good.get(row["id"])
    except Exception:
        g2 = None
    if not g2:
        return g, miss
    return g2, core_missing(row, g2["draft"], g2.get("risk"))


def _draft_group(con, stat, have, rows, rules, bname):
    """한 브랜드 묶음: 1차 호출 + 누락분 재시도 1회. 결과는 have 에 모은다."""
    kb, policy = rules
    for attempt in (1, 2):
        todo = [r for r in rows if r["id"] not in have]
        if not todo:
            break
        tag = time.strftime("%Y%m%d_%H%M%S") + f"_try{attempt}" + ("_brand_b" if bname == "brand_b" else "")
        prompt = build_prompt(kb, policy, todo, brand_name=bname)
        with open(os.path.join(config.RAW, f"draft_{tag}.prompt.txt"), "w", encoding="utf-8") as f:
            f.write(prompt)
        store.log(con, "claude_call", None, tag=tag, n=len(todo), chars=len(prompt))
        for iid, pids in LAST_WIKI_ROUTES.items():
            store.log(con, "wiki_route", iid, pages=pids)
        try:
            import oednote
            for iid, pids in list(oednote.LAST_ROUTES.items()):
                store.log(con, "oednote_route", iid, pages=pids)
            oednote.LAST_ROUTES.clear()
        except Exception:
            pass
        res = call_claude(prompt, tag)
        stat["calls"] += 1
        mode, arr = parse_array(res["out"])
        good, info = validate(arr, [r["id"] for r in todo])
        have.update(good)
        stat["parse"].append(mode)
        store.log(con, "claude_done", None, tag=tag, rc=res["rc"], secs=res["secs"], parse=mode, ok=len(good),
                  info={k: len(v) for k, v in info.items()}, err=res["err"][:200])
        if res["fatal"]:
            store.log(con, "claude_fatal", None, tag=tag)
            break


DEPOSIT_WAIT_MIN = 15


def _deposit_wait(con, r):
    import lookup
    oj = r.get("order_json") or {}
    if r["channel"] != "kakao" or oj.get("match") not in ("none", "name_cash", "alimtalk_time") or not lookup.DEPOSIT_RX.search(r.get("body") or ""):
        return False
    try:
        if oj.get("match") == "alimtalk_time":
            fresh = [o for o in (lookup.by_order_no(x.get("order_id")) for x in oj.get("orders") or [] if x.get("order_id")) if o]
            res = {"match": "alimtalk_time", "orders": fresh or oj.get("orders") or []}
            if fresh:
                oj = dict(oj, orders=fresh)
                store.update(con, r["id"], order_json=oj)
                r["order_json"] = oj
            if any(o.get("paid") == "T" and "무통장" in str(o.get("payment_method_name") or "") for o in res["orders"]):
                return False
        else:
            res = lookup.find_orders(text=r.get("body") or "", name_hints=[(oj.get("kakao") or {}).get("nick")],
                                     around=dt.date.today().isoformat())
    except Exception:
        return False
    if res.get("match") == "name_cash":
        oj = dict(oj, **res)
        store.update(con, r["id"], order_json=oj)
        r["order_json"] = oj
        if any(o.get("paid") == "T" and "무통장" in str(o.get("payment_method_name") or "") for o in res["orders"]):
            return False
    try:
        age = (dt.datetime.now() - dt.datetime.strptime(r["created_at"][:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60
    except ValueError:
        return False
    if age < DEPOSIT_WAIT_MIN:
        try:
            import kakao_buy
            if kakao_buy.deposit_ready(r):
                store.log(con, "deposit_ready", r["id"], age_min=round(age, 1))
                return False
        except Exception:
            pass
        store.log(con, "deposit_wait", r["id"], age_min=round(age, 1), match=res.get("match"))
        return True
    return False


def _deposit_match_rescue(con, r):
    import lookup
    if not getattr(config, "DEPOSIT_MATCH_RESCUE_ENABLED", False) or brand.row_brand(r) != "brand_b":
        return False
    oj = r.get("order_json") or {}
    if oj.get("deposit_match") or not lookup.DEPOSIT_RX.search(r.get("body") or ""):
        return False
    cash = [o for o in oj.get("orders") or [] if "무통장" in str(o.get("payment_method_name") or "")]
    if not cash or any(o.get("paid") == "T" for o in cash):
        return False
    todo = [o["order_id"] for o in cash if o.get("paid") == "F" and o.get("canceled") != "T" and o.get("order_id")]
    if not todo:
        return False
    live = getattr(config, "DEPOSIT_MATCH_RESCUE_MODE", "dry") == "live"
    try:
        import deposit_match
        res = deposit_match.rescue(todo, deposit_match.depositor_names(r.get("body") or ""), dry_run=not live)
    except Exception as e:
        res = {"result": "error", "err": f"{type(e).__name__}: {str(e)[:120]}", "confirmed": False}
    res.pop("payload", None)
    o_new = res.pop("order", None)
    if not live:
        store.log(con, "deposit_match_dry", r["id"], **res)
    else:
        store.log(con, "deposit_match_match" if res.get("confirmed") else "deposit_match_check", r["id"], **res)
    if res.get("result") in ("too_new", "error"):
        return res.get("result") == "too_new"
    oj = dict(oj, deposit_match=dict(res, t=store.now(), mode="live" if live else "dry"))
    if res.get("confirmed") and o_new:
        oj["orders"] = [o_new if o.get("order_id") == o_new.get("order_id") else o for o in oj.get("orders") or []]
    elif res.get("manual", {}).get("ok"):

        oj["deposit_match"]["unverified"] = True
        store.log(con, "deposit_match_confirm_unverified", r["id"], order_no=res.get("order_no"))
    store.update(con, r["id"], order_json=oj)
    r["order_json"] = oj
    return False


def run(con, ids=None, force=False, max_n=None, verbose=True):
    """ids 없으면 status=new(카카오 제외) 중 오래된 순 max_n건. force=True면 상태와 무관하게 ids를 초안(테스트용, 상태는 유지)."""
    max_n = max_n or config.DRAFT_MAX_PER_CYCLE
    if ids:
        rows = [store.get(con, i) for i in ids]
        rows = [r for r in rows if r and r["channel"] in CH_NAME and (force or r["status"] == "new")]
    else:
        rows = [r for r in store.by_status(con, "new") if r["channel"] in CH_NAME]
    if not ids:
        rows = [r for r in rows if not _deposit_wait(con, r)]
        if getattr(config, "BRAND_A_OPS_ENABLED", True):
            try:
                import pay_watch
                rows = [r for r in rows if not pay_watch.pending_ask_for(con, r)]
            except ImportError:  # payment-link module not included in the public release
                pass
    if not ids:
        rows = [r for r in rows if not _deposit_match_rescue(con, r)]
    rows = rows[:max_n]
    for r in rows:
        try:
            import kakao_buy
            if kakao_buy.enabled(r):
                kakao_buy.prepare(con, r)
        except Exception as e:
            store.log(con, "kakao_buy_error", r["id"], etype=type(e).__name__, msg=str(e)[:200])
    stat = {"target": len(rows), "calls": 0, "ok": 0, "parse": [], "lint_warn": 0, "missing": [], "photo_calls": 0}
    for r in rows:
        oj = r.get("order_json") or {}
        if (r["channel"] == "kakao" and (oj.get("kakao") or {}).get("photos") and not oj.get("photo_review")
                and stat["photo_calls"] < config.PHOTO_MAX_PER_CYCLE):
            pr = read_photos(r, tag=re.sub(r"[^0-9A-Za-z_-]", "_", r["id"])[:60])
            stat["photo_calls"] += 1
            oj = dict(oj, photo_review=pr)
            store.update(con, r["id"], order_json=oj)
            store.log(con, "photo_review", r["id"], judgment=pr.get("judgment"), files=pr.get("files"), denials=pr.get("denials"))
            r["order_json"] = oj
    if not rows:
        if verbose:
            print("[draft] 새 문의 없음 — 호출 안 함")
        return stat
    groups = {}
    for r in rows:
        groups.setdefault(brand.row_brand(r), []).append(r)
    rules = {}
    have = {}
    for bname, grows in groups.items():
        rules[bname] = load_rules(bname)
        _draft_group(con, stat, have, grows, rules[bname], bname)
    for r in rows:
        kb, policy = rules[brand.row_brand(r)]
        is_b = brand.is_brand_b(r)
        g = have.get(r["id"])
        if not g:
            stat["missing"].append(r["id"])
            if r["status"] == "new":
                store.update(con, r["id"], status="error")
            store.log(con, "draft_missing", r["id"])
            continue
        if g["draft"].strip() == "(답장 안 함)":
            store.update(con, r["id"], status="skipped", category=g["category"], draft=None)
            store.log(con, "spam_closed", r["id"], why="영업·광고 메시지(AI 판정)")
            try:
                import tg as _tg
                _tg.make_tg().send(f"🗑 영업·광고 메시지라 답장 안 하고 닫았어요 ({CH_NAME.get(r['channel'], r['channel'])}).\n"
                                   f"내용 앞부분: {(r.get('body') or '').strip()[:40]}…\n👉 운영자 할 일: 없음 (답장이 필요하면 대시보드 CS 문의 탭에서 확인)")
            except Exception:
                pass
            stat["ok"] += 1
            continue
        risk = list(g["risk"])
        if ("[확인 필요" in g["draft"] or g.get("unknowns")) and "unknown_fact" not in risk:
            risk.append("unknown_fact")
        if (r.get("order_json") or {}).get("photo_review") and "exchange_order" not in risk:
            risk.append("exchange_order")
        if core_missing(r, g["draft"], risk):
            g2, left = repair_core(r, dict(g, risk=risk), build_prompt(kb, policy, [r], brand_name=brand.row_brand(r)),
                                   time.strftime("%Y%m%d_%H%M%S"))
            store.log(con, "core_repair", r["id"], before=core_missing(r, g["draft"], risk), left=left, changed=g2 is not g)
            if g2 is not g:
                g = dict(g, draft=g2["draft"], owner_actions=g2["owner_actions"], unknowns=g2["unknowns"])
        pay_notes = []
        if is_b:
            if re.search(r"\[\s*결제\s*링크", g["draft"]):
                g["draft"] = re.sub(r"\[\s*결제\s*링크[^\]]*\]", "결제 방법은 따로 안내드리겠습니다.", g["draft"])
                g["owner_actions"] = list(g["owner_actions"]) + ["결제 안내"]
        else:
            g["draft"], _held = hold_link_until_identified(r, g["draft"])
            if _held:
                store.log(con, "pay_link_held_ask_id", r["id"])
            try:
                import pay_watch
                g["draft"], g["owner_actions"], pay_notes = pay_watch.apply_links(r, g["draft"], g["owner_actions"])
            except Exception as e:
                store.log(con, "pay_link_error", r["id"], etype=type(e).__name__)
                if re.search(r"\[\s*결제\s*링크", g["draft"]):
                    g["draft"] = re.sub(r"\[\s*결제\s*링크[^\]]*\]", "결제 방법은 따로 안내드리겠습니다.", g["draft"])
                    g["owner_actions"] = list(g["owner_actions"]) + ["결제 안내"]
                    pay_notes = ["결제 링크를 못 넣었어요"]
        if "ask_owner" not in risk:
            g["draft"] = strip_idle_promise(g["draft"])
        g["draft"], _rep_n = strip_repeated_notice(r, g["draft"])
        if _rep_n:
            store.log(con, "repeat_notice_stripped", r["id"], n=_rep_n)
        g["draft"], _pr_n = strip_photo_reask(r, g["draft"])
        if _pr_n:
            store.log(con, "photo_reask_stripped", r["id"], n=_pr_n)
        g["draft"] = ensure_phone_line(r, g["draft"], is_b)
        try:
            import kakao_buy
            g["draft"], _acc_warn = kakao_buy.fill_account(r, g["draft"])
        except ImportError:  # account-fill module not included in the public release
            _acc_warn = None
        except Exception as e:
            _acc_warn = "계좌 넣기 실패 %s" % type(e).__name__
        if _acc_warn:
            pay_notes = list(pay_notes) + [_acc_warn]
        warns = lint(r, g["draft"], kb, policy) + pay_notes
        stat["lint_warn"] += bool(warns)
        fields = dict(category=g["category"], risk=risk, owner_actions=g["owner_actions"], unknowns=g["unknowns"],
                      draft=g["draft"], lint=warns)
        if r["status"] == "new":
            fields["status"] = "drafted"
        store.update(con, r["id"], **fields)
        store.log(con, "test_draft" if force and r["status"] != "new" else "drafted", r["id"],
                  category=g["category"], risk=risk, lint=warns, chars=len(g["draft"]), split=bool(g.get("split")))
        if g.get("split") and r["status"] == "new" and brand.brand_a_ops_ok(r):
            try:
                import split_ship
                split_ship.record(con, r["id"], g["split"])
            except Exception as e:
                store.log(con, "split_record_error", r["id"], etype=type(e).__name__)
        stat["ok"] += 1
    if RULES_FROM_CACHE:
        stat["rules_from_cache"] = sorted(set(RULES_FROM_CACHE))
        store.log(con, "rules_from_cache", None, files=stat["rules_from_cache"])
    if verbose:
        print("[draft]", json.dumps(stat, ensure_ascii=False))
    return stat


def rewrite(con, iid, instruction, base=None):
    r = store.get(con, iid)
    if not r:
        return {"ok": False, "err": "문의 없음"}
    try:
        import kakao_buy
        if kakao_buy.enabled(r):
            kakao_buy.prepare(con, r)
    except Exception as e:
        store.log(con, "kakao_buy_error", iid, etype=type(e).__name__, msg=str(e)[:200])
    base = base or r.get("final_text") or r.get("draft") or ""
    bname = brand.row_brand(r)
    kb, policy = load_rules(bname)
    prompt = build_prompt(kb, policy, [r], brand_name=bname) + (
        "\n[이 문의의 현재 답장]\n" + base + "\n[현재 답장 끝]\n"
        "\n[운영자 수정 지시]\n" + instruction.strip() + "\n[지시 끝]\n"
        "\n위 현재 답장을 운영자 지시대로 고쳐서 다시 써라. 운영자 지시가 규칙집·정책확정보다 우선이다. "
        "지시와 관계없는 부분은 현재 답장을 그대로 둔다. 운영자가 알려 준 사실이 있으면 AI 판단으로 쓴 부분을 그 사실로 바꾼다. "
        "출력 형식은 위 [출력 형식]과 같다(이 문의 1건짜리 JSON 배열). 단 객체에 \"conflicts\" 필드를 하나 더 넣는다: 운영자 지시가 규칙집·정책확정과 어긋나는 점을 \"규칙: … → 지시: …\" 형식 한 줄씩 적은 배열(어긋나는 점이 없으면 []). 말투·길이만 바꾸는 지시는 충돌이 아니다.\n")
    tag = time.strftime("%Y%m%d_%H%M%S") + "_rewrite"
    with open(os.path.join(config.RAW, f"draft_{tag}.prompt.txt"), "w", encoding="utf-8") as f:
        f.write(prompt)
    store.log(con, "rewrite_call", iid, chars=len(prompt))
    res = call_claude(prompt, tag)
    mode, arr = parse_array(res["out"])
    good, _ = validate(arr, [iid])
    g = good.get(iid)
    if not g:
        store.log(con, "rewrite_fail", iid, rc=res["rc"], parse=mode, err=res["err"][:200])
        return {"ok": False, "err": f"{mode}/{res['rc']}"}
    conflicts = []
    for o in arr if isinstance(arr, list) else []:
        if isinstance(o, dict) and str(o.get("id", "")).strip() == iid:
            conflicts = [c.strip() for c in _strlist(o.get("conflicts")) if c.strip()][:5]
            break
    if conflicts:
        store.log(con, "rewrite_conflict", iid, items=conflicts, instruction=instruction.strip()[:200])
    pay_notes = []
    if bname == "brand_b":
        g["draft"] = re.sub(r"\[\s*결제\s*링크[^\]]*\]", "결제 방법은 따로 안내드리겠습니다.", g["draft"])
    else:
        try:
            import pay_watch
            g["draft"], g["owner_actions"], pay_notes = pay_watch.apply_links(r, g["draft"], g["owner_actions"])
        except Exception as e:
            store.log(con, "pay_link_error", iid, etype=type(e).__name__)
    warns = lint(r, g["draft"], kb, policy) + pay_notes
    store.update(con, iid, final_text=g["draft"], lint=warns, owner_actions=g["owner_actions"])
    store.log(con, "rewritten", iid, chars=len(g["draft"]), lint=warns, secs=res["secs"])
    return {"ok": True, "draft": g["draft"], "lint": warns, "owner_actions": g["owner_actions"], "conflicts": conflicts}


if __name__ == "__main__":
    c = store.connect()
    args = sys.argv[1:]
    if "--photo-sandbox-test" in args:
        print("[photo sandbox]", json.dumps(photo_sandbox_test(), ensure_ascii=False))
        sys.exit(0)
    force = "--force" in args
    ids = [a for a in args if ":" in a]
    run(c, ids=ids or None, force=force)
