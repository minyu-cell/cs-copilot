# -*- coding: utf-8 -*-
"""Learn: compares AI drafts with replies humans actually sent and proposes one-line rules."""
import difflib
import fcntl
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time

import config
import store

BASE = os.path.dirname(os.path.abspath(__file__))
ADD_PATH = os.environ.get("LEARN_POLICY_PATH") or os.path.join(config.DATA, "policy_additions.txt")
LOCK_PATH = os.path.join(config.DATA, "learn.lock")
CWD = "/tmp/brand_a_cs_learn"
BRAND = getattr(config, "CS_BRAND", "brand_a") or "brand_a"
MIN_ITEMS = 3
FOLLOW_PREFIX = "[이미 보낸 답장 뒤에"
BOT_DIFF_KINDS = ("pay_detected", "pay_auto_action", "auto_sent", "followup_sent", "followup_requested")
NUM_POLICY_RX = re.compile(r"\d[\d,.]*\s*(원|일|개월|달|주|년|시간|%|퍼센트|회|개)")
EVAL_DROP_ALERT = 3
ENV_PATH = os.path.expanduser("~/.local/bin") + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

PROMPT = """너는 브랜드A CS 답장 규칙을 관리하는 사람이다. 아래는 지난 기간 AI 초안을 운영자가 고친 기록(초안→실제 보낸 답)과 운영자 수정 지시다.
여기서 '앞으로도 이렇게 답하라'는 규칙 후보를 뽑는다. JSON 하나만 출력한다(설명·코드블록 금지).

{{"rules":[{{"line":"- ({md} 자동학습) 원칙 한 줄","why_ko":"왜 이 규칙인지 쉬운 말 한 줄","count":2,"example_ids":["id",...]}}],
 "policy_checks":[{{"summary_ko":"한 줄","count":1}}]}}

[규칙 후보 조건 — 꼭 지킨다]
- 운영자 원칙: "충돌 일어날 만한 너무 디테일한 규칙은 세우지 말자". 후보는 원칙 한 줄로만 쓴다.
- 서로 다른 문의 2건 이상에서 같은 방향으로 반복된 수정만 후보로 만든다. 1건짜리 사정·말투/표현 취향·글자 수·수치 세부는 후보로 만들지 않는다.
- 금액·기간·횟수 같은 숫자 정책이 바뀐 것으로 보이면 rules 에 넣지 말고 policy_checks 에 "정책 확인 필요" 한 줄로.
- 아래 [현재 규칙]에 이미 있는 내용은 넣지 않는다. 현재 규칙과 반대되는 수정이면 rules 에 넣지 말고 policy_checks 로.
- line 은 반드시 "- ({md} 자동학습) " 으로 시작하는 한 줄, 120자 이내. 고객 이름·주문번호·전화번호·특정 상품 건 사정은 쓰지 않는다.
- count = 근거가 된 서로 다른 문의 수, example_ids = 근거 문의 id(아래 [기록]의 id 그대로).
- 후보가 없으면 {{"rules":[],"policy_checks":[]}}. 억지로 만들지 않는다. 최대 5개.

[현재 규칙 — 정책확정 + 운영자 지시로 추가된 규칙]
{policy}
[현재 규칙 끝]

[기록]
{records}
[기록 끝]
"""


def _since(con, arg=None):
    if arg:
        m = re.fullmatch(r"(\d+)d", arg.strip())
        if not m:
            raise SystemExit("--since 는 30d 같은 형식")
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - int(m.group(1)) * 86400))
    v = store.kv_get(con, "learn_at")
    return v or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 7 * 86400))


def collect(con, since):
    """반환 records(list of dict: id, kind, channel, q, draft, final, instruction)."""
    kinds = lambda iid: {k for (k,) in con.execute("SELECT DISTINCT kind FROM events WHERE inquiry_id=?", (iid,))}
    touched = [r[0] for r in con.execute(
        "SELECT DISTINCT inquiry_id FROM events WHERE kind IN ('edited','rewritten','rewrite_requested','rewrite_conflict') "
        "AND t>=? AND inquiry_id IS NOT NULL", (since,))]
    recs = []
    for iid in touched:
        row = store.get(con, iid)
        if not row:
            continue
        ks = kinds(iid)
        ins = store.kv_get(con, f"rewrite_req:{iid}")
        if not ins:
            c = con.execute("SELECT detail FROM events WHERE inquiry_id=? AND kind='rewrite_conflict' ORDER BY seq DESC LIMIT 1",
                            (iid,)).fetchone()
            ins = (json.loads(c[0] or "{}").get("instruction") if c else None) or None
        if not isinstance(ins, str) or ins.strip().startswith(FOLLOW_PREFIX):
            ins = None
        d, f = (row.get("draft") or "").strip(), (row.get("final_text") or "").strip()
        pair_ok = bool(d and f and d != f and row.get("status") == "sent"
                       and not ks & {"followup_sent", "followup_requested"}
                       and ks & {"edited", "rewritten"})
        if not pair_ok and not ins:
            continue
        recs.append({"id": iid, "kind": "직접 고침" if "edited" in ks else "지시로 다시 씀", "channel": row.get("channel"),
                     "q": (row.get("body") or "")[:400], "draft": d[:1200] if pair_ok else "", "final": f[:1200] if pair_ok else "",
                     "instruction": (ins or "")[:600]})
    seen = {r["id"] for r in recs}
    for (iid,) in con.execute("SELECT DISTINCT inquiry_id FROM events WHERE kind='sent' AND t>=? AND inquiry_id IS NOT NULL", (since,)).fetchall():
        if iid in seen:
            continue
        row = store.get(con, iid)
        if not row or row.get("status") != "sent":
            continue
        d, f = (row.get("draft") or "").strip(), (row.get("final_text") or "").strip()
        if not (d and f and d != f) or kinds(iid) & set(BOT_DIFF_KINDS) or difflib.SequenceMatcher(None, d, f).ratio() >= 0.9:
            continue
        recs.append({"id": iid, "kind": "초안과 다르게 나감(고친 경위 기록 없음 — 운영자 수정인지 불확실)", "channel": row.get("channel"),
                     "q": (row.get("body") or "")[:400], "draft": d[:1200], "final": f[:1200], "instruction": ""})
    return recs


def raw_diff_count(con, since):
    """참고용: draft≠final_text 로 보낸 문의 전체(봇이 바꾼 것 포함) / 봇 변경 사유 없는 것."""
    sent = [r[0] for r in con.execute("SELECT DISTINCT inquiry_id FROM events WHERE kind IN ('sent','auto_sent') AND t>=?", (since,))]
    raw = unexplained = 0
    for iid in sent:
        row = store.get(con, iid)
        if not row:
            continue
        d, f = (row.get("draft") or "").strip(), (row.get("final_text") or "").strip()
        if d and f and d != f:
            raw += 1
            ks = {k for (k,) in con.execute("SELECT DISTINCT kind FROM events WHERE inquiry_id=?", (iid,))}
            if not ks & set(BOT_DIFF_KINDS) and difflib.SequenceMatcher(None, d, f).ratio() < 0.9:
                unexplained += 1
    return raw, unexplained


def stats(con, since):
    recs = collect(con, since)
    raw, unex = raw_diff_count(con, since)
    return {"since": since, "draft≠final(전체)": raw, "봇변경사유없음": unex, "운영자_고친쌍": sum(1 for r in recs if r["draft"] and "불확실" not in r["kind"]), "경위없는차이": sum(1 for r in recs if "불확실" in r["kind"]),
            "수정지시": sum(1 for r in recs if r["instruction"]), "학습대상문의": len(recs)}


def call_claude(prompt, tag):
    import draft
    os.makedirs(CWD, exist_ok=True)
    env = draft._claude_env()
    env["PATH"] = ENV_PATH + ":" + env.get("PATH", "")
    t0 = time.time()
    p = subprocess.Popen(config.CLAUDE_CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         cwd=CWD, env=env, encoding="utf-8", start_new_session=True)
    try:
        out, err = p.communicate(prompt, timeout=config.CLAUDE_TIMEOUT)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        rc = "timeout"
    for name, body in ((f"learn_{tag}.prompt.txt", prompt), (f"learn_{tag}.stdout.txt", out or "")):
        fd = os.open(os.path.join(config.RAW, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
    return {"rc": rc, "secs": round(time.time() - t0, 1), "out": out or "", "err": (err or "")[:300]}


def _records_text(recs):
    out = []
    for r in recs:
        s = f"### id={r['id']} · {r['channel']} · {r['kind']}\n[고객 문의] {r['q']}\n"
        if r["draft"]:
            s += f"[AI 초안]\n{r['draft']}\n[실제 보낸 답]\n{r['final']}\n"
        if r["instruction"]:
            s += f"[운영자 수정 지시] {r['instruction']}\n"
        out.append(s)
    return "\n".join(out)


def _existing_rules_text():
    import draft
    _, policy = draft.load_rules()
    if ADD_PATH != os.path.join(config.DATA, "policy_additions.txt") and os.path.exists(ADD_PATH):
        policy += "\n" + open(ADD_PATH, encoding="utf-8").read()
    return policy


def extract(recs):
    """반환 {rules, policy_checks, dropped, err}. 코드 관문: 2건 미만·근거 id 없음·숫자 정책·이미 있는 줄·여러 줄 → 뺌."""
    import draft
    md = time.strftime("%m/%d")
    policy = _existing_rules_text()
    prompt = PROMPT.format(md=md, policy=policy, records=_records_text(recs))
    res = call_claude(prompt, time.strftime("%Y%m%d_%H%M%S"))
    o = draft._parse_obj(res["out"]) if res["rc"] == 0 else None
    if not isinstance(o, dict):
        return {"rules": [], "policy_checks": [], "dropped": [], "err": f"응답 해석 실패(rc={res['rc']}, {res['secs']}초)"}
    ids = {r["id"] for r in recs}
    try:
        existing = open(ADD_PATH, encoding="utf-8").read()
    except OSError:
        existing = ""
    rules, checks, dropped = [], [], []
    for c in o.get("policy_checks") or []:
        if isinstance(c, dict) and str(c.get("summary_ko") or "").strip():
            checks.append({"summary_ko": str(c["summary_ko"]).strip()[:160], "count": int(c.get("count") or 0)})
    for r in (o.get("rules") or [])[:5]:
        if not isinstance(r, dict):
            continue
        line = " ".join(str(r.get("line") or "").split())
        ex = [i for i in (r.get("example_ids") or []) if i in ids]
        why = " ".join(str(r.get("why_ko") or "").split())[:160]
        if not line.startswith(f"- ({md} 자동학습)"):
            line = f"- ({md} 자동학습) " + line.lstrip("- ").strip()
        body = line.split(")", 1)[-1].strip()
        if len(set(ex)) < 2:
            dropped.append({"line": line, "why": "근거 문의 2건 미만"})
            continue
        if NUM_POLICY_RX.search(body):
            checks.append({"summary_ko": "숫자 정책이 들어간 후보 — " + body[:120], "count": len(set(ex))})
            continue
        if not body or len(body) > 160 or body in existing:
            dropped.append({"line": line, "why": "빈 줄·너무 김·이미 있음"})
            continue
        rules.append({"line": line, "why_ko": why, "count": len(set(ex)), "example_ids": sorted(set(ex))[:5]})
    return {"rules": rules, "policy_checks": checks, "dropped": dropped, "err": ""}


def run(con, dry=False, since_arg=None, test=False, tg=None):
    since = _since(con, since_arg)
    recs = collect(con, since)
    st = {"since": since, "items": len(recs)}
    if len(recs) < MIN_ITEMS:
        if not dry:
            store.log(con, "learn_skipped", None, n=len(recs), since=since, test=test)
            if not test:
                store.kv_set(con, "learn_at", store.now())
        return dict(st, result=f"건너뜀: 학습 대상 {len(recs)}건(<{MIN_ITEMS})")
    t0 = store.now()
    ex = extract(recs)
    st.update(rules=len(ex["rules"]), checks=len(ex["policy_checks"]), dropped=len(ex["dropped"]), err=ex["err"])
    if ex["err"]:
        if not dry:
            store.log(con, "learn_error", None, err=ex["err"])
        return dict(st, result="실패: " + ex["err"])
    if dry:
        for i, r in enumerate(ex["rules"], 1):
            print(f"[후보 {i}] {r['line']}\n    왜: {r['why_ko']} · 근거 {r['count']}건 {', '.join(r['example_ids'])}")
        for c in ex["policy_checks"]:
            print(f"[정책 확인] {c['summary_ko']} ({c['count']}건)")
        for d in ex["dropped"]:
            print(f"[뺌] {d['why']}: {d['line']}")
        return dict(st, result="dry")
    if tg is None:
        import tg as tgmod
        tg = tgmod.make_tg()
    mark = "[시험] " if test else ""
    n = len(ex["rules"])
    for i, r in enumerate(ex["rules"], 1):
        store.log(con, "learn_proposed", None, line=r["line"], why=r["why_ko"], count=r["count"], ids=r["example_ids"])
        seq = con.execute("SELECT MAX(seq) FROM events WHERE kind='learn_proposed'").fetchone()[0]
        text = store.mask_phone(
            f"🧠 {mark}CS 답장 규칙 후보 {i}/{n} (지난 기간 운영자가 고친 답에서 뽑았어요)\n{r['line']}\n"
            f"· 왜: {r['why_ko']}\n· 근거: 문의 {r['count']}건 ({', '.join(r['example_ids'])})\n"
            "👉 운영자 할 일: 앞으로도 이렇게 답할지 골라 주세요.")
        tg.send(text, buttons=[("📌 규칙에 넣기", f"lr|a|{seq}"), ("버리기", f"lr|n|{seq}")],
                name=f"{time.strftime('%Y%m%d_%H%M%S')}_learn_{seq}.txt")
    if ex["policy_checks"]:
        tg.send(store.mask_phone(f"⚠️ {mark}정책 확인 필요 — 운영자 수정이 정해진 정책(숫자·기준)과 달라 보여요. 규칙 후보로는 안 올렸어요.\n"
                                 + "\n".join(f"· {c['summary_ko']} ({c['count']}건)" for c in ex["policy_checks"])))
    if not test:
        store.kv_set(con, "learn_at", t0)
    store.log(con, "learn_run", None, items=len(recs), rules=n, checks=len(ex["policy_checks"]), dropped=len(ex["dropped"]), test=test)
    return dict(st, result=f"카드 {n}장 · 정책 확인 {len(ex['policy_checks'])}줄")


def _room(tg, text, reply_to=None):
    if getattr(tg, "dry", True) or not hasattr(tg, "api"):
        return tg.send(text, reply_to=reply_to)
    p = {"chat_id": tg.chat_id, "text": text[:4000], "disable_web_page_preview": True}
    if reply_to and str(reply_to).isdigit():
        p["reply_to_message_id"] = int(reply_to)
    return str(tg.api("sendMessage", **p)["message_id"])


def _drop_buttons(tg, message_id):
    if getattr(tg, "dry", True) or not hasattr(tg, "api") or not str(message_id or "").isdigit():
        return
    try:
        tg.api("editMessageReplyMarkup", chat_id=tg.chat_id, message_id=int(message_id), reply_markup={"inline_keyboard": []})
    except Exception:
        pass


def _remove_line(path, line):
    lines = open(path, encoding="utf-8").read().splitlines()
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip() == line.strip():
            del lines[i]
            break
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))


def _digest_conflicts():
    try:
        import rules_digest
        return len(rules_digest.load().get("conflicts") or [])
    except Exception:
        return None


def handle_callback(con, tg, arg, message_id=None, cb_id=None, add_path=None, spawn=True):
    """tg.py 'lr' 분기. arg = 'a|seq' / 'n|seq'. 📌 = 줄 추가 후 점검은 백그라운드(learn.py adopt)."""
    add_path = add_path or ADD_PATH
    what, _, seq = arg.partition("|")
    r = con.execute("SELECT detail FROM events WHERE seq=? AND kind='learn_proposed'", (int(seq or 0),)).fetchone()
    if not r:
        tg.answer_cb(cb_id, "기록을 못 찾았어요")
        return "missing"
    done = con.execute("SELECT 1 FROM events WHERE kind IN ('learn_adopted','learn_skipped_rule') AND json_extract(detail,'$.seq')=?",
                       (int(seq),)).fetchone()
    if done:
        tg.answer_cb(cb_id, "이미 골랐어요")
        return "already"
    d = json.loads(r[0] or "{}")
    if what != "a":
        store.log(con, "learn_skipped_rule", None, seq=int(seq))
        tg.answer_cb(cb_id, "버렸어요")
        _drop_buttons(tg, message_id)
        _room(tg, "🗑 이 후보는 버렸어요. 규칙은 그대로예요.", reply_to=message_id)
        return "skipped"
    line = d["line"]
    store.log(con, "learn_adopted", None, seq=int(seq), line=line)
    tg.answer_cb(cb_id, "넣었어요 — 충돌·회귀 점검 중")
    _drop_buttons(tg, message_id)
    _room(tg, "📌 규칙에 넣었어요. 충돌 점검·회귀 시험을 돌리고 끝나면 여기에 한 줄로 알려 드릴게요(3~5분).", reply_to=message_id)
    if spawn:
        env = dict(os.environ, PATH=ENV_PATH + ":" + os.environ.get("PATH", ""))
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "adopt", str(seq), str(message_id or "")], cwd=BASE, env=env,
                         stdout=open(os.path.join(config.LOG_DIR, "learn_adopt.log"), "a"), stderr=subprocess.STDOUT,
                         start_new_session=True)
    return "adopted"


def _digest_real(con):
    """반환 (충돌 수 or None, 상태 문자열)."""
    import rules_digest
    s = rules_digest.maybe_run(con, force=True)
    m = re.search(r"충돌 (\d+)건", s or "")
    return (int(m.group(1)) if m and s.startswith("갱신") else None), s


def _pass_count(path):
    try:
        d = json.load(open(path, encoding="utf-8"))
    except Exception:
        return None, None
    res = d.get("results") or {}
    items = (res.get("results") if isinstance(res, dict) else res) or []
    return sum(1 for r in items if r.get("success")), len(items)


def _eval_real():
    """반환 (통과, 총, 지난번 통과, 지난번 총, 오류문)."""
    last = os.path.join(config.DATA, "eval", "last.json")
    y, yn = _pass_count(last)
    m0 = os.path.getmtime(last) if os.path.exists(last) else 0
    env = dict(os.environ, PATH=ENV_PATH + ":" + os.environ.get("PATH", ""))
    try:
        p = subprocess.run(["/bin/zsh", os.path.join(BASE, "eval", "run.sh"), "20"], cwd=BASE, env=env,
                           capture_output=True, text=True, timeout=40 * 60)
        tail = (p.stdout + p.stderr).strip().splitlines()
        err = "" if p.returncode == 0 else (tail[-1][:150] if tail else f"rc={p.returncode}")
    except subprocess.TimeoutExpired:
        err = "40분 넘게 안 끝남"
    if not os.path.exists(last) or os.path.getmtime(last) == m0:
        return None, None, y, yn, err or "결과 파일이 안 바뀜"
    x, xn = _pass_count(last)
    return x, xn, y, yn, ""


def adopt_job(con, tg, seq, message_id=None, add_path=None, digest=None, eval_fn=None):
    add_path = add_path or ADD_PATH
    digest = digest or _digest_real
    eval_fn = eval_fn or _eval_real
    r = con.execute("SELECT detail FROM events WHERE kind='learn_adopted' AND json_extract(detail,'$.seq')=? ORDER BY seq DESC LIMIT 1",
                    (int(seq),)).fetchone()
    if not r:
        return "missing"
    d = json.loads(r[0] or "{}")
    line = d["line"]
    lk = open(LOCK_PATH, "w")
    fcntl.flock(lk, fcntl.LOCK_EX)
    before = d["conflicts_before"] if "conflicts_before" in d else _digest_conflicts()
    if os.path.exists(add_path):
        shutil.copy2(add_path, add_path + ".bak-learn-" + time.strftime("%Y%m%d_%H%M%S"))
    with open(add_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    after, s = digest(con)
    if after is None or (after > (before or 0)):
        _remove_line(add_path, line)
        if after is None:
            msg = f"⚠️ 충돌 점검이 안 돼서 방금 규칙은 다시 뺐어요({(s or '')[:80]}). 다음 주 후보로 다시 올라오면 그때 넣어 주세요."
        else:
            msg = f"⚠️ 충돌 {after - (before or 0)}건이 새로 생겨서 방금 규칙은 안 넣었어요(다시 뺐어요). 충돌 내용은 대시보드 CS 지침에 있어요."
            digest(con)
        store.log(con, "learn_reverted", None, seq=int(seq), conflicts_before=before, conflicts_after=after, state=(s or "")[:120])
        _room(tg, msg, reply_to=message_id)
        return "reverted"
    x, xn, y, yn, err = eval_fn()
    if x is None:
        msg = f"⚠️ 넣었어요 · 충돌 0건 · 회귀 시험은 못 돌렸어요({err}) — 확인 필요"
    else:
        msg = f"✅ 넣었어요 · 충돌 {after}건 · 회귀 시험 통과 {x}/{xn}" + (f" (지난번 {y}/{yn})" if y is not None else "")
        if y is not None and y - x > EVAL_DROP_ALERT:
            msg = "⚠️ " + msg[2:] + " — 확인 필요(지난번보다 많이 떨어졌어요)"
    store.log(con, "learn_checked", None, seq=int(seq), conflicts_before=before, conflicts=after, eval_pass=x, eval_total=xn, prev_pass=y, err=err[:120])
    _room(tg, msg, reply_to=message_id)
    return "ok"


class _FakeTG:
    dry = True
    chat_id = "fake"

    def __init__(self):
        self.out = []

    def send(self, text, buttons=None, reply_to=None, **k):
        self.out.append((text, [b for b in (buttons or [])]))
        return str(len(self.out))

    def answer_cb(self, cb_id, text=""):
        self.out.append(("[cb] " + text, []))


def selftest():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="learn_selftest_")
    add = os.path.join(tmp, "policy_additions.txt")
    open(add, "w", encoding="utf-8").write("- 기존 규칙 한 줄\n")
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(store.SCHEMA)
    tg = _FakeTG()
    global LOCK_PATH
    LOCK_PATH = os.path.join(tmp, "learn.lock")
    out = {}

    def propose(line):
        store.log(con, "learn_proposed", None, line=line, why="시험", count=2, ids=["x:1", "x:2"])
        return con.execute("SELECT MAX(seq) FROM events").fetchone()[0]


    s1 = propose("- 시험 규칙 A")
    out["1_cb"] = handle_callback(con, tg, f"a|{s1}", message_id="11", add_path=add, spawn=False)
    con.execute("UPDATE events SET detail=json_set(detail,'$.conflicts_before',0) WHERE kind='learn_adopted'")
    out["1_job"] = adopt_job(con, tg, s1, "11", add_path=add, digest=lambda c: (0, "갱신: 충돌 0건"),
                             eval_fn=lambda: (15, 20, 16, 20, ""))
    out["1_line_kept"] = "시험 규칙 A" in open(add, encoding="utf-8").read()
    out["1_again"] = handle_callback(con, tg, f"a|{s1}", message_id="11", add_path=add, spawn=False)

    s2 = propose("- 시험 규칙 B")
    handle_callback(con, tg, f"a|{s2}", message_id="12", add_path=add, spawn=False)
    con.execute("UPDATE events SET detail=json_set(detail,'$.conflicts_before',0) WHERE kind='learn_adopted'")
    out["2_job"] = adopt_job(con, tg, s2, "12", add_path=add, digest=lambda c: (2, "갱신: 충돌 2건"), eval_fn=lambda: (0, 0, 0, 0, ""))
    out["2_line_removed"] = "시험 규칙 B" not in open(add, encoding="utf-8").read()

    s3 = propose("- 시험 규칙 C")
    handle_callback(con, tg, f"a|{s3}", message_id="13", add_path=add, spawn=False)
    con.execute("UPDATE events SET detail=json_set(detail,'$.conflicts_before',0) WHERE kind='learn_adopted'")
    adopt_job(con, tg, s3, "13", add_path=add, digest=lambda c: (0, "갱신: 충돌 0건"), eval_fn=lambda: (12, 20, 16, 20, ""))

    s4 = propose("- 시험 규칙 D")
    handle_callback(con, tg, f"a|{s4}", message_id="14", add_path=add, spawn=False)
    out["4_job"] = adopt_job(con, tg, s4, "14", add_path=add, digest=lambda c: (None, "실패: AI 호출 실패"), eval_fn=lambda: (0, 0, 0, 0, ""))

    s5 = propose("- 시험 규칙 E")
    out["5_cb"] = handle_callback(con, tg, f"n|{s5}", message_id="15", add_path=add, spawn=False)
    out["final_file"] = open(add, encoding="utf-8").read().splitlines()
    out["backups"] = len([f for f in os.listdir(tmp) if ".bak-learn-" in f])
    out["messages"] = [t for t, _ in tg.out]
    shutil.rmtree(tmp)
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    cmd = a[0] if a else "run"
    since_arg = a[a.index("--since") + 1] if "--since" in a else None
    if cmd == "selftest":
        print(json.dumps(selftest(), ensure_ascii=False, indent=1))
        sys.exit(0)
    c = store.connect()
    if cmd == "stats":
        print(json.dumps(stats(c, _since(c, since_arg)), ensure_ascii=False))
    elif cmd == "adopt":
        import tg as tgmod
        print("[learn adopt]", store.now(), a[1], adopt_job(c, tgmod.make_tg(), a[1], a[2] if len(a) > 2 else None))
    else:
        print("[learn]", store.now(), json.dumps(run(c, dry="--dry" in a, since_arg=since_arg, test="--test" in a), ensure_ascii=False))
