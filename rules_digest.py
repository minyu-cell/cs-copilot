# -*- coding: utf-8 -*-
"""Rulebook digest: condenses rules for the prompt and detects conflicting rules for a human to resolve."""
import hashlib
import inspect
import json
import os
import sys
import time

import config
import draft
import store
import tg

OUT_PATH = os.path.join(config.DATA, "rules_digest.json")
ADD_PATH = os.path.join(config.DATA, "policy_additions.txt")
ADD_MARK = "[운영자 지시로 추가된 규칙"
RETRY_GAP_SEC = 30 * 60
KV_TRY = "rules_digest:last_try"
KV_SEEN = "rules_digest:notified"
MAX_TOPICS = 12

INSTR = """너는 브랜드A 고객 문의 답장 규칙을 정리하는 사람이다. 아래 [원천]을 읽고 JSON 하나만 출력한다(설명·코드블록·머리말 금지).

{"topics":[{"title":"주제","rules":["한 줄 규칙", ...]}, ...],
 "conflicts":[{"topic":"주제","a":"원문 짧은 인용","a_src":"위치","b":"원문 짧은 인용","b_src":"위치","recommend":"한 줄 추천"}, ...]}

[topics 규칙]
- 최대 12개 주제. 주제 예: 반품·교환 기간과 비용 / 사이즈 불편 / 보증플랜 / 파손·불량 / 배송·출고 / 결제 링크 / 말투 / 채널별 주의 / 운영자 확인이 필요한 것.
- 지금 유효한 규칙만 쓴다. 최신 날짜 지시가 옛 지시를 이긴다. '추가 규칙'이 '정책확정'보다 우선한다.
- 폐기된 옛 규칙, 근거 번호, 이력·경위 설명은 뺀다.
- 중학생도 읽을 쉬운 말로, 규칙 하나를 한 줄로. 금액·기간 같은 숫자는 원천에 있는 그대로.
- 원천에 없는 내용을 지어내지 않는다.

[conflicts 규칙]
- 같은 상황에서 서로 다른 답장이 나올 수 있는 실질 충돌만 적는다. 표현 차이, 이력 설명, 최신 지시가 옛 지시를 분명히 대체한다고 적혀 있는 경우는 제외.
- a, b 는 원천에서 짧게 그대로 인용. a_src, b_src 는 "정책확정 3번", "추가 규칙 3번", "봇 지시문", "자동 발송 기준" 같은 위치.
- recommend 는 어느 쪽으로 맞추면 좋을지 한 줄.
- 충돌이 없으면 "conflicts": [].
"""


def auto_send_lines():
    cats = list(getattr(config, "AUTO_SEND_CATEGORIES", []) or [])
    if not cats or not config.POST_ENABLED:
        return ["지금은 자동 발송이 꺼져 있어요. 모든 답장은 담당자가 카드에서 [보내기] 해야 나가요."]
    ch = {"cafe24": "자사몰 게시판", "naverpay": "네이버페이", "kakao": "카카오톡", "coupang": "쿠팡", "esm": "지마켓·옥션",
          "smartstore": "스마트스토어", "coupang2": "쿠팡(2번 계정)"}
    ch = {k: v for k, v in ch.items() if (getattr(config, "CHANNELS", {}) or {}).get(k, True)}
    on = [ch.get(c, c) for c in getattr(config, "AUTO_SEND_CHANNELS", ("cafe24", "naverpay"))]
    off = [v for k, v in ch.items() if k not in getattr(config, "AUTO_SEND_CHANNELS", ("cafe24", "naverpay"))]
    names = getattr(config, "CATEGORIES", {})
    perm = [str(names.get(c, c)) if isinstance(names.get(c, c), str) else c for c in getattr(config, "PERMANENT_APPROVAL_CATEGORIES", [])]
    skipped = [c for c in sorted(names) if c not in cats] if isinstance(names, dict) else []
    words = "·".join(getattr(config, "AUTO_PAYFLOW_BLOCK_WORDS", ()))
    ops = getattr(config, "BRAND_A_OPS_ENABLED", True)
    a, b = getattr(config, "KAKAO_SEND_HOURS", ("09:00", "18:00"))
    lines = [
        f"{', '.join(on)} 문의는 봇이 쓴 답장을 운영자 확인 없이 바로 보내요." + (f" {', '.join(off)}은 항상 카드로 와서 담당자가 [보내기] 해야 나가요." if off else ""),
        "카드로 남기는 경우: 화난 고객·민원, 대량 구매·제휴(B2B), 답장 자동 검사에서 경고가 나온 것"
        + ((f", 답장에 {words} 같은 말이 들어간 것(배송비 무료 안내는 제외" + (". 단 자동 발송 채널에서 봇이 창고 등록까지 마친 기간 안 불량 무상 교환은 자동. ESM·브랜드A 쿠팡에 섞인 브랜드B 문의는 그래도 카드)" if ops else ")")) if words else "")
        + ", 봇이 몰라서 운영자께 물어야 하는 것('확인해서 다시 안내' 답장은 보내지 않고 질문 카드로).",
        ("돈 얘기(반품비·교환비·결제 링크)나 교환·재발송 처리가 들어간 답장, AI가 판단해서 쓴 답장도 위 경우가 아니면 자동으로 보내요. 단 쿠팡은 문의창에서 외부 결제 안내를 못 하므로 돈 얘기가 붙은 건 카드로 와요."
         if ops else "돈 얘기(반품비·교환비·환불 금액)나 주문취소·교환·반품 처리 답장은 카드로 와서 담당자가 승인해야 나가요."),
        "자동 발송·자동 예약·대화형 AI(tg.py act)는 처리 기록이 없는 완료 문장('~해 드렸어요·해 두었어요·요청해 두었어요')과 약속('접수·발송해 드릴게요')을 안 보내요. 같은 대화방에 진행 중인 처리(창고 준비·예약·등록)가 있거나, '사진 보내 주시면 …접수해 드릴게요'처럼 조건이 붙은 안내·받는 분 정보를 바로 앞에서 묻는 약속은 나가요. 카드에서 사람(담당자·운영자)이 [보내기]를 누른 글은 경고와 기록만 남기고 나가요.",
        f"카카오톡은 영업일 {a}~{b} 에만 보내요. 그 밖의 시간이면 다음 영업일 {a} 에 보내요.",
    ]
    if perm or skipped:
        lines.append("자동 발송에서 빠진 문의 종류: " + ", ".join(dict.fromkeys(perm + [c for c in skipped if c not in getattr(config, "PERMANENT_APPROVAL_CATEGORIES", [])])) + ".")
    return lines


def _mtime(p):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(p)))
    except OSError:
        return "미확인"


def sources():
    """(이름, 본문, mtime) 목록. 규칙 파일은 읽기만."""
    mk = getattr(config, "CS_BRAND", "brand_a") == "brand_b"
    _kb, policy = draft.load_rules(None if mk else "brand_a")
    base, _, add = policy.partition(ADD_MARK)
    add = (ADD_MARK + add).strip() if add else ""
    cached = "정책확정.txt" in draft.RULES_FROM_CACHE
    pol_path = os.path.join(config.RULES_CACHE, "정책확정.txt") if cached else config.POLICY_PATH
    auto = "\n".join(auto_send_lines())
    code = inspect.getsource(tg.auto_eligible)
    return [
        {"name": "정책확정" + (" (저장해 둔 사본)" if cached else ""), "text": base.strip(), "mtime": _mtime(pol_path)},
        {"name": "추가 규칙", "text": add, "mtime": _mtime(ADD_PATH)},
        {"name": "봇 지시문", "text": ((draft.BRAND_B_INSTR.strip() + "\n\n" + draft.BRAND_B_CHANNEL_RULES.strip()) if mk
                                    else (draft.DRAFT_INSTR.strip() + "\n\n" + draft.CHANNEL_RULES.strip())), "mtime": _mtime(draft.__file__)},
        {"name": "자동 발송 기준", "text": auto, "mtime": _mtime(tg.__file__), "_extra": code},
    ] + ([] if mk else _oednote_src())


def _oednote_src():
    try:
        import oednote
        p = oednote._path()
        import draft
        txt = draft._timed_read(p)
    except Exception:
        return []
    import re as _re
    txt = _re.sub(r"^근거 사례:.*$", "", txt, flags=_re.M)
    return [{"name": "오답노트", "text": txt.strip(), "mtime": _mtime(p)}]


def digest_hash(srcs):
    h = hashlib.sha256()
    for s in srcs:
        h.update(("\x00" + s["name"] + "\x01" + s["text"] + "\x01" + s.get("_extra", "")).encode("utf-8"))
    return h.hexdigest()


def build_prompt(srcs):
    ins = INSTR
    if getattr(config, "CS_BRAND", "brand_a") == "brand_b":
        ins = ins.replace("브랜드A", "브랜드B").replace(" / 보증플랜", "")
    parts = [ins, "[원천]"]
    for s in srcs:
        parts.append(f"===== {s['name']} =====\n{s['text'] or '(없음)'}")
    parts.append("위 원천만 근거로 JSON 하나만 출력한다.")
    return "\n\n".join(parts)


def _s(v, n=400):
    return " ".join(str(v or "").split())[:n]


def parse(out):
    """LLM 출력 → (topics, conflicts). 형식이 틀리면 ValueError."""
    t = out or ""
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("JSON 없음")
    d = json.JSONDecoder(strict=False).decode(t[i:j + 1])
    if not isinstance(d, dict) or not isinstance(d.get("topics"), list) or not isinstance(d.get("conflicts", []), list):
        raise ValueError("형식 다름")
    topics = []
    for x in d["topics"][:MAX_TOPICS]:
        if not isinstance(x, dict):
            continue
        rules = [_s(r) for r in (x.get("rules") or []) if _s(r)] if isinstance(x.get("rules"), list) else []
        if _s(x.get("title")) and rules:
            topics.append({"title": _s(x["title"], 60), "rules": rules})
    if not topics:
        raise ValueError("주제 0개")
    conflicts = []
    for x in d.get("conflicts") or []:
        if isinstance(x, dict) and _s(x.get("a")) and _s(x.get("b")):
            conflicts.append({k: _s(x.get(k)) for k in ("topic", "a", "a_src", "b", "b_src", "recommend")})
    return topics, conflicts


def load():
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d):
    tmp = OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT_PATH)


def _ckey(c):
    return hashlib.sha256((c.get("a", "") + "\x00" + c.get("b", "")).encode("utf-8")).hexdigest()[:16]


HOLD_SEC = 6 * 3600
KV_PENDING = "rules_digest:pending"


def _notify_new(con, conflicts, send=None):
    seen = store.kv_get(con, KV_SEEN) or []
    pend = store.kv_get(con, KV_PENDING) or {}
    now = time.time()
    keys = [_ckey(c) for c in conflicts]
    pend = {k: pend.get(k, now) for k in keys}
    store.kv_set(con, KV_PENDING, pend)
    due = [c for c, k in zip(conflicts, keys) if k not in seen and now - pend[k] >= HOLD_SEC]
    if not due:
        return 0
    ask_staff(con, due, send=send)
    store.kv_set(con, KV_SEEN, (list(seen) + [_ckey(c) for c in due])[-300:])
    store.log(con, "rules_conflict_alert", None, n=len(due))
    return len(due)


KV_ASK = "rules_digest:ask:"


def ask_staff(con, conflicts, send=None):
    t = None if send else tg.make_tg()
    for c in conflicts[:3]:
        k = _ckey(c)
        store.kv_set(con, KV_ASK + k, c)
        text = (f"⚠️ 담당자님, CS봇 답장 규칙 두 줄이 서로 달라요 — 하나 골라 주세요 (봇이 답장 쓸 때 헷갈림)\n\n"
                f"· {c.get('topic') or '주제 미확인'}\n"
                f"A({c.get('a_src')}): {str(c.get('a'))[:160]}\n"
                f"B({c.get('b_src')}): {str(c.get('b'))[:160]}\n"
                f"권고: {str(c.get('recommend'))[:220]}\n\n"
                f"👉 담당자님 할 일: 아래 버튼 하나. 누르면 그대로 규칙에 넣고 봇이 다음 답장부터 따라요.")
        btns = [("A로", f"rc|a|{k}"), ("B로", f"rc|b|{k}"), ("권고대로", f"rc|r|{k}")]
        if send:
            send(text, buttons=btns)
        else:
            t.send(text, buttons=btns, log="main", name=f"{time.strftime('%Y%m%d_%H%M%S')}_rules_conflict.txt")
    store.log(con, "rules_conflict_ask", None, n=min(3, len(conflicts)))


def handle_callback(con, tgo, arg, message_id=None, cb_id=None, who=None):
    what, _, k = arg.partition("|")
    c = store.kv_get(con, KV_ASK + k)
    if not c:
        tgo.answer_cb(cb_id, "질문 기록을 못 찾았어요"); return "missing"
    if store.kv_get(con, KV_ASK + k + ":done"):
        tgo.answer_cb(cb_id, "이미 골랐어요"); return "already"
    chosen = {"a": c.get("a"), "b": c.get("b"), "r": c.get("recommend")}.get(what)
    if not chosen:
        tgo.answer_cb(cb_id, "알 수 없는 선택"); return "bad"
    lab = {"a": "A", "b": "B", "r": "권고"}[what]
    line = (f"- ({time.strftime('%m/%d')} {who or '담당자'} 결정 · 규칙 충돌 해소, '{c.get('a_src')}'·'{c.get('b_src')}' 줄보다 우선) "
            f"{c.get('topic') or ''}: {chosen}")
    with open(ADD_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    store.kv_set(con, KV_ASK + k + ":done", {"pick": what, "at": time.strftime("%Y-%m-%d %H:%M"), "by": who})
    store.log(con, "rules_conflict_resolved", None, pick=what, by=who, text=line[:300])
    tgo.answer_cb(cb_id, f"{lab}로 규칙에 넣었어요")
    tgo.clear_buttons(message_id, f"📌 {who or '담당자'}님이 {lab}로 골랐어요 → 규칙에 넣음. 다음 답장부터 이렇게 써요.\n"
                                  f"(되돌리기 = data/policy_additions.txt 마지막 줄 삭제)")
    return "resolved"


def check_pending(con, send=None):
    """규칙이 안 바뀐 회차에도 6시간 지난 충돌을 알린다(LLM 호출 없음)."""
    return _notify_new(con, load().get("conflicts") or [], send=send)


def maybe_run(con, force=False, send=None):
    """바뀌었을 때만 요약·점검. 돌려주는 값 = 한 줄 상태 문자열."""
    srcs = sources()
    h = digest_hash(srcs)
    prev = load()
    if not force and prev.get("hash") == h and prev.get("ok"):
        n = check_pending(con, send=send)
        return "변경 없음" + (f" · 6시간 넘은 충돌 알림 {n}건" if n else "")
    last = float(store.kv_get(con, KV_TRY, 0) or 0)
    if not force and time.time() - last < RETRY_GAP_SEC:
        return "건너뜀: 30분 안에 이미 시도"
    store.kv_set(con, KV_TRY, time.time())
    res = draft.call_claude(build_prompt(srcs), "rules_digest")
    out = {"hash": h, "checked_at": time.strftime("%Y-%m-%d %H:%M"), "ok": True, "error": "",
           "topics": prev.get("topics") or [], "conflicts": prev.get("conflicts") or [],
           "auto_send": auto_send_lines(), "sources": [{"name": s["name"], "mtime": s["mtime"]} for s in srcs]}
    try:
        if res["rc"] != 0:
            raise ValueError("AI 호출 실패" + (" (사용 한도·로그인)" if res.get("fatal") else f" (rc={res['rc']})"))
        out["topics"], out["conflicts"] = parse(res["out"])
    except ValueError as e:
        out["ok"], out["error"] = False, f"요약을 새로 만들지 못했어요: {e} — 아래는 이전 점검 내용"
        out["hash"] = prev.get("hash") or ""
        _save(out)
        store.log(con, "rules_digest_error", None, err=str(e)[:150], secs=res.get("secs"))
        return "실패: " + str(e)
    _save(out)
    n = _notify_new(con, out["conflicts"], send=send)
    store.log(con, "rules_digest", None, topics=len(out["topics"]), conflicts=len(out["conflicts"]), alerted=n, secs=res.get("secs"))
    return f"갱신: 주제 {len(out['topics'])}개, 충돌 {len(out['conflicts'])}건, 새 알림 {n}건 ({res.get('secs')}초)"


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "dry":
        ss = sources()
        for s in ss:
            print(f"[{s['name']}] {len(s['text'])}자 · 수정 {s['mtime']}")
        print("프롬프트", len(build_prompt(ss)), "자")
        print("해시", digest_hash(ss))
        print("저장된 해시", load().get("hash") or "없음")
    else:
        c = store.connect()
        print(maybe_run(c, force=(mode == "force")))
