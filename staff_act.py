#!/usr/bin/env python3
"""Staff command queue: lets a teammate list / view / act on inquiries without touching the bot directly."""
import json
import os
import plistlib
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
Q = os.path.join(HERE, "data", "staff_q")
LOG = os.path.join(HERE, "logs", "staff_act.log")
PLIST = {"brand_a": os.path.join(HERE, "ops", "com.brand_a.cs.tg.plist"),
         "brand_b": os.path.join(HERE, "ops", "com.brand_b_mall.cs.tg.plist"),
         "brand_c": os.path.expanduser("~/Library/LaunchAgents/com.brand_c.cs.tg.plist")}
PY = sys.executable
WAIT = 200
RUN_TIMEOUT = 180


def _arg(a, name, default=None):
    if name in a:
        i = a.index(name)
        v = a[i + 1] if i + 1 < len(a) else default
        del a[i:i + 2]
        return v
    return default


def _flag(a, name):
    if name in a:
        a.remove(name)
        return True
    return False


def _env(brand):
    env = dict(os.environ)
    try:
        with open(PLIST[brand], "rb") as f:
            env.update(plistlib.load(f).get("EnvironmentVariables", {}))
    except Exception:
        pass
    env["CS_BRAND"] = brand
    return env


def _log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")


def _store(brand):
    os.environ["CS_BRAND"] = brand
    sys.path.insert(0, HERE)
    import store
    return store


def _fix_pending():
    try:
        sys.path.insert(0, HERE)
        import fixlog
        fixlog.sync()
        return len(fixlog.pending(fixlog.load()["items"]))
    except Exception:
        return 0


FIX_ACTIONS = ("reply", "final", "fsend", "rewrite", "edit", "ar", "redo")


def cmd_list(brand):
    n = _fix_pending()
    if n:
        print(f"📝 원인 분류 안 된 고친 답 {n}건 — cs-staff fixes 로 보고 cs-staff fix 로 분류(같은 실수 재발 막기)\n")
    store = _store(brand)
    con = store.connect()
    rows = store.by_status(con, "new", "drafted", "carded", "held")
    if not rows:
        print("처리 대기 문의 없음")
        return 0
    for r in rows:
        d = store.row_to_dict(r) if not isinstance(r, dict) else r
        body = (d.get("body") or "").replace("\n", " ")[:80]
        draft = (d.get("draft") or "").replace("\n", " ")[:80]
        print(f"[{d['id']}] {d.get('status')} · {d.get('channel')} · {d.get('category') or ''} · 주문 {d.get('order_no') or '-'}")
        print(f"   고객: {body}")
        print(f"   초안: {draft}")
    return 0


def cmd_show(brand, iid):
    store = _store(brand)
    con = store.connect()
    r = store.get(con, iid)
    if not r:
        print("없는 문의id:", iid)
        return 1
    d = store.row_to_dict(r) if not isinstance(r, dict) else r
    for k in ("id", "status", "channel", "category", "risk", "customer_masked", "order_no", "title", "body",
              "draft", "final_text", "owner_actions", "unknowns", "lint", "order_json"):
        v = d.get(k)
        if v not in (None, "", "[]", "{}"):
            print(f"## {k}\n{v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1)}")
    return 0


def cmd_act(brand, action, iid, who, text):
    os.makedirs(Q, exist_ok=True)
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    req = {"id": jid, "brand": brand, "action": action, "iid": iid, "text": text, "who": who,
           "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    tmp = os.path.join(Q, jid + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(req, f, ensure_ascii=False)
    os.rename(tmp, os.path.join(Q, jid + ".req.json"))
    res_p = os.path.join(Q, jid + ".res.json")
    t0 = time.time()
    while time.time() - t0 < WAIT:
        if os.path.exists(res_p):
            res = json.load(open(res_p, encoding="utf-8"))
            print(res.get("out", "").strip() or "(출력 없음)")
            print("→", "실행 끝(결과 = 위 [tg act] 줄 끝 단어: sent·approved·held·missing·blocked 등)" if res.get("rc") == 0 else f"실패 rc={res.get('rc')}")
            if res.get("rc") == 0 and text and action in FIX_ACTIONS:
                print(f"📝 봇 초안을 고쳐 보냈으면 원인 분류: cs-staff fix {iid} <지식|조회|약속|예외|문구> --ref <E코드·파일> \"무엇을 고쳤나\""
                      "\n   지식·조회·약속 = 정책확정·오답노트·코드에 먼저 반영하고 그곳을 --ref 로(안 그러면 다음 문의에서 같은 실수). 이번만 봐준 건 '예외'.")
            return 0 if res.get("rc") == 0 else 1
        time.sleep(2)
    print(f"시간초과 {WAIT}초 — 요청 {jid} 은 남아 있음(나중에 처리될 수 있음). 확인: data/staff_q/{jid}.res.json")
    return 1


def run_one(p):
    req = json.load(open(p, encoding="utf-8"))
    work = p.replace(".req.json", ".work.json")
    os.rename(p, work)
    cmd = [PY, os.path.join(HERE, "tg.py"), "act", req["action"], str(req["iid"])]
    if req.get("text"):
        cmd.append(req["text"])
    _log(f"시작 {req['id']} {req.get('who')} {req['brand']} {req['action']} {req['iid']} 글{len(req.get('text') or '')}자")
    try:
        env = dict(_env(req["brand"]), CS_ACT_BY=str(req.get("who") or ""))
        r = subprocess.run(cmd, cwd=HERE, env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT)
        out, rc = (r.stdout + r.stderr)[-4000:], r.returncode
    except subprocess.TimeoutExpired:
        out, rc = f"tg.py act {RUN_TIMEOUT}초 초과", 124
    res = dict(req, rc=rc, out=out, done=time.strftime("%Y-%m-%d %H:%M:%S"))
    tmp = work.replace(".work.json", ".res.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    os.rename(tmp, work.replace(".work.json", ".res.json"))
    os.remove(work)
    _log(f"끝 {req['id']} rc={rc} {out.strip().splitlines()[-1][:200] if out.strip() else ''}")


def cmd_run():
    os.makedirs(Q, exist_ok=True)
    _log("러너 시작")
    while True:
        for n in sorted(os.listdir(Q)):
            if n.endswith(".req.json"):
                try:
                    run_one(os.path.join(Q, n))
                except Exception as e:
                    _log(f"오류 {n} {type(e).__name__}: {e}")

        for n in os.listdir(Q):
            fp = os.path.join(Q, n)
            if n.endswith(".res.json") and time.time() - os.path.getmtime(fp) > 7 * 86400:
                os.remove(fp)
        time.sleep(3)


def main(a):
    brand = _arg(a, "--brand", "brand_a")
    if brand not in PLIST:
        print("brand = brand_a | brand_b | brand_c")
        return 2
    who = _arg(a, "--who", "직원")
    stdin = _flag(a, "--stdin")
    if not a:
        print(__doc__)
        return 2
    if a[0] == "list":
        return cmd_list(brand)
    if a[0] == "show" and len(a) > 1:
        return cmd_show(brand, a[1])
    if a[0] == "act" and len(a) > 2:
        text = sys.stdin.read().strip() if stdin else (" ".join(a[3:]) or None)
        return cmd_act(brand, a[1], a[2], who, text or None)
    if a[0] in ("fixes", "fix"):
        sys.path.insert(0, HERE)
        try:
            import fixlog
        except ImportError:
            print("fix log module not included in this release")
            return 1
        if a[0] == "fixes":
            return fixlog.cmd_list("--all" in a)
        return fixlog.main(["mark"] + a[1:] + (["--who", who] if who != "직원" else []))
    if a[0] == "run":
        cmd_run()
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
