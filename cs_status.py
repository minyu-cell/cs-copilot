# -*- coding: utf-8 -*-
"""Status report: per-brand bot health, queue sizes and recent errors."""
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
BRANDS = [("브랜드A", "data", ["com.brand_a.cs.cycle", "com.brand_a.cs.tg", "com.brand_a.cs.chief"], 15),
          ("브랜드B", "data_brand_b", ["com.brand_b_mall.cs.cycle", "com.brand_b_mall.cs.tg", "com.brand_b_mall.cs.chrome"], 15),
          ("브랜드C", "data_brand_c", ["com.brand_c.cs.cycle", "com.brand_c.cs.tg", "com.brand_c.cs.chrome"], 15)]
OK, BAD = "✅", "❌"


def _q(con, sql, *args):
    try:
        return con.execute(sql, args).fetchall()
    except Exception as e:
        return [(f"(조회 실패 {str(e)[:60]})",)]


def _launchd():
    out = {}
    try:
        for ln in subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout.splitlines()[1:]:
            parts = ln.split("\t")
            if len(parts) >= 3:
                out[parts[2]] = (parts[0], parts[1])
    except Exception:
        pass
    return out


def main(hours=24):
    now = dt.datetime.now()
    ld = _launchd()
    lines = [f"CS봇 상태 {now:%m/%d %H:%M} (최근 {hours}시간)"]
    for name, d, labels, limit in BRANDS:
        p = os.path.join(BASE, d, "cs.db")
        if not os.path.exists(p):
            lines.append(f"\n[{name}] {BAD} DB 없음 {p}")
            continue
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        r = _q(con, "SELECT max(t) FROM events WHERE kind='cycle_end'")
        last = r[0][0] if r and r[0] else None
        age = int((now - dt.datetime.strptime(last, "%Y-%m-%d %H:%M:%S")).total_seconds() // 60) if last and len(str(last)) >= 19 else None
        cyc = f"{OK if age is not None and age <= limit else BAD} 마지막 회차 {last or '없음'}({age}분 전)"
        svc = " ".join(f"{'●' if (ld.get(l, ('-', ''))[0] not in ('-', '')) else ('○' if l in ld else '✗')}{l.split('.')[-1]}" for l in labels)
        st = ", ".join(f"{a}:{b}" for a, b in _q(con, "SELECT status, count(*) FROM inquiries WHERE status NOT IN ('closed','sent','done','skipped','answered') GROUP BY status"))
        errs = _q(con, "SELECT kind, count(*), max(t), max(substr(detail,1,110)) FROM events WHERE kind LIKE '%error%' AND t > datetime('now','localtime',?) GROUP BY kind ORDER BY 2 DESC LIMIT 6", f"-{hours} hours")
        lines.append(f"\n[{name}] {cyc} · launchd {svc}\n  대기 문의: {st or '없음'}")
        eids = _q(con, "SELECT id, substr(updated_at,6,11) FROM inquiries WHERE status='error' ORDER BY updated_at DESC LIMIT 5")
        if eids:
            lines.append("  error 문의: " + ", ".join(f"{i}({t})" for i, t in eids))
        if errs:
            lines.append("  오류(종류·건수·마지막): " + " / ".join(f"{k} {n}건 {t[5:16]} {str(dd)[:70]}" for k, n, t, dd in errs))
        else:
            lines.append("  오류: 없음")
        con.close()
    try:
        af = subprocess.run([sys.executable, os.path.join(BASE, "cs_autofix.py"), "status"], capture_output=True, text=True, timeout=30, cwd=BASE).stdout.strip().splitlines()
        lines.append("\n[autofix] " + (" | ".join(x.strip() for x in af[-5:]) if af else "출력 없음"))
    except Exception as e:
        lines.append(f"\n[autofix] 조회 실패 {str(e)[:60]}")
    sa = os.path.join(BASE, "logs", "staff_act.log")
    if os.path.exists(sa):
        with open(sa, encoding="utf-8", errors="ignore") as f:
            tail = f.read().strip().splitlines()[-2:]
        lines.append("[직원 창구 staffq] " + " | ".join(tail))
    try:
        import cs_chief
        import store
        con = sqlite3.connect(os.path.join(BASE, "data", "cs.db"))
        con.row_factory = sqlite3.Row
        s = cs_chief.status(con)
        lines.append(f"[총괄 봇] 에이전트 {str(s.get('agent'))[:8]} {'살아있음' if s.get('alive') else '없음'} {s.get('status')} 턴 {s.get('turns')} 모델 {s.get('model')}")
        try:
            import cs_chief_tg
            ct = cs_chief_tg.status(con)
            me = ct.get("me") or {}
            last = (ct.get("recent") or [{}])[0]
            lines.append(f"  총괄 텔레그램 봇 @{me.get('username')} 그룹글수신 {me.get('can_read')} · 브랜드A봇 대화 {'켜짐' if ct.get('via_brand_a') else '꺼짐'} · 마지막 {last.get('t')} {last.get('kind')}")
        except Exception as e:
            lines.append(f"  총괄 텔레그램 봇 상태 조회 실패 {str(e)[:60]}")
        ce = _q(con, "SELECT t, substr(detail,1,120) FROM events WHERE kind IN ('chat_error','chat_chief_fallback') ORDER BY seq DESC LIMIT 1")
        if ce:
            lines.append(f"  마지막 대화 오류: {ce[0][0]} {ce[0][1]}")
    except Exception as e:
        lines.append(f"[총괄 봇] 상태 조회 실패 {str(e)[:60]}")
    print("\n".join(lines))


if __name__ == "__main__":
    h = int(sys.argv[sys.argv.index("--hours") + 1]) if "--hours" in sys.argv else 24
    main(h)
