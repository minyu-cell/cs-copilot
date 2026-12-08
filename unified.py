# -*- coding: utf-8 -*-
"""Unified status / scheduler view across brands and pipeline steps."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

import config

BASE = os.path.dirname(os.path.abspath(__file__))
KC_UNI = ("telegram-cs-unified-chat", "cs")
ACCT = {"brand_a": "brand_a", "brand_b": "brand_b_mall"}
DBS = {"brand_a": os.path.join(BASE, "data", "cs.db"), "brand_b_mall": os.path.join(BASE, "data_brand_b", "cs.db")}
NAME = {"brand_a": ("🔵", "브랜드A", "@your_cs_bot", "com.brand_a.cs.tg"),
        "brand_b_mall": ("🟠", "브랜드B", "@your_second_cs_bot", "com.brand_b_mall.cs.tg")}
STEP_KR = {"cafe24": "자사몰 게시판 수집", "naverpay": "네이버페이 수집", "kakao": "카카오톡 수집", "coupang": "쿠팡 수집",
           "esm": "지마켓·옥션 수집", "smartstore": "스마트스토어 수집", "coupang2": "쿠팡(2번 계정) 수집", "draft": "AI 답장 쓰기", "cards": "텔레그램 카드 보내기",
           "np_claims": "네이버페이 취소·반품 처리", "split": "분리배송 처리", "ship_notify": "발송 안내", "pickup_watch": "수거 확인",
           "remind": "대기 카드 알림", "rules_digest": "CS 지침 점검"}
STREAK_ALERT = 12
STALE_MIN = 45


def kc(service, account):
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def kc_set(service, account, value):
    subprocess.run(["security", "add-generic-password", "-U", "-s", service, "-a", account, "-w", str(value)],
                   capture_output=True, timeout=10, check=True)


def api(token, method, **p):
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=json.dumps(p).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read())
    except urllib.error.HTTPError as e:
        j = json.loads(e.read() or b"{}")
    if not j.get("ok"):
        raise RuntimeError(f"telegram {method} 실패: {str(j.get('description'))[:100]}")
    if method.startswith("send"):
        try:
            sys.path.insert(0, os.path.expanduser("~/bin"))
            import tgroom
            tgroom.mirror_tg(token, method, p, j)
        except Exception:
            pass
    return j["result"]


def _me():
    return ACCT["brand_b" if getattr(config, "CS_BRAND", "brand_a") == "brand_b" else "brand_a"]


def _token(acct):
    return kc("telegram-cs-bot", acct)


def _is_member(token, chat):
    try:
        me = api(token, "getMe")
        return api(token, "getChatMember", chat_id=chat, user_id=me["id"]).get("status") in ("member", "administrator", "creator")
    except Exception:
        return False


def _find_group(acct):
    """이 봇이 최근 초대된 그룹(옛 브랜드 방 제외) 번호."""
    token = _token(acct)
    known = {kc("telegram-cs-chat", a) for a in DBS} | {kc("telegram-cs-logchat", a) for a in DBS}
    try:
        con = sqlite3.connect(DBS[acct], timeout=30)
        rows = con.execute("SELECT detail FROM events WHERE kind='tg_ignored_foreign' AND t >= datetime('now','localtime','-3 day') "
                           "ORDER BY seq DESC LIMIT 300").fetchall()
        con.close()
    except Exception:
        return None
    seen = []
    for (d,) in rows:
        try:
            c = str(json.loads(d or "{}").get("chat") or "")
        except Exception:
            continue
        if c.startswith("-") and c not in known and c not in seen:
            seen.append(c)
    for c in seen:
        try:
            if api(token, "getChat", chat_id=c).get("type") in ("group", "supergroup") and _is_member(token, c):
                return c
        except Exception:
            continue
    return None


def uni_chat():
    c = kc(*KC_UNI)
    if c:
        return c
    for a in DBS:
        c = _find_group(a)
        if c:
            kc_set(*KC_UNI, c)
            return c
    return None


def active(acct):
    u = kc(*KC_UNI)
    return bool(u) and kc("telegram-cs-chat", acct) == u


def activate(acct, restart=True):
    """이 브랜드 봇을 통합방으로 전환. 바꿨으면 True."""
    uni = uni_chat()
    token = _token(acct)
    if not uni or not token or active(acct) or not _is_member(token, uni):
        return False
    old = kc("telegram-cs-chat", acct)
    if old and old != uni:
        kc_set("telegram-cs-logchat", acct, old)
    kc_set("telegram-cs-chat", acct, uni)
    con = sqlite3.connect(DBS[acct], timeout=30)
    n = con.execute("UPDATE inquiries SET tg_message_id='dry:uni_resend' WHERE status='carded'").rowcount
    con.execute("INSERT INTO events(t, inquiry_id, kind, detail) VALUES (datetime('now','localtime'), NULL, 'unified_activate', ?)",
                (json.dumps({"uni": uni, "old": old, "resend": n}),))
    con.commit()
    con.close()
    icon, name, bot, job = NAME[acct]
    try:
        if old and old != uni:
            title = api(token, "getChat", chat_id=uni).get("title") or "통합방"
            api(token, "sendMessage", chat_id=old, text=f"📌 이제부터 {name} CS 확인·처리는 「{title}」 방에서 해요.\n"
                f"대기 중이던 카드 {n}장도 그 방에 다시 보냈어요(여기 버튼은 이제 안 눌려요).\n이 방에는 자동으로 보낸 답장 기록만 올라와요.")
        other = [a for a in DBS if a != acct]
        missing = [NAME[a][2] for a in other if not _is_member(_token(a), uni)]
        api(token, "sendMessage", chat_id=uni, text=(
            f"{icon} {name} │ ✅ 이 방에 연결됐어요\n"
            "여기서 확인·처리할 것만 올라와요: 답장 승인 카드(보내기·고치기·보류 버튼), 결제·교환·수거 카드, 오류·로그인 알림.\n"
            "카드에 '답장'으로 지시하면 다시 써서 보여드려요. 자동으로 보낸 답장 기록은 원래 브랜드 방에만 남아요.\n"
            + (f"대기 중이던 카드 {n}장 곧(10분 안) 여기 다시 올라와요.\n" if n else "")
            + (f"⚠️ {'·'.join(missing)} 도 이 방에 초대해 주세요(그 브랜드는 아직 옛 방으로 가요)." if missing else "")))
    except Exception:
        pass
    if restart:
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{job}"], capture_output=True, timeout=20)
    return True


def revert(acct):
    old = kc("telegram-cs-logchat", acct)
    if not old:
        return False
    kc_set("telegram-cs-chat", acct, old)
    subprocess.run(["security", "delete-generic-password", "-s", "telegram-cs-logchat", "-a", acct], capture_output=True, timeout=10)
    subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{NAME[acct][3]}"], capture_output=True, timeout=20)
    return True


def _send(acct, text):
    icon, name, _, _ = NAME[acct]
    try:
        sys.path.insert(0, os.path.expanduser("~/bin"))
        import tgroom
        tgroom.send("system", f"{icon} {name} CS봇 │ {text}")
        return True
    except Exception:
        pass
    token = _token(acct)
    chat = kc("telegram-cs-chat", acct)
    if not token or not chat:
        return False
    icon, name, _, _ = NAME[acct]
    api(token, "sendMessage", chat_id=chat, text=f"{icon} {name} │ {text}"[:4000], disable_web_page_preview=True)
    return True


def _fix(acct, key, text, up=False):
    try:
        import cs_autofix
        return cs_autofix.recover(acct, key, text) if up else cs_autofix.report(acct, key, text, grace=0)
    except Exception:
        return _send(acct, ("✅ 정상 복구\n" if up else "") + text)


def _cut(s, n):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _last_err(step):
    try:
        with open(os.path.join(config.LOG_DIR, "cycle_errors.log"), encoding="utf-8") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 20000))
            blk = f.read().split("\n# ")
        for b in reversed(blk):
            if b.split("\n", 1)[0].rstrip().endswith(" " + step):
                tail = [x for x in b.strip().splitlines() if x.strip() and not x.startswith(" ")]
                return _cut(tail[-1] if tail else "", 160)
    except Exception:
        pass
    return ""


def watch(con, out):
    """cycle.run 끝에 호출: 통합방 자동 전환 + 단계 연속 오류 + 다른 브랜드 봇 멈춤."""
    import store
    if getattr(config, "CS_BRAND_ID", "") == "brand_c":
        return
    me = _me()
    try:
        activate(me)
    except Exception as e:
        store.log(con, "unified_error", None, err=str(e)[:150])
    for step, v in out.items():
        k = f"uni_streak:{step}"
        n = store.kv_get(con, k, 0) or 0
        if isinstance(v, str) and v.startswith("오류"):
            n += 1
            store.kv_set(con, k, n)
            if n == STREAK_ALERT:
                err = _last_err(step)
                _fix(me, k, f"🚨 오류\n{STEP_KR.get(step, step)} — {n}번 연속 실패 ({v.replace('오류: ', '')})\n"
                     + (f"오류 원문: {err}\n" if err else "") + "봇이 2시간 동안 다시 해 봐도 안 풀렸어요.")
        elif n:
            store.kv_set(con, k, 0)
            if n >= STREAK_ALERT:
                _fix(me, k, f"{STEP_KR.get(step, step)} 다시 정상이에요 (연속 실패 {n}번 뒤)", up=True)
    other = "brand_b_mall" if me == "brand_a" else "brand_a"
    try:
        c2 = sqlite3.connect(DBS[other], timeout=30)
        last = c2.execute("SELECT t FROM events WHERE kind='cycle_end' ORDER BY seq DESC LIMIT 1").fetchone()
        c2.close()
        age = (time.time() - time.mktime(time.strptime(last[0][:19], "%Y-%m-%d %H:%M:%S"))) / 60 if last else None
    except Exception:
        age = None
    k = f"uni_stale:{other}"
    if age is not None and age > STALE_MIN:
        if time.time() - (store.kv_get(con, k, 0) or 0) > 3 * 3600:
            store.kv_set(con, k, time.time())
            _fix(other, "cycle_stale", f"🚨 {NAME[other][1]} CS봇 멈춤\n{NAME[other][1]} 봇이 {int(age)}분째 한 바퀴도 못 돌았어요(평소 10분마다). "
                      f"그동안 {NAME[other][1]} 문의를 못 읽고 있어요.")
    elif age is not None and store.kv_get(con, k, 0):
        store.kv_set(con, k, 0)
        _fix(other, "cycle_stale", f"{NAME[other][1]} CS봇 다시 돌고 있어요", up=True)


if __name__ == "__main__":
    a = sys.argv[1:] or ["status"]
    if a[0] == "activate":
        for x in DBS:
            print(x, "전환함" if activate(x) else ("이미 통합방" if active(x) else "아직(통합방 없음 또는 봇 미초대)"))
    elif a[0] == "revert":
        print("되돌림" if revert(a[1]) else "옛 방 기록 없음")
    elif a[0] == "test":
        print("보냄" if _send(_me(), "🧪 연결 시험 메시지예요") else "실패")
    else:
        u = kc(*KC_UNI) or uni_chat()
        print("통합방:", u[:5] + "…" if u else "없음 (그룹에 봇 초대 전)")
        for x in DBS:
            print(f"  {NAME[x][1]} 봇 {NAME[x][2]}:", "통합방 사용 중" if active(x) else ("초대됨·다음 회차 전환" if u and _is_member(_token(x), u) else "미초대"))
