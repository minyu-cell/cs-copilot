# -*- coding: utf-8 -*-
"""한 회차: 수집(카페24 → 네이버페이 → 카카오, 순차) → 신규만 초안 → 카드."""
import json
import os
import sys
import time
import traceback
import types


class _Missing(Exception):
    """Placeholder exception for channels not included in the public release."""


def _missing(name):
    """Stand-in for a module that is not included: no collector, exceptions never raised."""
    exc = {k: _Missing for k in ("LoginRequired", "OwnerActive", "WindowVisible", "NoTab", "SiteDown",
                                 "MerchantMismatch", "TabUnresponsive", "NaverMainAccountBlocked")}
    return types.SimpleNamespace(__name__=name, collect=None, CH=(), reason_kr=str, cleanup_photos=lambda: 0,
                                 _state=lambda con, ch: {}, relogin=lambda con, ch: {"ok": False}, **exc)


try:
    import rbrowser
except ImportError:  # channel/module not included in the public skeleton
    rbrowser = _missing("rbrowser")
import collect_cafe24
try:
    import collect_coupang
except ImportError:  # channel/module not included in the public skeleton
    collect_coupang = _missing("collect_coupang")
try:
    import collect_esm
except ImportError:  # channel/module not included in the public skeleton
    collect_esm = _missing("collect_esm")
try:
    import collect_kakao
except ImportError:  # channel/module not included in the public skeleton
    collect_kakao = _missing("collect_kakao")
try:
    import collect_naverpay
except ImportError:  # channel/module not included in the public skeleton
    collect_naverpay = _missing("collect_naverpay")
import collect_smartstore
import collect_coupang2
import config
import draft
try:
    import relogin
except ImportError:  # channel/module not included in the public skeleton
    relogin = _missing("relogin")
import store
import tg

KEEP = ("fetched", "roots", "rows", "rooms", "unanswered", "unanswered_stat", "unanswered_found", "targets", "unread_total",
        "new", "closed", "order_matched", "errors", "calls", "warn",
        "unread_before", "unread_after", "body_chars", "photos", "requeued", "superseded", "read_changed", "not_inquiry",
        "total", "cs_center_unanswered", "relogin", "cust_replies", "followup", "followup_ack")


def _err_log(ch, e):
    with open(f"{config.LOG_DIR}/cycle_errors.log", "a", encoding="utf-8") as f:
        f.write(f"\n# {time.strftime('%Y-%m-%d %H:%M:%S')} {ch}\n{traceback.format_exc()}")


LABEL = {"cafe24": "자사몰", "naverpay": "네이버페이", "kakao": "카카오톡", "coupang": "쿠팡", "esm": "지마켓·옥션(ESM)", "smartstore": "스마트스토어", "coupang2": "쿠팡(2번 계정)"}
TAB_URL = {}
RBROWSER_CH = ()
BACKOFF_SEC = getattr(config, "TAB_BACKOFF_SEC", 3600)


def _collect(con, ch, fn):
    """v3: 수집 중 로그인 화면(LoginRequired) → 자동 재로그인 1번 → 되면 이번 회차에 다시 수집."""
    try:
        return fn(con, verbose=False)
    except rbrowser.LoginRequired as e:
        if ch not in relogin.CH or getattr(e, "no_relogin", False):
            raise
        try:
            rl = relogin.relogin(con, ch)
        except relogin.NaverMainAccountBlocked:
            rl = {"ok": False, "reason": "blocked_main_account"}
        store.log(con, "relogin_try", None, channel=ch, ok=rl.get("ok"), reason=rl.get("reason"))
        if not rl.get("ok"):
            err = rbrowser.LoginRequired(str(e))
            err.relogin_reason = rl.get("reason")
            raise err from None
        st = fn(con, verbose=False)
        st["relogin"] = rl.get("reason")
        return st


def _frozen(e):
    return isinstance(e, collect_esm.TabUnresponsive) or "CDP command timeout" in str(e)


DOWN_KEYS = {"cafe24_token": "cafe24", "np_merchant": "naverpay"}


def _down_ch(key):
    pre, _, ch = key.partition(":")
    return ch if pre in ("login", "notab", "frozen") and ch in LABEL else DOWN_KEYS.get(key)


def _brand_c_token_fresh():
    fp = config.CAFE24_TOKEN_FILE
    if not os.path.exists(fp):
        return "missing"
    try:
        sys.path.insert(0, os.environ.get("DASHBOARD_DIR", os.path.expanduser("~/dashboard")))
        import cafe24_token
        cafe24_token.ensure_fresh(fp)
        return "ok"
    except Exception as e:
        return "error:" + str(e)[:80]


def _daily_alert_summary(con):
    import datetime as _dt
    today = time.strftime("%Y-%m-%d")
    if store.kv_get(con, "alert_daily_summary", "") == today or time.localtime().tm_hour < 9:
        return
    y = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
    rows = [tuple(r) for r in con.execute(
        "SELECT kind, COALESCE(json_extract(detail,'$.key'), json_extract(detail,'$.channel'), '') AS k, "
        "COALESCE(json_extract(detail,'$.room'), CASE WHEN kind='alert' THEN 'cs방' ELSE '기록만' END) AS room, COUNT(*) AS n FROM events "
        "WHERE kind IN ('alert','channel_stop','channel_error') AND t >= ? AND t < ? GROUP BY 1,2,3 ORDER BY n DESC",
        (y + " 00:00:00", today + " 00:00:00")).fetchall()]
    store.kv_set(con, "alert_daily_summary", today)
    if not rows:
        return
    autofix = sum(n for k_, _, room, n in rows if room == "autofix")
    owner = sum(n for k_, _, room, n in rows if k_ == "alert" and room != "autofix")
    stops = sum(n for k_, _, _, n in rows if k_ in ("channel_stop", "channel_error"))
    lines = [f"📊 어제({y}) 운영 알림 요약 — 자동 수리 {autofix}건 · 운영자 방 {owner}건 · 채널 중단/오류 기록 {stops}건"]
    lines += [f"• {k_} {str(k)[:28]} ({room}) ×{n}" for k_, k, room, n in rows[:12]]
    tg.make_tg().send("\n".join(lines), log=True)


def _alert(con, key, text, min_gap=None):
    try:
        sent = tg.notify(con, key, text, min_gap=min_gap)
        ch = _down_ch(key)
        if sent and ch:
            store.kv_set(con, f"down:{ch}", key)
        return sent
    except Exception as e:
        store.log(con, "alert_error", None, key=key, etype=type(e).__name__)


LOGIN_SELFHEAL_SEC = 3 * 3600


def _recovered(con, ch):
    """멈춤 알림을 보냈던 채널이 이번 회차에 정상으로 읽히면 '다시 정상' 알림 1번."""
    if store.kv_get(con, f"login_down_since:{ch}", 0):
        store.kv_set(con, f"login_down_since:{ch}", 0)
    if not store.kv_get(con, f"down:{ch}"):
        return
    store.kv_set(con, f"down:{ch}", "")
    for k in (f"login:{ch}", f"notab:{ch}", f"frozen:{ch}", *[k for k, c in DOWN_KEYS.items() if c == ch]):
        store.kv_set(con, f"alert:{k}", 0)
    try:
        tg.notify(con, f"up:{ch}", f"✅ {LABEL[ch]} 다시 정상으로 돌아가요 — 문의 읽는 중\n👉 운영자 할 일: 없음", min_gap=0)
    except Exception as e:
        store.log(con, "alert_error", None, key=f"up:{ch}", etype=type(e).__name__)


def run(no_draft=False, only=None, card_limit=None):
    con = store.connect()
    store.log(con, "cycle_start", None)
    out, window_stop, owner_skip, rc = {}, False, False, 0
    try:
        n_del = collect_kakao.cleanup_photos()
        if n_del:
            out["photos_deleted"] = n_del
            store.log(con, "photos_cleanup", None, deleted=n_del)
    except Exception as e:
        _err_log("photos_cleanup", e)
    steps = tuple((ch, fn) for ch, fn in (
        ("cafe24", collect_cafe24.collect), ("naverpay", collect_naverpay.collect), ("kakao", collect_kakao.collect),
        ("coupang", collect_coupang.collect), ("esm", collect_esm.collect),
        ("smartstore", collect_smartstore.collect), ("coupang2", collect_coupang2.collect)) if fn is not None)
    for ch, fn in steps:
        if not config.CHANNELS.get(ch) or (only and ch not in only):
            out[ch] = "off"
            continue
        if store.kv_get(con, f"backoff:{ch}", 0) > time.time():
            out[ch] = "건너뜀: 페이지가 멈춰 있어 잠깐 쉬는 중"
            continue
        c24_slot = None
        if ch == "cafe24" and getattr(config, "CAFE24_COLLECT_SLOT_SEC", 0):
            c24_slot = int(time.time() // config.CAFE24_COLLECT_SLOT_SEC)
            if store.kv_get(con, "c24_collect_slot", -1) == c24_slot:
                out[ch] = f"건너뜀: 카페24는 {config.CAFE24_COLLECT_SLOT_SEC // 60}분에 1번(이번 칸 이미 읽음)"
                continue
        if ch == "cafe24" and getattr(config, "CAFE24_TOKEN_AUTO_REFRESH", False):
            if getattr(config, "CS_BRAND_ID", "") == "brand_c":
                tk = _brand_c_token_fresh()
            else:
                import cafe24_auth_b
                tk = cafe24_auth_b.ensure_fresh()
            store.log(con, "cafe24_token_check", None, result=tk)
            if tk == "missing":
                out[ch] = "건너뜀: 카페24 토큰 없음(python3 cafe24_auth_b.py url 로 인증 필요)"
                _alert(con, "cafe24_token_missing", "🔑 브랜드B몰 자사몰 연결(카페24 인증)이 아직 안 돼 있어서 문의를 못 읽어요\n"
                                                    "👉 운영자 할 일: 카페24 인증 1번 (cafe24_auth_b.py url)", min_gap=24 * 3600)
                continue
        if ch in RBROWSER_CH and (window_stop or owner_skip):
            out[ch] = "건너뜀(창 감지)" if window_stop else "건너뜀: 운영자 원격 브라우저 사용 중"
            continue
        if c24_slot is not None:
            store.kv_set(con, "c24_collect_slot", c24_slot)
        try:
            st = _collect(con, ch, fn)
            out[ch] = {k: st[k] for k in KEEP if k in st}
            _recovered(con, ch)
            if ch == "coupang" and st.get("cs_center_unanswered") and "API" not in " ".join(st.get("calls") or []):
                _alert(con, "coupang_cs_center", f"📮 쿠팡 고객센터를 거쳐 온 문의가 {st['cs_center_unanswered']}건 있어요\n쿠팡 API가 안 돼서 봇이 본문을 못 읽었어요(Wing 방식은 건수만 보임). 다음 회차에 API로 다시 읽어요.", min_gap=6 * 3600)
            if ch == "kakao" and st.get("read_changed"):
                _alert(con, "kakao_read", "💬 카카오 문의 중 봇이 보기 전에 '읽음'으로 바뀐 게 있을 수 있어요\n👉 운영자 할 일: 카카오 채널 채팅 목록에서 답 안 한 대화가 있는지만 한 번 봐 주세요",
                       min_gap=3600)
        except collect_cafe24.TokenExpired:
            out[ch] = "건너뜀: 카페24 토큰 만료/임박(refresh 안 함)"
            store.log(con, "skip_token_expired", None, channel=ch)
            _alert(con, "cafe24_token", "⏳ 자사몰 문의를 이번에 못 읽었어요 (연결이 잠깐 끊김)\n10분 뒤 봇이 알아서 다시 읽어요.\n👉 운영자 할 일: 없음 (1시간 넘게 계속 오면 알려 주세요)",
                   min_gap=6 * 3600)
        except rbrowser.OwnerActive:
            owner_skip = True
            out[ch] = "건너뜀: 운영자 원격 브라우저 사용 중(창 열림) — 로그만"
            store.log(con, "skip_owner_active", None, channel=ch)
        except rbrowser.WindowVisible as e:
            window_stop, rc = True, 2
            out[ch] = "창 감지 → 다시 최소화, 원격 브라우저 작업 중단"
            store.log(con, "WINDOW_STOP", None, channel=ch, msg=str(e)[:200])
            _alert(con, "window", f"⏸ 원격 브라우저 창이 열려 있어서 문의 확인을 잠깐 쉬었어요\n(운영자가 쓰시는 중에 봇이 끼어들지 않으려고요)\n👉 운영자 할 일: 다 쓰시면 원격 브라우저 창을 내려(최소화) 주세요. 10분 안에 다시 확인해요", min_gap=600)
        except rbrowser.LoginRequired as e:
            why = getattr(e, "relogin_reason", None)
            out[ch] = "중단: 로그인 필요" + (f" (자동 재로그인: {why})" if why else "")
            store.log(con, "channel_stop", None, channel=ch, etype="LoginRequired", msg=str(e)[:200], relogin=why)
            why_kr = "네이버 주 계정은 자동 로그인하지 않아요" if why == "blocked_main_account" else relogin.reason_kr(why)
            if getattr(e, "alert_text", None):
                _alert(con, f"login:{ch}", e.alert_text)
                continue


            since = store.kv_get(con, f"login_down_since:{ch}", 0) or 0
            if not since:
                since = time.time()
                store.kv_set(con, f"login_down_since:{ch}", since)
            need_owner = str(why or "").startswith(("challenge", "disabled", "no_credential", "blocked_main_account", "off"))
            if not need_owner and time.time() - since < LOGIN_SELFHEAL_SEC:
                continue
            rst = relogin._state(con, ch) if ch in relogin.CH else {}
            tried = (f"\n봇이 해 본 것: {int((time.time() - since) // 60)}분 동안 자동 로그인 {rst.get('page_fails', 0) + rst.get('fails', 0)}번"
                     f" — 마지막 결과: {relogin.reason_kr(rst.get('last_result') or why)}"
                     + (f" (멈춘 화면: {rst.get('last_at')})" if rst.get("last_at") else ""))
            _alert(con, f"login:{ch}", f"🔐 {LABEL[ch]} 로그인이 풀려서 {LABEL[ch]} 문의를 못 읽고 있어요" + (f"\n지금 상태: {why_kr}" if why else "") + tried
                   + (f"\n👉 운영자 할 일: 원격 브라우저에서 {LABEL[ch]}에 로그인한 뒤 창을 내려 주세요" if need_owner
                      else f"\n봇은 계속(최대 2시간 간격) 다시 해 봐요. 👉 운영자 할 일: 급하면 원격 브라우저 {LABEL[ch]} 화면이 어떤지만 봐 주세요"))
        except rbrowser.NoTab as e:
            out[ch] = "중단: 탭 없음"
            store.log(con, "channel_stop", None, channel=ch, etype="NoTab", msg=str(e)[:200])
            _alert(con, f"notab:{ch}", f"📄 원격 브라우저에 {LABEL[ch]} 화면이 없어서 봇이 새로 열어 봤는데도 {LABEL[ch]} 문의를 못 읽었어요\n봇이 30분 뒤 다시 열어 볼게요.\n👉 운영자 할 일: 없음 (2시간 넘게 계속 오면 알려 주세요)\n{TAB_URL.get(ch, '')}", min_gap=2 * 3600)
        except collect_esm.SiteDown as e:
            out[ch] = f"건너뜀: {e}"
        except collect_naverpay.MerchantMismatch as e:
            out[ch] = "중단: 가맹점 불일치"
            store.log(con, "channel_stop", None, channel=ch, etype="MerchantMismatch")
            _hint = getattr(config, "NAVERPAY_MERCHANT_HINT", "")
            _alert(con, "np_merchant", f"🔄 네이버페이센터가 '{_hint}' 가게 화면이 아니라서 네이버페이 문의를 못 읽고 있어요\n(다른 가게 화면이거나, 인증을 요구하는 화면일 수 있어요)\n👉 운영자 할 일: 원격 브라우저의 네이버페이센터를 보고, 인증을 요구하면 해 주시고 가게는 '{config.NAVERPAY_MERCHANT_HINT} 주문형'으로 골라 주세요" + (f"\n[실패 화면: {e.snap}]" if getattr(e, "snap", None) else ""))
        except Exception as e:
            if _frozen(e):
                out[ch] = "중단: 페이지 멈춤"
                store.kv_set(con, f"backoff:{ch}", time.time() + BACKOFF_SEC)
                store.log(con, "channel_stop", None, channel=ch, etype="TabUnresponsive")
                _alert(con, f"frozen:{ch}", f"🧊 원격 브라우저의 {LABEL[ch]} 화면이 멈춰서 봇이 새 화면을 열어 다시 해 봤는데도 {LABEL[ch]} 문의를 못 읽었어요\n1시간 뒤 봇이 다시 해 볼게요.\n"
                                            f"👉 운영자 할 일: 없음 (계속 오면 알려 주세요)", min_gap=6 * 3600)
                continue
            out[ch] = f"오류: {type(e).__name__}"
            store.log(con, "channel_error", None, channel=ch, etype=type(e).__name__)
            _err_log(ch, e)
    if getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "NP_CLAIMS_ENABLED", False) and isinstance(out.get("naverpay"), dict) and not window_stop and not owner_skip:
        try:
            import np_claims
            out["np_claims"] = np_claims.run(con)
        except rbrowser.OwnerActive:
            out["np_claims"] = "건너뜀: 운영자 원격 브라우저 사용 중"
        except Exception as e:
            out["np_claims"] = f"오류: {type(e).__name__}"
            _err_log("np_claims", e)
            _alert(con, "np_claims_crash", "⚠️ 네이버페이 취소·반품 확인 중에 오류가 났어요\n문의 수집·답장 등 다른 기능은 그대로 돌아가요. 봇이 10분 뒤 다시 해 봐요.\n"
                                          "👉 운영자 할 일: 없음 (계속 오면 알려 주세요)", min_gap=6 * 3600)
    if getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "KP_CLAIMS_ENABLED", False) and not window_stop and not owner_skip:
        try:
            import kp_claims
            out["kp_claims"] = kp_claims.run(con)
        except rbrowser.OwnerActive:
            out["kp_claims"] = "건너뜀: 운영자 원격 브라우저 사용 중"
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["kp_claims"] = f"오류: {type(e).__name__}"
            _err_log("kp_claims", e)
            _alert(con, "kp_claims_crash", "⚠️ 카카오페이 반품 확인 중에 오류가 났어요\n문의 수집·답장 등 다른 기능은 그대로 돌아가요. 봇이 10분 뒤 다시 해 봐요.\n"
                                          "👉 운영자 할 일: 없음 (계속 오면 알려 주세요)", min_gap=6 * 3600)
    try:
        import care_form
        npf = care_form.run(con)
        if npf:
            out["care_form"] = npf
    except ModuleNotFoundError:  # optional module not included in the public release
        pass
    except Exception as e:
        out["care_form"] = f"오류: {type(e).__name__}"
        _err_log("care_form", e)
    if not no_draft and not window_stop:
        try:
            ds = draft.run(con, verbose=False)
            out["draft"] = {k: ds[k] for k in ("target", "calls", "ok", "lint_warn", "photo_calls", "rules_from_cache") if k in ds} | {"missing": len(ds.get("missing", []))}

        except Exception as e:
            out["draft"] = f"오류: {type(e).__name__}"
            _err_log("draft", e)
    if getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "SPLIT_AUTO_ENABLED", None) is not None and not window_stop:
        try:
            import split_ship
            out["split"] = split_ship.run(con)
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["split"] = f"오류: {type(e).__name__}"
            _err_log("split", e)
    if (getattr(config, "BRAND_A_OPS_ENABLED", True) or getattr(config, "SHIP_NOTIFY_STANDALONE", False)) and getattr(config, "SHIP_NOTIFY_ENABLED", False) and not window_stop:
        try:
            import ship_notify
            out["ship_notify"] = ship_notify.run(con, rbrowser_ok=not owner_skip)
        except rbrowser.OwnerActive:
            out["ship_notify"] = "건너뜀: 운영자 원격 브라우저 사용 중"
        except rbrowser.WindowVisible as e:
            out["ship_notify"] = "창 감지 → 중단"
            store.log(con, "WINDOW_STOP", None, channel="ship_notify", msg=str(e)[:200])
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["ship_notify"] = f"오류: {type(e).__name__}"
            _err_log("ship_notify", e)
    if getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "PICKUP_WATCH_ENABLED", True):
        try:
            import pickup_watch
            out["pickup_watch"] = pickup_watch.run(con)
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["pickup_watch"] = f"오류: {type(e).__name__}"
            _err_log("pickup_watch", e)
    if True:
        try:
            import promise_watch
            out["promise_watch"] = promise_watch.run(con)
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["promise_watch"] = f"오류: {type(e).__name__}"
            _err_log("promise_watch", e)
    if getattr(config, "BRAND_A_OPS_ENABLED", True):
        try:
            import esm_exchange_watch
            out["esm_exch_watch"] = esm_exchange_watch.run(con)
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["esm_exch_watch"] = f"오류: {type(e).__name__}"
            _err_log("esm_exch_watch", e)
    if getattr(config, "DEPOSIT_MATCH_SWEEP_ENABLED", False) and getattr(config, "DEPOSIT_MATCH_RESCUE_MODE", "dry") == "live":
        try:
            import deposit_match
            res = deposit_match.sweep()
            out["deposit_match_sweep"] = {"stuck": len(res), "confirmed": sum(r["confirmed"] for r in res)}
            for r in res:
                store.log(con, "deposit_match_sweep_match" if r["confirmed"] else "deposit_match_sweep_check", None, **r)
                won = f"{r['amount']:,}원"
                if r["confirmed"]:
                    tg.notify(con, f"deposit_match_done:{r['deposit_id']}", f"✅ 입금확인 서비스 자동 입금확인\n{r['name']} {won} ({r['t']}) → 주문 {r['order_no']} 결제완료", min_gap=10**9)
                elif r["alert"]:
                    why = {"no_order": "이름·금액 맞는 입금 전 주문 없음", "ambiguous": "후보가 여러 개라 자동 처리 안 함"}.get(r["result"], r["result"])
                    tg.notify(con, f"deposit_match_stuck:{r['deposit_id']}", f"⚠️ 입금확인 서비스 매치 안 된 입금\n{r['name']} {won} ({r['t']})\n{why} {r.get('why') or ''} {' '.join(r.get('order_nos') or [])}".rstrip(), min_gap=10**9)
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["deposit_match_sweep"] = f"오류: {type(e).__name__}"
            _err_log("deposit_match_sweep", e)
    if getattr(config, "BB_CANCEL_ENABLED", False):
        try:
            import bb_cancel
            out["bb_cancel"] = bb_cancel.run(con)
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["bb_cancel"] = f"오류: {type(e).__name__}"
            _err_log("bb_cancel", e)
    if getattr(config, "KAKAO_BUY_ENABLED", False) and not window_stop and not owner_skip:
        try:
            import kakao_buy
            sent = kakao_buy.notify_invoices(con)
            out["kakao_invoice"] = len(sent)
            for x in sent:
                if x.get("ok"):
                    tg.notify(con, f"kb_inv:{x['no']}", f"📦 카톡 주문 {x['no']} 송장(…{x['inv4']}) 고객 카톡 자동 안내 완료", min_gap=10**9)
                else:
                    tg.notify(con, f"kb_inv_fail:{x['no']}", f"⚠️ 카톡 주문 {x['no']} 송장(…{x['inv4']}) 고객 안내 실패 — 직접 보내 주세요\n{x.get('err') or ''}", min_gap=10**9)
        except rbrowser.OwnerActive:
            out["kakao_invoice"] = "건너뜀: 운영자 원격 브라우저 사용 중"
        except rbrowser.WindowVisible as e:
            out["kakao_invoice"] = "창 감지 → 중단"
            store.log(con, "WINDOW_STOP", None, channel="kakao_invoice", msg=str(e)[:200])
        except ModuleNotFoundError:  # optional module not included in the public release
            pass
        except Exception as e:
            out["kakao_invoice"] = f"오류: {type(e).__name__}"
            _err_log("kakao_invoice", e)
    try:
        out["cards"] = tg.send_cards(con, verbose=False, limit=card_limit)
    except Exception as e:
        out["cards"] = f"오류: {type(e).__name__}"
        _err_log("cards", e)
    try:
        import remind
        out["remind"] = remind.run(con)
    except ModuleNotFoundError:  # optional module not included in the public release
        pass
    except Exception as e:
        out["remind"] = f"오류: {type(e).__name__}"
        _err_log("remind", e)
    try:
        import rules_digest
        out["rules_digest"] = rules_digest.maybe_run(con)
    except Exception as e:
        out["rules_digest"] = f"오류: {type(e).__name__}"
        _err_log("rules_digest", e)
    try:
        import unified
        unified.watch(con, out)
    except Exception as e:
        _err_log("unified", e)
    out["status"] = store.counts(con)
    try:
        _daily_alert_summary(con)
    except Exception as e:
        _err_log("daily_alert_summary", e)
    store.log(con, "cycle_end", None, summary=out)
    for k, v in out.items():
        print(f"[{k}] {json.dumps(v, ensure_ascii=False)}")
    return rc


if __name__ == "__main__":
    a = sys.argv[1:]
    only = set(a[a.index("--only") + 1].split(",")) if "--only" in a else None
    lim = int(a[a.index("--card-limit") + 1]) if "--card-limit" in a else None
    sys.exit(run(no_draft="--no-draft" in a, only=only, card_limit=lim))
