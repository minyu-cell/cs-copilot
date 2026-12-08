# -*- coding: utf-8 -*-
"""텔레그램 승인 봇 (long polling, 표준 라이브러리만)."""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import brand
import config
import store

CH_LABEL = {"cafe24": "자사몰 게시판", "naverpay": "네이버페이", "kakao": "카카오톡", "coupang": "쿠팡", "esm": "ESM(지마켓·옥션)", "smartstore": "스마트스토어", "coupang2": "쿠팡(2번 계정)"}
CH_ICON = {"cafe24": "🏠", "naverpay": "🟢", "kakao": "💬", "coupang": "🛒", "esm": "🛍", "smartstore": "🟩", "coupang2": "🛒"}
RISK_LABEL = {"money": "💰 돈 관련", "exchange_order": "📦 교환·재발송 필요", "complaint": "😠 화난 고객",
              "b2b": "🏢 대량 구매", "unknown_fact": "🤔 AI 판단 포함", "ask_owner": "❓ 운영자께 질문"}

PROMISE_RX = re.compile(r"확인(해서|한\s*뒤|한\s*후|\s*후)[^.\n]{0,15}(다시\s*)?안내|다시\s*안내(드리|해\s*드리)")
EDIT_PROMPT = ("✏️ 어떻게 고칠지 이 메시지에 '답장'으로 말해 주세요.\n"
               "예) 반품비 얘기는 빼고 더 짧게 / 내일 출고된다고 넣어줘\n"
               "→ 제가 다시 써서 보내기 전에 한 번 더 보여드릴게요.\n"
               "직접 쓴 답장을 그대로 보내려면 맨 앞에 '그대로:'를 붙여 주세요.")
DIRECT_RX = re.compile(r"^\s*그대로\s*[:：]\s*")


def keychain(service, account):
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                           capture_output=True, text=True, timeout=10)
        v = r.stdout.strip()
        return v if r.returncode == 0 and v else None
    except Exception:
        return None


def _flat(buttons):
    """v3: 버튼은 평평한 목록 [(글, 데이터)] 또는 묶음 목록 [[…], […]] — 묶음은 새 줄에서 시작."""
    return [b for g in buttons for b in g] if buttons and isinstance(buttons[0], list) else (buttons or [])


def keyboard(buttons):
    """한 줄에 2개(휴대폰에서 글자 안 잘리게). 묶음 목록이면 묶음마다 새 줄."""
    groups = buttons if buttons and isinstance(buttons[0], list) else [buttons or []]
    rows = []
    for g in groups:
        rows += [[{"text": t, "callback_data": d} for t, d in g[i:i + 2]] for i in range(0, len(g), 2)]
    return rows


OWNER_RX = re.compile(r"운영자\s*(이\s*)?할\s*일(?![:\s]*(없음|없어요))|❌|🚨|⚠|🔐|✋|오류|못 했어요|못 읽|확인해 주세요|봐 주세요|해 주세요|^⏰ (답장이|결제가)")

OWNER_TODO_RX = re.compile(r"운영자\s*(이\s*)?할\s*일(?![:\s]*(없음|없어요))|직접 (보내|확인|처리)|매치 안 된 입금")


def _needs_owner(text, buttons=None, force_reply=False):
    if buttons or force_reply:
        return True
    if re.search(r"운영자\s*(이\s*)?할\s*일[:\s]*없", text or ""):
        return False
    return bool(OWNER_RX.search(text or ""))


class LiveTG:
    dry = False
    supports_groups = True

    def __init__(self, token, chat_id, log_chat=None, tag=None):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat_id = str(chat_id)
        self.log_chat = str(log_chat) if log_chat and str(log_chat) != str(chat_id) else None
        self.tag = tag

    def api(self, method, **params):
        if method == "answerCallbackQuery" and str(params.get("callback_query_id", "")).startswith("slack:"):
            return True
        if self.tag and method in ("sendMessage", "editMessageText") and str(params.get("chat_id")) == self.chat_id and params.get("text"):
            params = dict(params, text=(self.tag + params["text"])[:4096])
        j = self._api(method, **params)
        if method not in ("getUpdates", "getMe", "answerCallbackQuery", "getFile"):
            try:
                import sys as _s
                _s.path.insert(0, os.path.expanduser("~/bin"))
                import tgroom
                c = str(params.get("chat_id"))
                room = "cs_check" if c == self.chat_id else "cs_log" if c == self.log_chat else None
                tgroom.mirror_tg(self.base.rsplit("/bot", 1)[-1].split(":")[0], method, params, j, room=room)
            except Exception:
                pass
        return j

    def _api(self, method, **params):
        data = json.dumps(params).encode("utf-8")
        for attempt in range(3):
            req = urllib.request.Request(self.base + method, data=data, headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=params.get("timeout", 10) + 15) as r:
                    j = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                j = json.loads(e.read() or b"{}")
                if e.code == 429 and attempt < 2:
                    time.sleep(int(((j.get("parameters") or {}).get("retry_after")) or 3))
                    continue
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                if attempt == 2:
                    raise RuntimeError(f"telegram {method} 네트워크 오류: {type(getattr(e, 'reason', e)).__name__}") from None
                time.sleep(1 + attempt * 2)
        if not j.get("ok"):
            raise RuntimeError(f"telegram {method} 실패: {str(j.get('description'))[:100]}")
        return j["result"]

    def send(self, text, buttons=None, reply_to=None, force_reply=False, name=None, log=False, convo=False, silent=False):
        if log == "main" or convo:
            log = False
        elif self.log_chat and not log and getattr(config, "MAIN_CONVO_ONLY", False) and not reply_to and not force_reply \
                and not OWNER_TODO_RX.search(text or ""):
            log = True
        elif self.log_chat and not log and not _needs_owner(text, buttons, force_reply):
            log = True
        if log and self.log_chat:
            p = {"chat_id": self.log_chat, "text": text[:4000], "disable_web_page_preview": True,
                 "disable_notification": True}
            if buttons:
                p["reply_markup"] = {"inline_keyboard": keyboard(buttons)}
            return "L" + str(self.api("sendMessage", **p)["message_id"])
        p = {"chat_id": self.chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            p["reply_markup"] = {"inline_keyboard": keyboard(buttons)}
        elif force_reply:
            p["reply_markup"] = {"force_reply": True}
        if reply_to and str(reply_to).isdigit():
            p["reply_to_message_id"] = int(reply_to)
            p["allow_sending_without_reply"] = True
        if silent:
            p["disable_notification"] = True
        mid = str(self.api("sendMessage", **p)["message_id"])
        try:
            import slack_cs
            slack_cs.post(mid, (self.tag or "") + text[:4000], buttons=buttons,
                          thread_mid=(str(reply_to) if reply_to and str(reply_to).isdigit() else None))
        except Exception:
            pass
        return mid

    def edit_card(self, message_id, text, buttons=None):
        mid = str(message_id or "")
        chat = self.chat_id
        if mid.startswith("L") and self.log_chat:
            chat, mid = self.log_chat, mid[1:]
        if not mid.isdigit():
            raise RuntimeError("카드 번호 아님")
        body = text[:4096 - len(self.tag or "") - 4]
        try:
            self.api("editMessageText", chat_id=chat, message_id=int(mid), text=body, disable_web_page_preview=True,
                     reply_markup={"inline_keyboard": keyboard(buttons) if buttons else []})
        except RuntimeError as e:
            if "not modified" not in str(e):
                raise
        if chat == self.chat_id:
            try:
                import slack_cs
                slack_cs.update(mid, (self.tag or "") + body, buttons=buttons)
            except Exception:
                pass
        return mid

    def send_photo(self, path, caption="", reply_to=None):
        import uuid
        b = uuid.uuid4().hex
        cap = ((self.tag or "") + caption)[:1000]
        fields = [("chat_id", self.chat_id), ("caption", cap)]
        if reply_to and str(reply_to).isdigit():
            fields.append(("reply_to_message_id", str(reply_to)))
        body = b""
        for k, v in fields:
            body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
        with open(path, "rb") as f:
            body += f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="photo.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + f.read() + b"\r\n"
        body += f"--{b}--\r\n".encode()
        req = urllib.request.Request(self.base + "sendPhoto", data=body, headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                j = json.loads(r.read())
        except urllib.error.HTTPError as e:
            j = json.loads(e.read() or b"{}")
        if not j.get("ok"):
            raise RuntimeError(f"telegram sendPhoto 실패: {str(j.get('description'))[:100]}")
        return str(j["result"]["message_id"])

    def strip_buttons(self, message_id):
        try:
            self.api("editMessageReplyMarkup", chat_id=self.chat_id, message_id=int(message_id), reply_markup={"inline_keyboard": []})
        except Exception:
            pass

    def clear_buttons(self, message_id, note, buttons=None):
        try:
            self.api("editMessageReplyMarkup", chat_id=self.chat_id, message_id=int(message_id), reply_markup={"inline_keyboard": []})
        except Exception:
            pass
        return self.send(note, buttons=buttons, reply_to=message_id)

    def answer_cb(self, cb_id, text=""):
        try:
            self.api("answerCallbackQuery", callback_query_id=cb_id, text=text[:190])
        except Exception:
            pass


class DryTG:
    """키체인 값이 없을 때: 텔레그램 대신 outbox 파일."""
    dry = True
    supports_groups = True
    chat_id = "dry"

    _n = 0

    def _write(self, name, text):
        DryTG._n += 1
        if os.path.exists(os.path.join(config.OUTBOX, name)):
            name = name.replace(".txt", f"_{DryTG._n}.txt")
        path = os.path.join(config.OUTBOX, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return "dry:" + name

    def send(self, text, buttons=None, reply_to=None, force_reply=False, name=None, log=False, convo=False, silent=False):
        name = name or time.strftime("%Y%m%d_%H%M%S") + f"_msg_{int(time.time()*1000) % 100000}.txt"
        btn = ("\n\n[버튼] " + " | ".join(t for t, _ in _flat(buttons))) if buttons else ""
        if force_reply:
            btn += "\n\n[답장 대기]"
        head = f"(답장 대상: {reply_to})\n" if reply_to else ""
        return self._write(name, head + text + btn)

    def send_photo(self, path, caption="", reply_to=None):
        return self.send(f"[사진 첨부] {os.path.basename(path)}\n{caption}", reply_to=reply_to)

    def strip_buttons(self, message_id):
        pass

    def edit_card(self, message_id, text, buttons=None):
        self.send(text, buttons=buttons, name=time.strftime("%Y%m%d_%H%M%S") + "_cardedit_" + re.sub(r"\W", "_", str(message_id))[-40:] + ".txt")
        return str(message_id)

    def clear_buttons(self, message_id, note, buttons=None):
        return self.send(note, buttons=buttons, reply_to=message_id, name=time.strftime("%Y%m%d_%H%M%S") + "_note_" + re.sub(r"\W", "_", str(message_id))[-40:] + ".txt")

    def answer_cb(self, cb_id, text=""):
        pass


def make_tg():
    tok = keychain(*config.TG_TOKEN_KEYCHAIN)
    chat = keychain(*config.TG_CHAT_KEYCHAIN)
    if tok and chat:
        icon = {"brand_b": "🟠", "brand_c": "⚫"}.get(getattr(config, "CS_BRAND_ID", getattr(config, "CS_BRAND", "brand_a")), "🔵")
        return LiveTG(tok, chat, log_chat=keychain("telegram-cs-logchat", config.TG_CHAT_KEYCHAIN[1]),
                      tag=f"{icon} {config.BRAND_NAME} │ ")
    return DryTG()


def _order_line(row):
    oj = row.get("order_json") or {}
    os_ = oj.get("orders") or []
    if oj.get("match") == "market":
        mk = {"coupang": "쿠팡", "esm": "지마켓·옥션"}.get(oj.get("market"), "마켓")
        line = f"📦 {mk} 상품: {(oj.get('product') or '')[:40]}"
        return line + (f"\n   {mk} 주문번호 {oj['market_order_no']}" if oj.get("market_order_no") else "\n   (주문번호 없는 상품 문의)")
    if not os_:
        why = {"member_no_orders": "이 회원의 최근 3개월 주문이 없어요", "none": "고객이 주문번호나 아이디를 안 알려줬어요",
               "not_found": "자사몰에서 이 주문을 못 찾았어요", "error": "주문을 찾다가 오류가 났어요"}.get(oj.get("match"), "주문 정보가 없어요")
        return f"📦 주문: 못 찾음 — {why}"
    o = os_[0]
    items = ", ".join(f"{(i.get('option_value') or i.get('product_name') or '')[:30]} {i.get('quantity')}개" for i in (o.get("items") or [])[:3])
    st = ", ".join(sorted({i.get("status_text") or "" for i in (o.get("items") or [])} - {""}))
    line = f"📦 주문: {items}" + (f" · {st}" if st else "")
    if o.get("return_deadline"):
        line += f" · 반품 가능 {o['return_deadline']}까지"
    line += f"\n   주문번호 {o.get('order_id')}"
    if len(os_) > 1:
        line += f" (이 고객 최근 주문 {len(os_) - 1}건 더 있음)"
    return line


def _when(row):
    m = re.match(r"\d{4}-(\d{2})-(\d{2})[ T](\d{2}:\d{2})", row.get("created_at") or "")
    return f"{int(m.group(1))}/{int(m.group(2))} {m.group(3)}" if m else (row.get("created_at") or "")[5:16]


VERIFY_RX = re.compile(r"확인|들어갔|보내졌|나갔|갔어|봐\s*줘|봐봐")


def _norm_txt(t):
    return re.sub(r"\s+", " ", re.sub(r"<br\s*/?>", "\n", str(t or ""), flags=re.I)).strip()


def self_verify(row, text):
    try:
        if row["channel"] == "esm":
            import post_esm
            d = post_esm.check(row, text)
            if not d.get("found"):
                return None
            return "sent" if d.get("same") else ("diff" if d.get("answered") else "absent")
        if row["channel"] == "kakao":
            import collect_kakao
            chat_id = str(row["ext_id"]).split(":")[0]
            room = next((x for x in (collect_kakao.read_raw() or {}).get("items") or [] if str(x.get("id")) == chat_id), None)
            last, mine = _norm_txt((room or {}).get("last_message")), _norm_txt(text)
            if room and len(last) >= 20 and (last in mine or mine in last):
                return "sent"
            return None
    except Exception as e:
        print("[tg] self_verify 실패:", type(e).__name__, str(e)[:120], file=sys.stderr)
    return None


VERIFY_NOTE = {"sent": "✅ 고객에게 보냈어요 (봇이 다시 확인: 보낸 글 그대로 들어가 있어요)",
               "diff": "⚠️ 답변은 달려 있는데 보낸 글과 달라요(봇이 다시 확인). 고객 화면에 다른 답이 먼저 달렸을 수 있어요.",
               "absent": "❌ 안 들어갔어요(봇이 다시 확인: 답변이 비어 있어요). [이대로 보내기]를 다시 누르면 보내요."}


def verify_and_report(con, tg, iid, reply_to=None):
    """에러 난 발송을 봇이 다시 확인하고 결과를 한 줄로 알린다."""
    row = store.get(con, iid)
    if not row:
        return None
    text = row.get("final_text") or ""
    if not text:
        try:
            text = json.load(open(os.path.join(config.DRY_DIR, f"{row['channel']}_{row['ext_id'].replace(':', '_')}.json"), encoding="utf-8"))["text"]
        except Exception:
            text = row.get("draft") or ""
    v = self_verify(row, text)
    store.log(con, "self_verify", iid, result=v)
    if v == "sent":
        store.update(con, iid, status="sent", final_text=text)
    elif v == "absent":
        store.update(con, iid, status="carded", final_text=text)
    note = VERIFY_NOTE.get(v) or f"🔎 {row['channel']} 채널은 봇이 다시 읽어 볼 방법이 아직 없어요(조회 기능 없음). 이 건만 채널 화면에서 봐야 해요."
    tg.send(note, reply_to=reply_to or row.get("tg_message_id"),
            buttons=[("✅ 이대로 보내기", f"send|{iid}")] if v == "absent" else None)
    return v


def _fail_text(e):
    if isinstance(e, SendBlocked):
        return _gate_msg(e.reasons)
    s = str(e)
    if "STALE" in s:
        last = re.sub(r"\s+", " ", store.mask_phone(getattr(e, "last_msg", "") or "")).strip()
        if last:
            return f"⛔ 안 보냈어요 — 그 사이 채팅방에 새 메시지가 있어요: \"{last[:80]}\"\n👉 새 메시지 보고 답장을 다시 써야 해요(새 카드가 곧 와요)."
        return "⛔ 안 보냈어요 — 그 사이 고객이 새 메시지를 보냈거나 답장이 이미 나갔어요. 채팅방을 한 번 확인해 주세요."
    if "이미 답변된" in s or "중복" in s:
        return "⛔ 안 보냈어요. 이미 답글이 달려 있어요(두 번 달리지 않게 멈춤)."
    if "확인 실패" in s:
        return "❌ 보냈는지 확인이 안 돼요. 다시 누르지 말고 고객 채팅방에서 직접 확인해 주세요."
    if "로그인" in s or "Login" in s:
        return "❌ 못 보냈어요. 로그인이 풀려 있어요. 다시 로그인되면 버튼을 다시 눌러 주세요."
    if "최소화" in s or "창" in s:
        return "❌ 못 보냈어요. 원격 브라우저 창이 열려 있어서 멈췄어요. 창을 내리고 다시 눌러 주세요."
    return "❌ 못 보냈어요. 고객 채팅방(게시판)에서 직접 확인해 주세요. (" + s[:60] + ")"


def card_text(row):
    body = _card_body(row)
    note = None
    if brand.brand_a_ops_ok(row) and getattr(config, "WMS_BUTTONS_ENABLED", True):
        try:
            import claim_c24
            note = claim_c24.card_note(row)
        except Exception:
            note = None
    if note:
        body += "\n\n" + note
    return body + ("\n\n" + config.CARD_FOOTER_LOCKED if not config.POST_ENABLED else "")


def _card_body_full(row):
    ch = row["channel"]
    head = ("[브랜드B] " if brand.coupang_brand_b_in_brand_a(row) else "") + f"{CH_ICON.get(ch, '📨')} {CH_LABEL.get(ch, ch)} 문의 · {_when(row)}"
    oj = row.get("order_json") or {}
    if ch == "kakao" and not (row.get("draft") or row.get("final_text")):
        return (f"{head}\nAI가 답장을 못 썼어요. 카카오톡에서 직접 답해 주세요.\n\n🙋 고객이 보낸 말\n"
                f"{store.mask_phone(row.get('body') or '')[:200]}\n\n채팅방: {oj.get('room_url')}")
    cat = config.CATEGORIES.get(row.get("category"), "기타") if row.get("category") else "기타"
    tags = [RISK_LABEL.get(r, r) for r in (row.get("risk") or [])]
    q = store.mask_phone(row.get("body") or "" if ch == "kakao" else f"{row.get('title') or ''} / {row.get('body') or ''}")
    q = q[:300] + ("…" if len(q) > 300 else "")
    acts, unk, lint = row.get("owner_actions") or [], row.get("unknowns") or [], row.get("lint") or []
    text = row.get("final_text") or row.get("draft") or ""
    out = [head, f"종류: {cat}" + (f"  |  {' · '.join(tags)}" if tags else ""), "", "🙋 고객 질문", q, "", _order_line(row)]
    ml = _money_line(row)
    if ml:
        out.insert(1, ml)
    if ch == "kakao":
        k, pr = oj.get("kakao") or {}, oj.get("photo_review")
        if pr:
            j = "사진만으로는 판단이 어려워요" if pr.get("judgment") == "판단불가" else pr.get("judgment")
            out.append(f"📷 고객 사진 {pr.get('files')}장 — AI가 본 결과(참고만): {j}. {(pr.get('basis') or '')[:100]}")
        elif k.get("photos"):
            out.append(f"📷 고객 사진 {len(k['photos'])}장 (AI가 아직 못 봄)")
    asks = [re.sub(r"^질문:\s*", "", a) for a in acts if re.match(r"^질문:", a or "")]
    if asks:
        out += ["", "❓ 봇이 몰라서 여쭤봐요 — 이 카드에 '답장'으로 알려 주시면 그 내용으로 고객 답장을 고쳐 드려요"] + [f"• {a}" for a in asks]
    out += ["", "✍️ 고객에게 보낼 답장" + (" (운영자가 고친 글)" if row.get("final_text") else " (AI가 쓴 글)"), "───────────", text, "───────────"]
    bot_acts = [re.sub(r"^봇:\s*", "", a) for a in acts if re.match(r"^봇:", a or "")]
    own_acts = [re.sub(r"^운영자:\s*", "", a) for a in acts if not re.match(r"^(봇|질문):", a or "")]
    if not _promise_backed(row, text):
        out += ["", "⚠️ 답장에 '접수·발송해 드릴게요'가 있는데 봇이 진행 중인 처리(창고 등록·예약)가 없어요 — 그래서 자동으로 안 보냈어요"]
    if not _done_claim_backed(row, text):
        out += ["", "⚠️ 답장에 '~해 드렸어요·해 두었어요·요청해 두었어요' 완료 문장이 있는데 봇 처리 기록(24시간)이 없어요 — 실제로 처리했을 때만 보내 주세요"]
    if bot_acts:
        out += ["", "🤖 봇이 할 일 (알아서 함)"] + [f"• {a}" for a in bot_acts]
    out += ["", "👉 운영자가 할 일"] + ([f"• {a}" for a in own_acts] if own_acts else ["• 없음 — 답장만 읽고 [이대로 보내기]를 누르면 끝"])
    if unk:
        out += ["", "🤔 AI가 판단해서 쓴 부분 — 이렇게 보낼까요? (괜찮으면 [이대로 보내기], 아니면 [고쳐서 보내기]로 말해 주세요)"] + ["• " + _AI_PREFIX_RX.sub("", u) for u in unk]
    if lint:
        out += ["", "⚠️ 답장에서 걸린 것: " + ", ".join(str(x).replace("카페24", "자사몰").replace("출처 없는 수치", "근거 확인 안 된 숫자") for x in lint)]
    if ch == "kakao" and oj.get("room_url"):
        out += ["", f"채팅방: {oj.get('room_url')}"]
    return "\n".join(out)


AUTO_DONE_RX = re.compile(r"발송|회수|수거|송장|결제\s*확인|입금\s*확인")
ACT_KR = {"reship": "재발송", "pickup": "수거", "qty": "수량 변경", "cancel": "출고 전 취소"}


def _bot_did(row):
    """봇이 이미 한 일 한 줄 + 결제 링크 여부."""
    did, link = [], False
    if row.get("draft") or row.get("final_text"):
        did.append("답장 써 뒀어요")
    if brand.brand_a_ops_ok(row):
        try:
            import pay_watch
            link = any(pay_watch._has_link(row, k) for k in pay_watch.KIND_KR)
        except Exception:
            pass
    if link:
        did.append("결제 링크 넣음 → 결제되면 재발송·수거는 봇이 해요")
    try:
        con = store.connect()
        acts = con.execute("SELECT kind, status FROM actions WHERE inquiry_id=? AND kind IN ('reship','pickup','qty','cancel')",
                           (row["id"],)).fetchall()
        done = [ACT_KR[a["kind"]] for a in acts if a["status"] in ("submitted", "verified")]
        if done:
            did.append("·".join(done) + " 등록함")
    except Exception:
        pass
    os_ = (row.get("order_json") or {}).get("orders") or []
    if os_:
        st = sorted({i.get("status_text") or "" for i in (os_[0].get("items") or [])} - {""})
        did.append(f"주문 {str(os_[0].get('order_id') or '')[-4:]} 찾음" + (f"({', '.join(st)})" if st else ""))
    return did, link


def _prev_lines(row):
    if row.get("channel") != "kakao":
        return []
    ctx = (((row.get("order_json") or {}).get("kakao") or {}).get("context")) or []
    short = lambda t, n: (lambda x: x[:n] + ("…" if len(x) > n else ""))(re.sub(r"\s+", " ", store.mask_phone(t or "")).strip())
    cust = next((c for c in reversed(ctx) if c.get("who") == "고객" and (c.get("text") or "").strip()), None)
    ours = next((c for c in reversed(ctx) if c.get("who") == "브랜드A" and (c.get("text") or "").strip()), None)
    out = []
    if cust:
        out.append(f"   ↳ 앞서 고객({cust.get('at', '')}): {short(cust['text'], 80)}")
    if ours:
        out.append(f"   ↳ 우리 답({ours.get('at', '')}): {short(re.sub(r'^안녕하세요,? 고객님 브랜드A입니다[.]?', '', ours['text'].strip()), 110)}")
    return out


AMOUNT_RX = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{4,7})\s*원")
REFUND_PROC_RX = re.compile(r"(입고|검수|회수|수거|도착|반품\s*확인)[^.\n]{0,25}(확인|완료|되면|된\s*뒤|된\s*후|마치면)[^.\n]{0,25}환불")
REFUND_DONE_RX = re.compile(r"환불(해\s*드렸|을\s*해\s*드렸|\s*처리했|\s*처리됐|\s*완료했|이\s*완료|됐습니다|되었습니다)|취소해\s*드렸|취소했습니다|취소됐습니다")


def _money_line(row):
    risk = set(row.get("risk") or [])
    draft = row.get("final_text") or row.get("draft") or ""
    words = [w for w in getattr(config, "AUTO_PAYFLOW_BLOCK_WORDS", ()) if w in draft]
    if "money" not in risk and not words:
        return ""
    amts = []
    for m in AMOUNT_RX.finditer(draft):
        a = m.group(1).replace(",", "")
        if a not in amts:
            amts.append(a)
    oj = row.get("order_json") or {}
    pays = []
    for o in oj.get("orders") or []:
        p = str(o.get("payment_amount") or o.get("actual_payment_amount") or "").split(".")[0]
        if p and p not in pays:
            pays.append(p)
    if not amts and not words:
        return ""
    f = lambda v: f"{int(v):,}원" if str(v).isdigit() else str(v)
    parts = ["💰 돈 컨펌 — 답장 속 금액: " + (" · ".join(f(a) for a in amts) if amts else "없음"),
             "주문 결제액(조회값): " + (" · ".join(f(p) for p in pays) if pays else "조회값 없음")]
    if amts and pays and not set(amts) & set(pays):
        parts.append("⚠ 답장 금액이 결제액과 다름 — 반품비·쿠폰·부분취소 계산인지 확인")
    if words:
        parts.append("답장에 든 돈 표현: " + " · ".join(words))
    return "\n".join(parts)


def _card_body(row):
    ch = row["channel"]
    oj = row.get("order_json") or {}
    cat = config.CATEGORIES.get(row.get("category"), "") if row.get("category") else ""
    head = ("[브랜드B] " if brand.coupang_brand_b_in_brand_a(row) else "") + f"{CH_ICON.get(ch, '📨')} {CH_LABEL.get(ch, ch)} · {_when(row)}" + (f" · {cat}" if cat else "")
    q = store.mask_phone(row.get("body") or "" if ch == "kakao" else f"{row.get('title') or ''} {row.get('body') or ''}")
    q = re.sub(r"\s+", " ", q).strip()
    q = q[:90] + ("…" if len(q) > 90 else "")
    if ch == "kakao" and not (row.get("draft") or row.get("final_text")):
        return f"{head}\n🗣 {q}\n👉 할 일: AI가 답장을 못 썼어요. 카카오톡에서 직접 답해 주세요.\n\n채팅방: {oj.get('room_url')}"
    did, link = _bot_did(row)
    acts = [a for a in (row.get("owner_actions") or []) if not (link and AUTO_DONE_RX.search(a))]
    todo = " / ".join(re.sub(r"\s+", " ", a)[:60] for a in acts[:2]) if acts else "답장 읽고 [이대로 보내기]"
    more = len(row.get("unknowns") or []) + len(row.get("lint") or []) + max(0, len(acts) - 2)
    asks = [re.sub(r"^질문:\s*", "", a) for a in acts if re.match(r"^질문:", a or "")]
    if asks:
        todo = "❓ " + " / ".join(re.sub(r"\s+", " ", a)[:80] for a in asks[:2]) + "\n   → 이 카드에 '답장'으로 알려 주시면 그 내용으로 고쳐서 보내요"
    out = [head, f"🗣 {q}"] + _prev_lines(row) + [f"🤖 {' · '.join(did)}" if did else "🤖 —", f"👉 할 일: {todo}"]
    text = row.get("final_text") or row.get("draft") or ""
    gw = _gate_warn(row, text)
    if gw:
        out.append(gw.strip())
    if more:
        out.append(f"⚠️ 확인할 것 {more}개 더 — [🔎 자세히]")
    out += ["", "✍️ 보낼 답장" + (" (사람이 고친 글)" if row.get("final_text") else ""), "───────────", text, "───────────"]
    return "\n".join(out)


def buttons_for(row):
    iid = row["id"]
    if row["channel"] == "kakao" and not (row.get("draft") or row.get("final_text")):
        return [("👍 직접 답했어요", f"done|{iid}")]
    b = [("✅ 이대로 보내기", f"send|{iid}"), ("✏️ 고쳐서 보내기", f"edit|{iid}"), ("👤 내가 맡을게", f"take|{iid}")]
    if row["channel"] == "kakao":
        b.append(("👍 직접 답했어요", f"done|{iid}"))
    b.append(("🔎 자세히", f"more|{iid}"))
    return b


def follow_buttons(row):
    return [("✍️ 이어서 답장", f"edit|{row['id']}")] if row.get("channel") == "kakao" else None


def bb_pickup_ok(row=None):
    return (not getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "BB_PICKUP_ENABLED", False)
            and (row is None or brand.is_brand_b(row)))


def _card_buttons(row, cache=None):
    """v3: 답장 버튼 + (있으면) 창고 처리 버튼(📦 재발송 등록·↩️ 반품 수거 신청·수량 바꾸기·출고 전 취소) — 창고 버튼은 새 줄에서."""
    base = buttons_for(row)
    if bb_pickup_ok(row):
        try:
            import actions
            extra = actions.card_buttons(row, cache)
        except Exception:
            extra = []
        return [base, extra] if extra else base
    if not (brand.brand_a_ops_ok(row) and getattr(config, "WMS_BUTTONS_ENABLED", True)):
        return base
    try:
        import actions
        extra = actions.card_buttons(row, cache)
    except Exception:
        extra = []
    try:
        import claim_c24
        claim = claim_c24.card_buttons(row, cache)
    except Exception:
        claim = []
    if claim:
        return [base] + ([extra] if extra else []) + [claim]
    return [base, extra] if extra else base


def _photo_requested(row):
    ctx = (((row.get("order_json") or {}).get("kakao") or {}).get("context")) or []
    asked = False
    for c in ctx:
        t = c.get("text") or ""
        if c.get("who") == "고객" and not t.startswith("[사진"):
            asked = False
        elif c.get("who") == "브랜드A" and "사진" in t:
            asked = True
    return asked


DEPOSIT_ASK_RX = re.compile(r"송금|입금|이체")
DEPOSIT_NAME_Q_RX = re.compile(r"(주문자|입금자)\s?(명|성함|이름|분)[^\n]{0,60}?(알려|말씀)")
DEPOSIT_DONE_RX = re.compile(r"입금\s?확인(이\s?)?\s?(됐|되었|완료|돼)|배송\s?준비|출고")


_AI_PREFIX_RX = re.compile(r"^AI 판단:\s*")
_GREETING_RX = re.compile(r"^안녕하세요,? 고객님 \S+입니다[.]?")
OPENED_RX = re.compile(r"뜯|개봉|열어|사용했|써\s*봤|한\s*통은|한\s*개는")


def _amounts_known(text):
    """답장 속 금액이 전부 config.KNOWN_FEE_AMOUNTS 에 있는 정책 금액뿐인가."""
    known = {a.replace(",", "").replace("원", "").strip() for a in getattr(config, "KNOWN_FEE_AMOUNTS", ())}
    return all(m.group(1).replace(",", "") in known for m in AMOUNT_RX.finditer(text or ""))


def _bb_return_reply_ok(row, draft):
    if REFUND_DONE_RX.search(draft) or OPENED_RX.search(row.get("body") or ""):
        return False
    return _amounts_known(draft)


def auto_eligible(row):
    """자동 발송 대상인가 (AUTO_SEND_CATEGORIES·AUTO_SEND_CHANNELS 기준)."""
    if not config.AUTO_SEND_CATEGORIES or not config.POST_ENABLED:
        return False
    if row.get("category") not in config.AUTO_SEND_CATEGORIES or row.get("category") in config.PERMANENT_APPROVAL_CATEGORIES:
        return False
    if row.get("lint") or row["channel"] not in getattr(config, "AUTO_SEND_CHANNELS", ("cafe24", "naverpay")):
        return False
    if brand.coupang_brand_b_in_brand_a(row):
        return False


    if not re.sub(r"\[사진[^\]]*\]", "", row.get("body") or "").strip() and not _photo_requested(row):
        return False
    risk = set(row.get("risk") or [])
    draft = row.get("draft") or ""
    early = _early_exchange_done(row)


    bb_defect = row.get("category") == "C07" and not getattr(config, "BRAND_A_OPS_ENABLED", True)
    if not early and not bb_defect and ((row.get("order_json") or {}).get("photo_review") or {}).get("judgment") in ("초기불량", "배송파손"):
        return False
    if not _done_claim_backed(row, draft) or not _promise_backed(row, draft):
        return False


    _oj = row.get("order_json") or {}
    _ords = _oj.get("orders") or []
    if (_oj.get("kakao_deposit") or {}).get("owner"):
        return False
    if (_oj.get("deposit_match") or {}).get("unverified"):
        return False


    _body = row.get("body") or ""
    if not _ords:
        deposit_ack = bool(DEPOSIT_ASK_RX.search(_body)) and "환불" not in _body and _oj.get("match") in ("none", "member_no_orders") \
            and bool(DEPOSIT_NAME_Q_RX.search(draft)) and not DEPOSIT_DONE_RX.search(draft)
    else:
        deposit_ack = bool(DEPOSIT_ASK_RX.search(_body)) and "환불" not in _body and any("무통장" in str(o.get("payment_method_name") or "") for o in _ords)
    try:
        import kakao_buy
        if kakao_buy.auto_ok(row):
            deposit_ack = True
    except Exception:
        pass
    if not getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "BB_RETURN_FIRST_REPLY_AUTO", False) \
            and row.get("category") == "C06" and _bb_return_reply_ok(row, draft):
        deposit_ack = True
    if not getattr(config, "BRAND_A_OPS_ENABLED", True) and risk & (set() if deposit_ack else {"money"} if bb_defect else {"money", "exchange_order"}):
        return False
    if row["channel"] in ("coupang", "coupang2") and "money" in risk:
        return False
    if "ask_owner" in risk or PROMISE_RX.search(draft):
        return False
    words_txt = re.sub(r"무료\s*배송|배송비?\s*(는|도|가)?\s*무료", "", draft)
    if getattr(config, "REFUND_PROC_AUTO", False) and not REFUND_DONE_RX.search(draft) and _amounts_known(draft):

        words_txt = "".join(x.replace("환불", "") if REFUND_PROC_RX.search(x) else x for x in re.split(r"(?<=[.!?])\s*|\n", words_txt))
    return not (risk & {"complaint", "b2b"}) and (early or not any(w in words_txt for w in getattr(config, "AUTO_PAYFLOW_BLOCK_WORDS", ())))


EARLY_DEFECT_DAYS = 10
USED_RX = re.compile(r"쓰다가|쓰던|사용\s*중|사용하다|사용하던|몇\s*달|개월|떨어뜨|떨어트|밟|넘어지|부딪")
EXCH_LIVE = ("verified", "submitted", "queued", "submitting")


def _early_defect(row):
    if row.get("category") != "C07" or not getattr(config, "BRAND_A_OPS_ENABLED", True):
        return None
    if USED_RX.search(f"{row.get('title') or ''} {row.get('body') or ''}"):
        return None
    oj = row.get("order_json") or {}
    if (oj.get("photo_review") or {}).get("judgment") not in (None, "", "초기불량", "배송파손"):
        return None
    import actions
    oid = actions._order_id(row)
    o = next((x for x in (oj.get("orders") or []) if x.get("order_id") == oid), None)
    if not o or not o.get("order_date"):
        return None
    try:
        asked = dt.date.fromisoformat(str(row.get("created_at") or dt.date.today())[:10])
        days = (asked - _received_date(o, asked)).days
    except ValueError:
        return None
    return oid if 0 <= days <= EARLY_DEFECT_DAYS else None


_CJ_DONE = {}


def _received_date(o, asked):
    """수령일 = 카페24 배송완료일 → CJ 송장 배송완료일 → 둘 다 없으면 고객이 문의한 날(받았다고 말한 때)."""
    items = o.get("items") or []
    for it in items:
        if it.get("delivered_date"):
            return dt.date.fromisoformat(str(it["delivered_date"])[:10])
    for it in items:
        no = it.get("tracking_no")
        if not no or "CJ" not in (it.get("shipping_company_name") or "CJ"):
            continue
        if no not in _CJ_DONE:
            try:
                import pickup_watch
                _CJ_DONE[no] = next((e[0] for e in pickup_watch.cj_events(no) if e[2] == "배송완료"), "")
            except Exception:
                _CJ_DONE[no] = ""
        if _CJ_DONE[no]:
            return dt.date.fromisoformat(_CJ_DONE[no][:10])
    return asked


def _early_exchange_done(row):
    if not _early_defect(row):
        return False
    try:
        con = store.connect()
        n = con.execute(f"SELECT COUNT(*) FROM actions WHERE inquiry_id=? AND kind='reship' AND status IN ({','.join('?' * len(EXCH_LIVE))})",
                        (row["id"], *EXCH_LIVE)).fetchone()[0]
    except Exception:
        return False
    return n > 0


def auto_exchange(con, tg, row):
    """받자마자 불량 → 창고 재발송+수거 자동 등록. 같은 주문에 이미 교환(다른 채널 문의 포함)이 있으면 건너뜀."""
    oid = _early_defect(row)
    if not oid:
        return None
    import actions
    try:
        import pay_watch
    except ImportError:  # payment-link module not included in the public release
        return None
    actions.ensure(con)
    dup = con.execute(f"SELECT aid, inquiry_id FROM actions WHERE kind='reship' AND inquiry_id!=? AND status IN ({','.join('?' * len(EXCH_LIVE))}) "
                      "AND json_extract(params,'$.order_id')=? AND created_at >= datetime('now','localtime','-14 day')",
                      (row["id"], *EXCH_LIVE, oid)).fetchone()
    if dup:
        store.log(con, "early_exchange_dup", row["id"], aid=dup["aid"], other=dup["inquiry_id"])
        return "dup"
    res = []
    for k, ex in (("reship", None), ("pickup", {"reason": "상품불량 교환 회수"})):
        r, a = pay_watch._auto_action(con, tg, row["id"], k, "받자마자 불량", ex)
        if r == "ask":
            pay_watch._show_cards(con, tg, row["id"], [k])
        res.append((k, r, a))
    store.log(con, "early_exchange", row["id"], order_id=oid, result={k: r for k, r, _ in res})
    pay_watch._auto_report(tg, f"{row.get('customer_masked') or ''}님(받자마자 불량, 주문 {oid[-4:]})", res)
    return {k: r for k, r, _ in res}


DONE_CLAIM = re.compile(r"(접수|등록|신청|발송|출고|처리|환불|취소|교환|회수|수거|재발송)(을|를|로)?\s?(다시\s)?(해\s?|해서\s?)?"
                        r"(드렸|했어요|했습니다|완료했|완료됐|완료되었)|보내\s?드렸"

                        r"|(접수|등록|신청|발송|출고|처리|교환|회수|수거|재발송|진행)(을|를|은|는|도|로)?\s?(다\s)?(해\s?|해서\s?)(두었|뒀|둬|놓았|놨)"
                        r"|(접수|등록)(이\s|은\s|는\s)?(돼|되어|된\s?상태로?)\s?있(?!지)"

                        r"|(요청|조치|전달)(을|를|은|는|도|로)?\s?(해\s?|해서\s?)?(두었|뒀|둬|놓았|놨|드렸)|요청\s?드렸")


COUPANG_CLAIM_DB = {"coupang": "~/coupang/state.db", "coupang2": "~/coupang2/state.db"}


def _coupang_claim_done(row):
    import os, sqlite3
    oj = row.get("order_json") or {}
    no = str(oj.get("market_order_no") or "").strip()
    db = COUPANG_CLAIM_DB.get(row.get("channel"))
    if not no or not db or not os.path.exists(os.path.expanduser(db)):
        return False
    try:
        c = sqlite3.connect(os.path.expanduser(db), timeout=10)
        try:
            return bool(c.execute("SELECT 1 FROM claim WHERE order_id=? AND at >= datetime('now','localtime','-3 day')", (no,)).fetchone())
        finally:
            c.close()
    except Exception:
        return False


def _done_claim_backed(row, draft):
    if not DONE_CLAIM.search(draft or ""):
        return True
    if ((row.get("order_json") or {}).get("kakao_buy") or {}).get("created"):
        return True
    if _coupang_claim_done(row):
        return True
    room = ":".join(str(row.get("id") or "").split(":")[:2])
    if not room:
        return False
    try:
        con = store.connect()
        n = con.execute("SELECT COUNT(*) FROM actions WHERE (inquiry_id=? OR inquiry_id LIKE ?) AND status IN ('verified','sent','submitted','queued') AND kind != 'ship_notify' "
                        "AND updated_at >= datetime('now','localtime','-1 day')", (room, room + ":%")).fetchone()[0]
    except Exception:
        return False
    return n > 0


PROMISE_CLAIM = re.compile(r"(접수|등록|신청|발송|출고|교환|회수|수거|재발송)(을|를|도)?\s?(다시\s|바로\s|지금\s)*(해\s?)?(드릴게요|드릴께요|드리겠습니다)"
                           r"|보내\s?드릴게요|보내\s?드리겠습니다|(바로|지금)\s?(접수|등록)(하고|해서|하겠)")
PROMISE_COND = re.compile(r"시면|되면|주시면|오면|받으면|확인\s?후|결제\s?후|뒤에|후에|원하시")


PROMISE_ASK = re.compile(r"(알려|말씀해|보내|남겨|적어)\s?주(세요|시겠어요|실\s?수)")

PROMISE_ASK_INFO = re.compile(r"성함|이름|연락처|전화\s?번호|휴대폰|주소|제품|주문\s?번호|입금자")


def _asks_info(sent):
    return bool(PROMISE_ASK.search(sent) and PROMISE_ASK_INFO.search(sent) and "사진" not in sent)


def _promise_backed(row, draft):
    sents = re.split(r"(?<=[.!?])\s+|\n+", draft or "")
    def cond(i, x, m):
        return bool(PROMISE_COND.search(x[:m.start()]) or (i > 0 and _asks_info(sents[i - 1])))
    if not any(not cond(i, x, m) for i, x in enumerate(sents) for m in PROMISE_CLAIM.finditer(x)):
        return True
    room = ":".join(str(row.get("id") or "").split(":")[:2])
    if not room:
        return False
    try:
        con = store.connect()
        n = con.execute("SELECT COUNT(*) FROM actions WHERE (inquiry_id=? OR inquiry_id LIKE ?) AND kind != 'ship_notify' "
                        "AND status IN ('ready','queued','submitting','submitted','verified') "
                        "AND updated_at >= datetime('now','localtime','-7 day')", (room, room + ":%")).fetchone()[0]
        asks = store.kv_get(con, "pay_asks", {}) or {}
    except Exception:
        return False
    return n > 0 or any(k == room or k.startswith(room + ":") for k in asks)


def _qa(row, reply=None, q_max=150, a_max=350):
    def cut(s, n):
        s = re.sub(r"\s+", " ", s or "").strip()
        return s if len(s) <= n else s[:n] + "…"
    q = cut(row.get("body"), q_max) or "(내용 없음)"
    a = cut(reply if reply is not None else (row.get("final_text") or row.get("draft")), a_max) or "(내용 없음)"
    return f"💬 고객: {q}\n↩️ 답장: {a}"


def _auto_note(row, head):
    """자동 발송 알림: 누구·어디·무슨 문의 + 앞 대화·고객 글 전문·보낸 답장 전문."""
    cat = (config.CATEGORIES.get(row.get("category")) or row.get("category") or "")
    cat = cat if isinstance(cat, str) else str(row.get("category") or "")
    ch = row["channel"]
    tidy = lambda t, n: (lambda x: x[:n] + ("…" if len(x) > n else ""))(re.sub(r"\n{3,}", "\n\n", store.mask_phone(t or "")).strip())
    q = row.get("body") if ch == "kakao" else f"{row.get('title') or ''}\n{row.get('body') or ''}"
    a = row.get("final_text") or row.get("draft")
    out = [f"{head} — {row.get('customer_masked') or ''} · {CH_LABEL.get(ch, ch)} · {_when(row)}" + (f" · {cat}" if cat else "")]
    one = lambda t, n: (lambda x: x[:n] + ("…" if len(x) > n else ""))(re.sub(r"\s+", " ", store.mask_phone(t or "")).strip())
    ctx = [c for c in ((((row.get("order_json") or {}).get("kakao") or {}).get("context")) or [])
           if (c.get("text") or "").strip() and "관리자센터에서 확인할 수 없어요" not in c["text"]][-6:]
    if ctx:
        out += ["", "🗂 앞 대화"] + [f"• {'고객' if c.get('who') == '고객' else '우리'}({c.get('at', '')}): {one(_GREETING_RX.sub('', c['text'].strip()), 120)}" for c in ctx]
    a = re.sub(r"\n{3,}", "\n\n", (a or "").strip())
    a = a[:1800] + ("…" if len(a) > 1800 else "")
    out += ["", "🙋 고객이 보낸 말", tidy(q, 1200) or "(내용 없음)", "", "↩️ 우리가 보낸 답장", "───────────", a or "(내용 없음)", "───────────"]
    return "\n".join(out)


PHOTO_TG_MAX_BYTES = 10 * 1024 * 1024


def _send_card_photos(con, tg, row, mid):
    try:
        folder = os.path.join(config.PHOTO_DIR, re.sub(r"[^0-9A-Za-z_-]", "_", row["id"]))
        if not os.path.isdir(folder) and row["id"].count(":") == 2:
            pre = re.sub(r"[^0-9A-Za-z_-]", "_", row["id"].rsplit(":", 1)[0]) + "_"
            cands = sorted((os.path.join(config.PHOTO_DIR, d) for d in os.listdir(config.PHOTO_DIR) if d.startswith(pre)), key=os.path.getmtime)
            folder = cands[-1] if cands else folder
        if not os.path.isdir(folder):
            return 0
        files = sorted(f for f in os.listdir(folder) if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp")))
        files = files[:getattr(config, "PHOTO_MAX_PER_INQUIRY", 4)]
        n, skipped = 0, []
        for i, f in enumerate(files, 1):
            p = os.path.join(folder, f)
            if os.path.getsize(p) > PHOTO_TG_MAX_BYTES:
                skipped.append(f)
                continue
            tg.send_photo(p, caption=f"📷 고객 사진 {i}/{len(files)}", reply_to=mid)
            n += 1
            if not tg.dry:
                time.sleep(1.1)
        if skipped:
            tg.send(f"📷 고객 사진 {len(skipped)}장은 10MB가 넘어 못 붙였어요: {', '.join(skipped)}", reply_to=mid, convo=True)
        store.log(con, "card_photo", row["id"], n=n, skipped=len(skipped))
        return n
    except Exception as e:
        store.log(con, "card_photo_error", row["id"], err=str(e)[:150])
        return 0


WHO = {"staff": "담당자", "owner": "운영자", "담당자": "담당자", "운영자": "운영자"}
_BY = None
AUTO_BY = "봇 자동"
REFUND_WORD_RX = re.compile(r"환불|결제\s*취소|주문\s*취소|반품")
SENT_BLOCK_RX = re.compile(r"✍️ 보낼 답장[^\n]*\n───────────\n.*?\n───────────", re.S)


def _who(by=None):
    b = by or _BY or (os.environ.get("CS_ACT_BY") if _VIA_CLI else None)
    if not b:
        return "CS 담당(AI)" if _VIA_CLI else "담당자"
    return WHO.get(b, b)


def owner_reason(row):
    return None if getattr(config, "CS_APPROVER", "운영자") == "담당자" else attention_reason(row)


def attention_reason(row):
    risk = set(row.get("risk") or [])
    if "complaint" in risk:
        return "화난 고객(불만)"
    draft = row.get("final_text") or row.get("draft") or ""
    if "money" in risk and REFUND_WORD_RX.search(f"{row.get('title') or ''} {row.get('body') or ''} {draft}"):
        amts = [int(a.replace(",", "")) for a in AMOUNT_RX.findall(draft)]
        if not amts:
            for o in (row.get("order_json") or {}).get("orders") or []:
                p = str(o.get("payment_amount") or o.get("actual_payment_amount") or "").split(".")[0]
                if p.isdigit():
                    amts.append(int(p))
        big = max(amts) if amts else 0
        if big >= getattr(config, "OWNER_REFUND_MIN", 100000):
            return f"큰 환불({big:,}원)"
    return None


def _pending_line(row):
    r = owner_reason(row)
    if r:
        return f"🙋 운영자 확인 필요 — {r}"
    a = attention_reason(row)
    return "⏳ 대기 · 담당자" + (f" — {a}" if a else "")


def _state_line(icon, label, who, what):
    return f"{icon} {label} · {who} · {time.strftime('%m/%d %H:%M')}" + (f" — {what}" if what else "")


def _btn_dump(b):
    return {"g": bool(b and isinstance(b[0], list)), "b": b or []}


def _btn_load(d):
    if not d or not d.get("b"):
        return None
    return [[tuple(x) for x in g] for g in d["b"]] if d.get("g") else [tuple(x) for x in d["b"]]


def _drop_btn(buttons, action):
    """버튼 목록에서 한 동작(take 등)만 뺀다."""
    if not buttons:
        return buttons
    if isinstance(buttons[0], list):
        return [[b for b in g if not str(b[1]).startswith(action + "|")] for g in buttons]
    return [b for b in buttons if not str(b[1]).startswith(action + "|")]


def remember_card(con, iid, mid, base, buttons):
    store.kv_set(con, f"card_base:{iid}", base)
    store.kv_set(con, f"card_btn:{iid}", _btn_dump(buttons))


def mark_card(con, tg, row, icon, label, what="", by=None, buttons="keep", done=True, sent_text=None, pressed=None, final=None):
    """카드 맨 윗줄을 상태로 고친다. done=True 면 '할 일' 줄을 빼고 보낸 답장을 보여 준다."""
    try:
        iid = row["id"]
        mid = str(row.get("tg_message_id") or "")
        if not (mid.isdigit() or (mid.startswith("L") and mid[1:].isdigit())):
            return False
        who = _who(by)
        if pressed and str(pressed) != mid and str(pressed).isdigit():
            try:
                tg.edit_card(pressed, f"{icon} {label} · {who} — 위 카드에 표시했어요", buttons=None)
            except Exception:
                tg.strip_buttons(pressed)
        base = store.kv_get(con, f"card_base:{iid}") or _card_body(row)
        if done:
            base = "\n".join(l for l in base.split("\n") if not l.startswith(("👉 할 일", "⚠️")))
            if sent_text:
                base = SENT_BLOCK_RX.sub(lambda m: "📤 보낸 답장\n───────────\n" + sent_text.strip()[:2500] + "\n───────────", base, count=1)
        if buttons == "keep":
            buttons = _btn_load(store.kv_get(con, f"card_btn:{iid}"))
            if buttons is None and not done:
                return False
            buttons = buttons or buttons_for(row)
        tg.edit_card(mid, _state_line(icon, label, who, what) + "\n" + base, buttons=buttons)
        store.kv_set(con, f"card_state:{iid}", {"icon": icon, "label": label, "by": who, "what": what, "at": store.now(), "done": done if final is None else final})
        store.log(con, "card_state", iid, icon=icon, label=label, by=who, what=(what or "")[:80])
        return True
    except Exception as e:
        try:
            store.log(con, "card_state_error", row.get("id"), err=str(e)[:150])
        except Exception:
            pass
        return False


def _owner_ping(con, row, reason):
    k = f"owner_ping:{row['id']}"
    if store.kv_get(con, k):
        return
    try:
        sys.path.insert(0, os.path.expanduser("~/bin"))
        import tgroom
        q = re.sub(r"\s+", " ", store.mask_phone(row.get("body") or row.get("title") or "")).strip()
        q = q[:60] + ("…" if len(q) > 60 else "")
        tgroom.send("decide", f"🙋 CS {config.BRAND_NAME} · {reason} · {CH_LABEL.get(row['channel'], row['channel'])} — “{q}” → CS방 카드에서 처리")
        store.kv_set(con, k, store.now())
    except Exception as e:
        store.log(con, "owner_ping_error", row["id"], err=str(e)[:150])


def _prev_card(con, row):
    """같은 고객의 앞 카드(7일): 카톡 = 같은 방, 그 밖 = 같은 채널·같은 주문번호. 새 카드를 그 카드의 답글(스레드)로 단다."""
    try:
        since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 7 * 86400))
        if row["channel"] == "kakao":
            room = row["ext_id"].split(":")[0]
            cands = con.execute("SELECT id, tg_message_id, status FROM inquiries WHERE channel='kakao' AND id<>? AND ext_id LIKE ? "
                                "AND tg_message_id GLOB '[0-9]*' AND COALESCE(updated_at, created_at) >= ? ORDER BY COALESCE(updated_at, created_at) DESC LIMIT 1",
                                (row["id"], room + ":%", since)).fetchall()
        elif row.get("order_no"):
            cands = con.execute("SELECT id, tg_message_id, status FROM inquiries WHERE channel=? AND id<>? AND order_no=? "
                                "AND tg_message_id GLOB '[0-9]*' AND COALESCE(updated_at, created_at) >= ? ORDER BY COALESCE(updated_at, created_at) DESC LIMIT 1",
                                (row["channel"], row["id"], row["order_no"], since)).fetchall()
        else:
            return None
        return dict(cands[0]) if cands else None
    except Exception:
        return None


def _auto_card(con, tg, r, line, body, buttons, silent=True):
    mid = tg.send(line + "\n" + body, buttons=buttons, silent=silent,
                  log=("main" if getattr(config, "AUTO_NOTE_MAIN", False) else True), reply_to=(_prev_card(con, r) or {}).get("tg_message_id"))
    store.kv_set(con, f"auto_note:{mid}", r["id"])
    if not str(mid).startswith("dry:"):
        store.update(con, r["id"], tg_message_id=mid)
        remember_card(con, r["id"], mid, body, buttons)
    return mid


def sweep_closed_cards(con, tg, days=7):
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
    for r in con.execute("SELECT id FROM inquiries WHERE status='skipped' AND tg_message_id GLOB '[0-9]*' AND COALESCE(updated_at, created_at) >= ?", (since,)).fetchall():
        iid = r[0]
        if (store.kv_get(con, f"card_state:{iid}") or {}).get("done") or store.kv_get(con, f"card_swept:{iid}") \
                or store.kv_get(con, f"card_base:{iid}") is None:
            continue
        row = store.get(con, iid)
        sup = con.execute("SELECT 1 FROM events WHERE inquiry_id=? AND kind='superseded' LIMIT 1", (iid,)).fetchone()
        ok = mark_card(con, tg, row, *(("↪️", "넘어감", "고객이 이어서 말함 → 같은 방의 새 카드에서 처리") if sup
                                       else ("✅", "처리 끝", "채널에서 직접 답한 것 확인")), by=(AUTO_BY if sup else "직접(채널)"), buttons=None)
        store.kv_set(con, f"card_swept:{iid}", store.now() if ok else "skip")


def send_cards(con, tg=None, verbose=True, test_ids=None, limit=None):
    """카드 발송. 우선순위: 자사몰·네이버페이 초안 → 카카오 알림 → (남는 칸에) 테스트 카드. 회차당 limit장까지."""
    tg = tg or make_tg()
    limit = limit or config.TG_MAX_CARDS_PER_CYCLE
    wms_cache = {}

    q = store.by_status(con, "drafted") + [r for r in store.by_status(con, "error", channel="kakao") if not r.get("draft")]
    if not tg.dry:
        q += [r for r in store.by_status(con, "carded") if str(r.get("tg_message_id") or "").startswith("dry:")]
    q.sort(key=lambda r: (r["channel"] == "kakao", r.get("created_at") or ""))
    test_rows = [t for t in (store.get(con, i) for i in (test_ids or [])) if t and t.get("draft")]
    n, left = 0, 0
    for r in q + test_rows:
        if n >= limit:
            left += 1
            continue
        is_test = r in test_rows and r["status"] not in ("drafted", "new")
        text = card_text(r)
        if is_test:
            text = "🧪 연습용 카드 (이미 답한 문의라 보내지 않아요)\n" + text
        name = f"{time.strftime('%Y%m%d_%H%M%S')}_{r['channel']}_{re.sub(r'[^0-9A-Za-z_-]', '_', r['ext_id'])[:40]}.txt"
        if not is_test and r["status"] == "drafted" and not tg.dry:
            try:
                auto_exchange(con, tg, r)
            except Exception as e:
                store.log(con, "early_exchange_error", r["id"], err=str(e)[:200])
        if not is_test and auto_eligible(r) and kakao_send_at(r):
            at = kakao_send_at(r)
            store.update(con, r["id"], status="scheduled", final_text=r["draft"])
            store.kv_set(con, f"kakao_sched:{r['id']}", {"at": at, "mid": None})
            store.log(con, "kakao_scheduled", r["id"], at=at, auto=True)
            _auto_card(con, tg, r, _state_line("⏰", "자동 예약", AUTO_BY, f"{_at_kr(at)}에 보냄(운영시간 밖)"),
                       _auto_note(r, "🤖 봇이 답장 써서 예약"), None)
            n += 1
            continue
        if not is_test and auto_eligible(r):
            try:
                res = _post(r, r["draft"])
                store.update(con, r["id"], status="sent", final_text=r["draft"])
                store.log(con, "auto_sent", r["id"], res=res)
                bb_ex = r.get("category") == "C07" and not getattr(config, "BRAND_A_OPS_ENABLED", True)
                head = '🤖 봇이 바로 답함' + ('\n📦 담당자 할 일: 교환 출고·택배 회수 직접 처리(브랜드B는 처리 자동화 없음)' if bb_ex else '')
                line = (_state_line("⏳", "답장은 자동 발송 · 처리 남음", AUTO_BY, "교환 출고·회수 직접") if bb_ex
                        else _state_line("✅", "처리 끝", AUTO_BY, f"{CH_LABEL.get(r['channel'], r['channel'])} 답장 보냄"))
                _auto_card(con, tg, r, line, _auto_note(r, head), follow_buttons(r), silent=not bb_ex)
                n += 1
                continue
            except Exception as e:
                store.log(con, "auto_send_error", r["id"], err=str(e)[:200])
                if "STALE_NEW_MESSAGES" in str(e) and getattr(config, "STALE_WAIT_CYCLES", 0):


                    k = f"stale_wait:{r['id']}"
                    st = (store.kv_get(con, k, 0) or 0) + 1
                    store.kv_set(con, k, st)
                    if st <= config.STALE_WAIT_CYCLES:
                        store.log(con, "auto_send_stale_wait", r["id"], n=st)
                        continue
        btns = None if is_test else _card_buttons(r, wms_cache)
        prev = None if is_test else _prev_card(con, r)
        reason = None if is_test else owner_reason(r)
        try:
            mid = tg.send(_pending_line(r) + "\n" + text, buttons=btns, name=name, convo=True,
                          reply_to=(prev or {}).get("tg_message_id"))
        except Exception as e:
            store.log(con, "card_error", r["id"], err=str(e)[:150])
            continue
        if not tg.dry:
            time.sleep(1.1)
        if not is_test:
            store.update(con, r["id"], status="carded", tg_message_id=mid)
            remember_card(con, r["id"], mid, text, btns)
            if reason:
                _owner_ping(con, r, reason)
            if prev and prev.get("status") == "skipped":
                po = store.get(con, prev["id"])
                if po and con.execute("SELECT 1 FROM events WHERE inquiry_id=? AND kind='superseded' LIMIT 1", (prev["id"],)).fetchone() \
                        and not (store.kv_get(con, f"card_state:{prev['id']}") or {}).get("done"):
                    mark_card(con, tg, po, "↪️", "넘어감", "고객이 이어서 말함 → 아래 새 카드에서 처리", by=AUTO_BY, buttons=None)
        store.log(con, "carded", r["id"], dry=tg.dry, test=is_test)
        if not is_test:
            _send_card_photos(con, tg, r, mid)
        n += 1
    if not tg.dry and not test_ids:
        try:
            sweep_closed_cards(con, tg)
        except Exception as e:
            store.log(con, "card_sweep_error", None, err=str(e)[:150])
    if left:
        store.log(con, "cards_deferred", None, n=left)
    if verbose:
        print(f"[tg] 카드 {n}건 ({'dry → outbox' if tg.dry else 'telegram'})" + (f", 한도 초과로 다음 회차 {left}건" if left else ""))
    return n


SYSTEM_KEY_RX = re.compile(r"(up:|cafe24_token|window|login:|notab:|np_merchant|frozen:|np_claims_crash|c24_orders_crash|relogin_)")
AUTOFIX_KEY_RX = re.compile(r"(up:|cafe24_token|login:|notab:|np_merchant|frozen:|np_claims_crash|c24_orders_crash|relogin_|coupang_cs_center)")


def notify(con, key, text, tg=None, min_gap=None):
    """운영 알림(로그인 필요·탭 없음·창 경고 등). 같은 key는 min_gap초 안에 다시 보내지 않는다."""
    if AUTOFIX_KEY_RX.match(key) and not os.environ.get("CS_AUTOFIX_OFF"):
        try:
            import cs_autofix
            acct = cs_autofix.brand_acct()
            if key.startswith("up:"):
                cs_autofix.recover(acct, key[3:], text)
            else:
                cs_autofix.report(acct, key, text)
            store.kv_set(con, f"alert:{key}", time.time())
            store.log(con, "alert", None, key=key, room="autofix")
            return True
        except Exception as e:
            store.log(con, "alert_room_error", None, key=key, err=("autofix " + str(e))[:150])
    min_gap = config.ALERT_MIN_GAP_SEC if min_gap is None else min_gap
    last = store.kv_get(con, f"alert:{key}", 0)
    if time.time() - last < min_gap:
        return False
    if SYSTEM_KEY_RX.match(key):
        try:
            sys.path.insert(0, os.path.expanduser("~/bin"))
            import tgroom
            brand_name = "🟠 브랜드B" if getattr(config, "CS_BRAND", "brand_a") == "brand_b" else "🔵 브랜드A"
            tgroom.send("system", f"{brand_name} CS봇\n" + text)
            store.kv_set(con, f"alert:{key}", time.time())
            store.log(con, "alert", None, key=key, room="system")
            return True
        except Exception as e:
            store.log(con, "alert_room_error", None, key=key, err=str(e)[:150])
    tg = tg or make_tg()
    tg.send("🔔 CS봇 알림\n" + text, name=f"{time.strftime('%Y%m%d_%H%M%S')}_alert_{re.sub(r'[^0-9A-Za-z_-]', '_', key)}.txt")
    store.kv_set(con, f"alert:{key}", time.time())
    store.log(con, "alert", None, key=key, dry=tg.dry)
    return True


LATE_REPLY_SEC = 2 * 3600
LATE_RX = re.compile(r"늦어|늦게|늦은")


def late_apology(row, text):
    """보내는 순간 기준으로 늦은 답장이면 인사 다음 줄에 사과 한 줄을 넣는다(이미 있으면 그대로)."""
    try:
        t0 = dt.datetime.strptime((row.get("created_at") or "")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text
    last = (((row.get("order_json") or {}).get("kakao") or {}).get("last_at") or "")
    m = re.match(r"(\d{2})-(\d{2}) (\d{2}):(\d{2})$", last)
    if m:
        t1 = dt.datetime(t0.year, *map(int, m.groups()))
        t0 = t1 if t1 >= t0 else dt.datetime(t0.year + 1, *map(int, m.groups()))
    if (dt.datetime.now() - t0).total_seconds() < LATE_REPLY_SEC or (LATE_RX.search(text) and "죄송" in text):
        return text
    lines = text.split("\n")
    i = next((k + 1 for k, ln in enumerate(lines[:2]) if "안녕하세요" in ln), 0)
    return "\n".join(lines[:i] + ["답변이 늦어 죄송합니다."] + lines[i:])


class SendBlocked(Exception):
    def __init__(self, reasons):
        self.reasons = list(reasons)
        super().__init__("관문: " + ", ".join(self.reasons))


GATE_LABEL = {"done": "'~해 드렸어요/해 두었어요/요청해 두었어요' 같은 완료 문장이 있는데 봇 처리 기록(24시간)이 없어요",
              "promise": "'접수·발송해 드릴게요' 약속이 있는데 진행 중인 처리(창고 준비·예약·등록)가 없어요"}
_VIA_CLI = False


def _owner_typed(con, row, text):
    try:
        con = con or store.connect()
        t = store.kv_get(con, f"owner_text:{row.get('id')}")
    except Exception:
        return False
    return bool(t) and (t or "").strip() == (text or "").strip()


def send_gate(row, text, con=None):
    """고객에게 나가는 모든 글의 관문. 반환 = 걸린 이유 목록(빈 목록 = 통과)."""
    reasons = []
    if not _done_claim_backed(row, text):
        reasons.append("done")
    if not _promise_backed(row, text):
        reasons.append("promise")
    if reasons and _owner_typed(con, row, text):
        try:
            store.log(con or store.connect(), "gate_owner_override", row.get("id"), reasons=reasons)
        except Exception:
            pass
        return []
    return reasons


def _gate_warn(row, text, con=None):
    r = send_gate(row, text, con)
    return ("\n⚠️ " + " / ".join(GATE_LABEL.get(x, x) for x in r) + " — 처리했는지 보고 누르세요") if r else ""


def _gate_msg(reasons):
    return ("⛔ 안 보냈어요 — " + " / ".join(GATE_LABEL.get(r, r) for r in reasons) +
            "\n👉 처리를 먼저 하거나, [고쳐서 보내기]에 '그대로: 보낼 글'로 직접 써 주시면 그 글은 보내요.")


def _post(row, text, owner_ok=False):
    reasons = send_gate(row, text)
    if reasons and not owner_ok:
        raise SendBlocked(reasons)
    if reasons:
        try:
            store.log(store.connect(), "gate_owner_override", row.get("id"), reasons=reasons, by="button")
        except Exception:
            pass
    text = late_apology(row, text)
    if row["channel"] == "cafe24":
        import post_cafe24
        return post_cafe24.post(row, dry_run=False, text=text)
    if row["channel"] == "naverpay":
        import post_naverpay
        return post_naverpay.post(row, dry_run=False, text=text)
    if row["channel"] == "kakao":
        import post_kakao
        return post_kakao.post(row, dry_run=False, text=text)
    if row["channel"] == "coupang":
        import post_coupang
        return post_coupang.post(row, dry_run=False, text=text)
    if row["channel"] == "esm":
        import post_esm
        return post_esm.post(row, dry_run=False, text=text)
    if row["channel"] == "smartstore":
        import post_smartstore
        return post_smartstore.post(row, dry_run=False, text=text)
    if row["channel"] == "coupang2":
        import post_coupang2
        return post_coupang2.post(row, dry_run=False, text=text)
    raise ValueError("발송 채널 아님")


def _action(con, tg, fn, cb_id=None, quiet=False):
    """v3: 창고 처리(actions.py) — 오류가 나도 폴러가 죽지 않게."""
    try:
        import actions
        return fn(actions)
    except Exception as e:
        store.log(con, "action_crash", None, etype=type(e).__name__, msg=str(e)[:150])
        try:
            import traceback
            with open(os.path.join(config.LOG_DIR, "actions_errors.log"), "a", encoding="utf-8") as f:
                f.write(f"\n# {store.now()} tg\n{traceback.format_exc()}")
            if not quiet:
                tg.answer_cb(cb_id, "오류가 났어요")
                tg.send("❌ 창고 처리 버튼에서 오류가 났어요. 잠시 뒤 다시 눌러 주세요(이미 등록한 건은 두 번 등록되지 않아요).",
                        name=f"{time.strftime('%Y%m%d_%H%M%S')}_action_crash.txt")
        except Exception:
            pass
        return "error"


def _confirm(tg, row, iid, text, head, lint=None):
    warn = (("\n⚠️ 자동검사: " + ", ".join(lint)) if lint else "") + _gate_warn(row, text)
    return tg.send(head + warn + "\n───────────\n" + (text or ""),
                   buttons=[("✅ 이대로 보내기", f"final|{iid}"), ("✏️ 또 고치기", f"edit|{iid}"), ("취소", f"cancel|{iid}")],
                   name=f"{time.strftime('%Y%m%d_%H%M%S')}_confirm_{re.sub(r'[^0-9A-Za-z_-]', '_', row['ext_id'])[:40]}.txt", convo=True,
                   reply_to=row.get("tg_message_id"))


def _confirm_follow(tg, row, iid, text, head):
    return tg.send(head + _gate_warn(row, text) + "\n───────────\n" + (text or ""),
                   buttons=[("✅ 이대로 보내기", f"fsend|{iid}"), ("✏️ 또 고치기", f"edit|{iid}"), ("취소", f"cancel|{iid}")],
                   name=f"{time.strftime('%Y%m%d_%H%M%S')}_followconfirm_{re.sub(r'[^0-9A-Za-z_-]', '_', row['ext_id'])[:40]}.txt", convo=True,
                   reply_to=row.get("tg_message_id"))


def _followup(con, tg, action, row, iid, text, mid, cb_id):
    if row["channel"] != "kakao":
        tg.send("이 채널은 이미 답한 문의에 후속 답장을 봇이 못 보내요(카톡만 돼요). 채널 화면에서 직접 보내 주세요.", reply_to=mid)
        return "follow_unsupported"
    if action == "edit":
        pm = tg.send(EDIT_PROMPT, reply_to=mid, force_reply=True)
        store.kv_set(con, f"edit_prompt:{pm}", iid)
        tg.answer_cb(cb_id, "어떻게 고칠지 '답장'으로 말해 주세요")
        return pm
    if action == "cancel":
        store.kv_set(con, f"followup:{iid}", None)
        tg.answer_cb(cb_id, "취소했어요")
        tg.clear_buttons(mid, "취소했어요")
        return "cancelled"
    if action == "reply":
        if not store.kv_get(con, f"followup:{iid}"):
            store.kv_set(con, f"sent_text:{iid}", row.get("final_text") or row.get("draft"))
        store.kv_set(con, f"followup:{iid}", True)
        if DIRECT_RX.match(text or ""):
            t = DIRECT_RX.sub("", text, count=1)
            store.kv_set(con, f"followup_text:{iid}", t)
            store.kv_set(con, f"owner_text:{iid}", None if _VIA_CLI else t)
            _confirm_follow(tg, row, iid, t, "✏️ 이 내용으로 고객에게 한 번 더 보낼까요?")
            return "follow_edited"
        store.kv_set(con, f"rewrite_req:{iid}", "[이미 보낸 답장 뒤에 이어서 보낼 후속 메시지를 쓴다. 인사·앞 내용 반복 없이 짧게]\n" + (text or ""))
        store.log(con, "followup_requested", iid, chars=len(text or ""))
        tg.send("✍️ 말씀대로 후속 답장을 쓰고 있어요. 1~2분 뒤에 확인 메시지 보내드릴게요.", convo=True)
        if not isinstance(tg, DryTG):
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "rewrite", iid], cwd=os.path.dirname(os.path.abspath(__file__)),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return "follow_rewriting"
    if action == "fsend":
        t = store.kv_get(con, f"followup_text:{iid}")
        if not t:
            tg.answer_cb(cb_id, "보낼 내용이 없어요")
            return "empty"
        reasons = send_gate(row, t, con)
        if reasons and not _VIA_CLI:
            store.log(con, "gate_owner_override", iid, reasons=reasons, by="button_fsend")
        if reasons and _VIA_CLI:
            store.log(con, "blocked_gate", iid, action="fsend", reasons=reasons, cli=_VIA_CLI)
            tg.answer_cb(cb_id, "안 보냈어요: 처리 기록 없는 완료·약속 문장")
            tg.send(_gate_msg(reasons), reply_to=mid, buttons=[("✏️ 고쳐서 보내기", f"edit|{iid}")])
            return "blocked"
        try:
            import post_kakao
            r2 = dict(row)
            r2["ext_id"] = row["ext_id"].split(":")[0]
            res = post_kakao.post(r2, dry_run=False, text=t)
            store.log(con, "followup_sent", iid, res=res)
            store.kv_set(con, f"followup:{iid}", None)
            st = store.kv_get(con, f"sent_text:{iid}")
            if st:
                store.update(con, iid, final_text=st)
            tg.answer_cb(cb_id, "보냈어요")
            short = re.sub(r"\s+", " ", t).strip()
            if not mark_card(con, tg, store.get(con, iid) or row, "✅", "처리 끝", "후속 답장도 보냄: " + short[:60] + ("…" if len(short) > 60 else ""),
                             buttons=follow_buttons(row), sent_text=st or row.get("final_text"), pressed=mid):
                tg.clear_buttons(mid, "✅ 고객에게 후속 답장을 보냈어요", buttons=follow_buttons(row))
            return "follow_sent"
        except Exception as e:
            store.log(con, "followup_error", iid, err=str(e)[:200])
            tg.clear_buttons(mid, _fail_text(e))
            return "error"


def rewrite_job(con, tg, iid):
    """별도 프로세스: 저장된 수정 지시로 다시 쓰고 확인 메시지를 보낸다."""
    row = store.get(con, iid)
    ins = store.kv_get(con, f"rewrite_req:{iid}")
    if not row or not ins:
        return "missing"
    import draft
    try:
        res = draft.rewrite(con, iid, ins)
    except Exception as e:
        res = {"ok": False, "err": type(e).__name__}
    if not res.get("ok"):
        tg.send("⚠️ 다시 쓰기가 안 됐어요.\n👉 운영자 할 일: [고쳐서 보내기]를 한 번 더 누르거나, 답장 맨 앞에 '그대로:'를 붙여 직접 써 주세요.",
                buttons=[("✏️ 고쳐서 보내기", f"edit|{iid}")])
        return "fail"
    if store.kv_get(con, f"followup:{iid}"):
        store.kv_set(con, f"followup_text:{iid}", res["draft"])
        _confirm_follow(tg, row, iid, res["draft"], "✍️ 후속 답장을 이렇게 썼어요. 고객에게 보낼까요?")
        return "ok"
    head = "✍️ 말씀대로 다시 썼어요. 이대로 보낼까요?"
    if res.get("conflicts"):
        head += "\n📌 원래 답변 규칙과 다른 점(오늘 저녁에 규칙으로 넣을지 여쭤볼게요):\n· " + "\n· ".join(res["conflicts"])
    _confirm(tg, row, iid, res["draft"], head, res.get("lint"))
    return "ok"


def _is_bizday(d):
    """평일이고 공휴일이 아니면 True."""
    try:
        import actions
        return actions.wms.is_business_day(d)
    except Exception:
        return d.weekday() < 5


def kakao_send_at(row, now=None):
    """카카오 답장을 지금 못 보내면 보낼 시각(ISO), 지금 보내도 되면 None."""
    if row.get("channel") != "kakao":
        return None
    now = now or dt.datetime.now()
    a, b = getattr(config, "KAKAO_SEND_HOURS", ("09:00", "18:00"))
    hm = now.strftime("%H:%M")
    if _is_bizday(now.date()) and a <= hm < b:
        return None
    d = now.date() if hm < a else now.date() + dt.timedelta(days=1)
    for _ in range(30):
        if _is_bizday(d):
            break
        d += dt.timedelta(days=1)
    h, m = map(int, a.split(":"))
    return dt.datetime.combine(d, dt.time(h, m)).isoformat(timespec="minutes")


def _at_kr(at):
    t = dt.datetime.fromisoformat(at)
    day = "오늘" if t.date() == dt.date.today() else "내일" if t.date() == dt.date.today() + dt.timedelta(days=1) else \
        f"{t.month}/{t.day}({'월화수목금토일'[t.weekday()]})"
    return f"{day} 오전 {t.hour}시" + (f" {t.minute}분" if t.minute else "")


def send_scheduled(con, tg, now=None):
    """밤에 승인된 카카오 답장을 시각이 되면 보낸다(폴러가 1분마다). 고객 새 메시지·직접 답변으로 상태가 바뀐 건 건너뛴다."""
    now = now or dt.datetime.now()
    n = 0
    for row in store.by_status(con, "scheduled", channel="kakao"):
        sc = store.kv_get(con, f"kakao_sched:{row['id']}", None) or {}
        if not sc.get("at") or now < dt.datetime.fromisoformat(sc["at"]):
            continue
        if kakao_send_at(row, now):
            continue
        mid = sc.get("mid") or row.get("tg_message_id")
        try:
            res = _post(row, row["final_text"], owner_ok=bool(sc.get("owner_ok")))
            store.update(con, row["id"], status="sent")
            store.log(con, "sent", row["id"], res=res, scheduled=sc["at"], by=sc.get("by") or AUTO_BY)
            if not mark_card(con, tg, row, "✅", "처리 끝", "예약한 카톡 답장 보냄", by=sc.get("by") or AUTO_BY,
                             buttons=follow_buttons(row), sent_text=row["final_text"]):
                tg.send(f"✅ 예약한 카카오 답장을 보냈어요 — {row.get('customer_masked') or ''}\n{_qa(row, row['final_text'])}", reply_to=mid, log=True)
        except SendBlocked as e:
            store.update(con, row["id"], status="carded")
            store.log(con, "blocked_gate", row["id"], action="scheduled", reasons=e.reasons)
            tg.send(_gate_msg(e.reasons), reply_to=mid, buttons=[("✏️ 고쳐서 보내기", f"edit|{row['id']}")])
        except Exception as e:
            store.update(con, row["id"], status="error")
            store.log(con, "send_error", row["id"], err=str(e)[:200], scheduled=sc["at"])
            tg.send(_fail_text(e), reply_to=mid)
        n += 1
    return n

OPS_ACTIONS = ("a", "ar", "rf", "np", "c24o", "sp", "pay")


def handle_action(con, tg, action, iid, text=None, message_id=None, cb_id=None, who=None):
    global _BY
    if who:
        _BY = who
    if action in OPS_ACTIONS and not getattr(config, "BRAND_A_OPS_ENABLED", True) and not (action == "a" and bb_pickup_ok()):
        store.log(con, "ops_action_blocked", None, action=action)
        return
    if action == "ar":
        return _action(con, tg, lambda a: a.handle_reply(con, tg, int(iid), text or ""), cb_id)
    if action == "a":
        return _action(con, tg, lambda a: a.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id), cb_id)
    if action == "rf":
        try:
            import claim_c24
            return claim_c24.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id)
        except Exception as e:
            store.log(con, "claim_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "np":
        try:
            import np_claims
            return np_claims.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id)
        except Exception as e:
            store.log(con, "np_claims_cb_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "kp":
        try:
            import kp_claims
            return kp_claims.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id)
        except Exception as e:
            store.log(con, "kp_claims_cb_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "c24o":
        try:
            import c24_orders
            return c24_orders.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id)
        except Exception as e:
            store.log(con, "c24o_cb_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "rc":
        try:
            import rules_digest
            return rules_digest.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id, who=who)
        except Exception as e:
            store.log(con, "rc_cb_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "cf":
        try:
            import conflict_report
            return conflict_report.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id)
        except Exception as e:
            store.log(con, "conflict_cb_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "lr":
        try:
            import learn
            return learn.handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id)
        except Exception as e:
            store.log(con, "learn_cb_crash", None, etype=type(e).__name__)
            tg.answer_cb(cb_id, "오류가 났어요")
            return "error"
    if action == "sp":
        return _action(con, tg, lambda a: __import__("split_ship").handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id), cb_id)
    if action == "pay":
        return _action(con, tg, lambda a: __import__("pay_watch").handle_callback(con, tg, iid, message_id=message_id, cb_id=cb_id), cb_id)
    row = store.get(con, iid)
    if not row:
        tg.answer_cb(cb_id, "이 문의를 못 찾았어요")
        return "missing"
    mid = message_id or row.get("tg_message_id")
    if action == "more":
        tg.answer_cb(cb_id, "자세히 보여 드릴게요")
        tg.send("🔎 자세히\n" + _card_body_full(row), reply_to=mid,
                name=f"{time.strftime('%Y%m%d_%H%M%S')}_more_{re.sub(r'[^0-9A-Za-z_-]', '_', row['ext_id'])[:40]}.txt")
        return "more"
    if row["status"] == "sent" and action in ("reply", "fsend", "edit", "cancel"):
        return _followup(con, tg, action, row, iid, text, mid, cb_id)
    if row["status"] == "sent":
        tg.answer_cb(cb_id, "이미 보낸 답장이에요")
        if not mark_card(con, tg, row, "✅", "처리 끝", "이미 보낸 답장(버튼 정리)", buttons=follow_buttons(row), pressed=mid):
            tg.clear_buttons(mid, "✅ 이미 고객에게 보낸 답장이에요. 버튼 정리했어요.")
        store.log(con, "card_cleared", iid, why="already_sent")
        return "already_sent"
    if action in ("send", "final") and row["status"] == "skipped":
        sup = con.execute("SELECT detail FROM events WHERE inquiry_id=? AND kind='superseded' ORDER BY seq DESC LIMIT 1", (iid,)).fetchone()
        if sup:
            store.log(con, "blocked_superseded", iid, action=action)
            tg.answer_cb(cb_id, "안 보냈어요: 고객이 새로 말해서 새 카드로 넘어갔어요")
            if not mark_card(con, tg, row, "↪️", "넘어감", "고객이 이어서 말함 → 같은 방의 새 카드에서 처리", buttons=None, pressed=mid):
                tg.clear_buttons(mid, "↪️ 고객이 그 뒤에 새로 말해서 이 카드는 끝났어요. 같은 방의 새 카드로 답해 주세요.")
            return "superseded"
    if action in ("send", "final"):
        if row["channel"] == "kakao" and not (row.get("draft") or row.get("final_text")):
            return "noop"
        out = row.get("final_text") if action == "final" else row.get("draft")
        if not out:
            tg.answer_cb(cb_id, "보낼 답장이 없어요")
            return "empty"
        if re.search(r"\[(확인 필요|결제링크)", out):
            store.log(con, "blocked_placeholder", iid, action=action)
            tg.answer_cb(cb_id, "안 보냈어요: [확인 필요] 표시가 남아 있어요")
            tg.send("⛔ 안 보냈어요. 답장에 [확인 필요] 표시가 남아 있어요.\n고객에게 그대로 나가면 안 되는 부분이에요.\n👉 운영자 할 일: [고쳐서 보내기]를 눌러 그 부분을 채운 답장을 보내 주세요.",
                    reply_to=mid, buttons=[("✏️ 고쳐서 보내기", f"edit|{iid}")])
            return "blocked"
        reasons = send_gate(row, out, con)
        owner_ok = bool(reasons) and not _VIA_CLI
        if reasons and _VIA_CLI:
            store.log(con, "blocked_gate", iid, action=action, reasons=reasons, cli=_VIA_CLI)
            tg.answer_cb(cb_id, "안 보냈어요: 처리 기록 없는 완료·약속 문장")
            tg.send(_gate_msg(reasons), reply_to=mid, buttons=[("✏️ 고쳐서 보내기", f"edit|{iid}")])
            return "blocked"
        if not (config.POST_ENABLED and row["channel"] in getattr(config, "POST_CHANNELS", set())):
            store.update(con, iid, status="approved", final_text=out)
            store.log(con, "approved_locked", iid, action=action)
            tg.answer_cb(cb_id, "저장만 했어요")
            tg.clear_buttons(mid, "📝 저장만 했어요. 이 채널은 아직 봇이 직접 못 보내서 고객에게는 안 나갔어요. 답장을 복사해서 직접 보내 주세요.")
            return "approved"
        at = kakao_send_at(row)
        if at:
            store.update(con, iid, status="scheduled", final_text=out)
            store.kv_set(con, f"kakao_sched:{iid}", {"at": at, "mid": mid, "owner_ok": owner_ok, "by": _who()})
            store.log(con, "kakao_scheduled", iid, at=at, by=_who())
            tg.answer_cb(cb_id, f"{_at_kr(at)}에 보낼게요")
            if not mark_card(con, tg, row, "⏰", "예약", f"{_at_kr(at)}에 보냄(운영시간 밖 · 그 전에 고객이 새로 쓰면 안 보냄)", buttons=None, sent_text=out, pressed=mid, final=False):
                tg.clear_buttons(mid, f"⏰ 운영시간(평일 9~18시)이 아니라 {_at_kr(at)}에 보낼게요. 그 전에 고객이 새로 쓰거나 직접 답하시면 안 보내요.")
            return "scheduled"
        tg.answer_cb(cb_id, "보내는 중이에요")
        tg.strip_buttons(mid)
        try:
            res = _post(row, out, owner_ok=owner_ok)
            store.update(con, iid, status="sent", final_text=out)
            store.log(con, "sent", iid, res=res, by=_who())
            try:
                if not mark_card(con, tg, row, "✅", "처리 끝", f"{CH_LABEL.get(row['channel'], row['channel'])} 답장 보냄",
                                 buttons=follow_buttons(row), sent_text=out, pressed=mid):
                    tg.clear_buttons(mid, "✅ 고객에게 보냈어요", buttons=follow_buttons(row))
            except Exception as te:
                store.log(con, "tg_note_error", iid, err=str(te)[:200])
            if not isinstance(tg, DryTG) and PROMISE_CLAIM.search(out or ""):
                subprocess.Popen([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "promise_watch.py"), "one", iid],
                                 cwd=os.path.dirname(os.path.abspath(__file__)), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            return "sent"
        except SendBlocked as e:
            store.log(con, "blocked_gate", iid, action=action, reasons=e.reasons, cli=_VIA_CLI)
            tg.send(_gate_msg(e.reasons), reply_to=mid, buttons=[("✏️ 고쳐서 보내기", f"edit|{iid}")])
            return "blocked"
        except Exception as e:
            store.update(con, iid, status="error", final_text=out)
            store.log(con, "send_error", iid, err=str(e)[:200])
            if "확인 실패" in str(e):
                v = self_verify(row, out)
                store.log(con, "self_verify", iid, result=v)
                if v == "sent":
                    store.update(con, iid, status="sent")
                    if not mark_card(con, tg, row, "✅", "처리 끝", "답장 보냄(봇이 다시 확인)", buttons=follow_buttons(row), sent_text=out, pressed=mid):
                        tg.clear_buttons(mid, VERIFY_NOTE["sent"])
                    return "sent"
                if v in ("diff", "absent"):
                    if v == "absent":
                        store.update(con, iid, status="carded")
                    tg.clear_buttons(mid, VERIFY_NOTE[v])
                    return "error"
            fm = tg.clear_buttons(mid, _fail_text(e))
            mark_card(con, tg, row, "⚠️", "발송 실패 · 확인 필요", "아래 답글 보기", done=False, buttons=None)
            if fm:
                store.kv_set(con, f"verify_prompt:{fm}", iid)
            return "error"
    if action == "edit":
        pm = tg.send(EDIT_PROMPT, reply_to=mid, force_reply=True,
                     name=f"{time.strftime('%Y%m%d_%H%M%S')}_edit_{re.sub(r'[^0-9A-Za-z_-]', '_', row['ext_id'])[:40]}.txt")
        store.kv_set(con, f"edit_prompt:{pm}", iid)
        store.log(con, "edit_requested", iid, by=_who())
        tg.answer_cb(cb_id, "어떻게 고칠지 '답장'으로 말해 주세요")
        if str(mid) == str(row.get("tg_message_id")):
            mark_card(con, tg, row, "✏️", "고치는 중", "", done=False)
        return pm
    if action == "reply":
        if not DIRECT_RX.match(text or ""):
            store.kv_set(con, f"rewrite_req:{iid}", text)
            store.log(con, "rewrite_requested", iid, chars=len(text or ""))
            tg.send("✍️ 말씀하신 대로 다시 쓰고 있어요. 1~2분 뒤에 확인 메시지 보내드릴게요.",
                    name=f"{time.strftime('%Y%m%d_%H%M%S')}_rewriting_{re.sub(r'[^0-9A-Za-z_-]', '_', row['ext_id'])[:40]}.txt")
            if not isinstance(tg, DryTG):
                subprocess.Popen([sys.executable, os.path.abspath(__file__), "rewrite", iid], cwd=os.path.dirname(os.path.abspath(__file__)),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return "rewriting"
        text = DIRECT_RX.sub("", text, count=1)
        store.update(con, iid, final_text=text)
        store.kv_set(con, f"owner_text:{iid}", None if _VIA_CLI else text)
        store.log(con, "edited", iid, chars=len(text or ""), cli=_VIA_CLI)
        _confirm(tg, row, iid, text, "✏️ 고친 답장이에요. 이대로 보낼까요?")
        return "edited"
    if action == "cancel":
        store.update(con, iid, final_text=None)
        store.log(con, "edit_cancelled", iid)
        tg.answer_cb(cb_id, "취소했어요")
        tg.clear_buttons(message_id or mid, "고치기를 취소했어요. 원래 카드의 버튼을 다시 눌러 주세요.")
        if (store.kv_get(con, f"card_state:{iid}") or {}).get("label") == "고치는 중":
            mark_card(con, tg, row, *(("🙋", "운영자 확인 필요") if owner_reason(row) else ("⏳", "대기")), "고치기 취소", done=False)
        return "cancelled"
    if action == "hold":
        store.update(con, iid, status="held")
        store.log(con, "held", iid)
        tg.answer_cb(cb_id, "보류했어요")
        if not mark_card(con, tg, row, "⏸", "보류(미처리)", "나중에 처리", done=False, buttons=_drop_btn(_btn_load(store.kv_get(con, f"card_btn:{iid}")) or buttons_for(row), "hold"), pressed=mid):
            tg.clear_buttons(mid, "⏸ 보류했어요. 나중에 직접 처리해 주세요.")
        return "held"
    if action == "take":
        store.log(con, "taken", iid, by=_who())
        tg.answer_cb(cb_id, "맡았어요")
        mark_card(con, tg, row, "👤", "맡음(처리 중)", "", done=False, buttons=_drop_btn(_btn_load(store.kv_get(con, f"card_btn:{iid}")) or buttons_for(row), "take"))
        return "taken"
    if action == "done":
        store.update(con, iid, status="skipped")
        store.log(con, "kakao_done", iid)
        tg.answer_cb(cb_id, "처리한 걸로 표시했어요")
        if not mark_card(con, tg, row, "✅", "처리 끝", "채널에서 직접 답함", buttons=None, pressed=mid):
            tg.clear_buttons(mid, "👍 직접 처리한 걸로 표시했어요.")
        return "done"
    return "unknown"


def clear_manual_cards(con, tg, days=2):
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
    rows = con.execute("""SELECT DISTINCT e.inquiry_id FROM events e WHERE e.kind='sent' AND e.t >= ? AND e.detail LIKE '%"manual"%'
                          AND NOT EXISTS (SELECT 1 FROM events c WHERE c.inquiry_id=e.inquiry_id AND c.kind='card_cleared' AND c.t >= e.t)""", (since,)).fetchall()
    for (iid,) in rows:
        row = store.get(con, iid)
        mid = str((row or {}).get("tg_message_id") or "")
        if row and row["status"] == "sent" and mid.isdigit():
            if not mark_card(con, tg, row, "✅", "처리 끝", "봇 밖에서 직접 보냄", by="직접(봇 밖)", buttons=follow_buttons(row), sent_text=row.get("final_text")):
                tg.clear_buttons(mid, "✅ 고객에게 보냈어요 (봇 밖에서 직접 보낸 답장)")
        store.log(con, "card_cleared", iid, why="manual_send")


def poll(con, seconds=None):
    tg = make_tg()
    if tg.dry:
        print("[tg] 키체인에 봇 토큰/chat_id 없음 → dry 모드. poll은 실행하지 않는다.")
        return
    try:
        tg.me_id = tg.api("getMe")["id"]
    except Exception:
        tg.me_id = None
    offset = store.kv_get(con, "tg_offset", 0)
    t_end = time.time() + seconds if seconds else None
    handled = 0
    last_queue = 0
    last_pay = 0
    last_sched = 0
    last_c24o = 0
    print("[tg] polling 시작" + (f" ({seconds}초 뒤 자동 종료)" if seconds else " (Ctrl+C로 종료)"))
    while True:
        if t_end and time.time() >= t_end:
            print(f"[tg] polling 종료 (처리 {handled}건)")
            return handled
        if (getattr(config, "BRAND_A_OPS_ENABLED", True) or bb_pickup_ok()) and time.time() - last_queue > 300:
            last_queue = time.time()
            _action(con, tg, lambda a: a.run_queue(con, tg), quiet=True)
            try:
                import claim_c24
                claim_c24.run_queue(con, tg)
            except Exception as e:
                store.log(con, "claim_queue_error", None, etype=type(e).__name__)
        if time.time() - last_sched > 60:
            last_sched = time.time()
            try:
                send_scheduled(con, tg)
            except Exception as e:
                store.log(con, "kakao_sched_crash", None, etype=type(e).__name__, msg=str(e)[:120])
            try:
                clear_manual_cards(con, tg)
            except Exception as e:
                store.log(con, "clear_cards_error", None, etype=type(e).__name__, msg=str(e)[:120])
        if getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "PAY_WATCH_ENABLED", False) and time.time() - last_pay > getattr(config, "PAY_WATCH_INTERVAL_SEC", 60):
            last_pay = time.time()
            try:
                import pay_watch
                pay_watch.run(con, tg)
                if getattr(config, "NEED_INPUT_NUDGE_ENABLED", False):
                    pay_watch.nudge_need_input(con, tg)
                pay_watch.nudge_unlinked_pay(con, tg)
            except Exception as e:
                if time.time() - store.kv_get(con, "pay_watch_crash_at", 0) > 3600:
                    store.kv_set(con, "pay_watch_crash_at", time.time())
                    store.log(con, "pay_watch_crash", None, etype=type(e).__name__, msg=str(e)[:120])
        if getattr(config, "BRAND_A_OPS_ENABLED", True) and getattr(config, "C24_ORDER_WATCH_ENABLED", False) and time.time() - last_c24o > getattr(config, "C24_ORDER_WATCH_INTERVAL_SEC", 180):
            last_c24o = time.time()
            try:
                import c24_orders
                c24_orders.run(con, tg)
            except Exception as e:
                if time.time() - store.kv_get(con, "c24_orders_crash_at", 0) > 3600:
                    store.kv_set(con, "c24_orders_crash_at", time.time())
                    store.log(con, "c24_orders_crash", None, etype=type(e).__name__, msg=str(e)[:120])
                    try:
                        notify(con, "c24_orders_crash", "자사몰 주문 확인(입금 대기·고객 취소)에 오류가 났어요. 다른 기능은 그대로 돌아가요.\n"
                                                        "운영자 할 일: 오늘은 자사몰 관리자에서 취소 주문을 한 번 봐 주세요", tg=tg, min_gap=3600)
                    except Exception:
                        pass
        wait = config.TG_POLL_TIMEOUT if not t_end else max(1, min(config.TG_POLL_TIMEOUT, int(t_end - time.time())))
        if _SLACK_INBOX:
            wait = min(wait, 4)
            for u in _slack_inbox_take(tg):
                try:
                    _handle_update(con, tg, u)
                    handled += 1
                except Exception as e:
                    store.log(con, "slack_update_error", None, etype=type(e).__name__, msg=str(e)[:150])
        try:
            ups = tg.api("getUpdates", offset=offset, timeout=wait, allowed_updates=["message", "callback_query"])
        except KeyboardInterrupt:
            raise
        except Exception as e:
            store.log(con, "tg_poll_error", None, err=str(e)[:150])
            time.sleep(5)
            continue
        for u in ups:
            offset = u["update_id"] + 1
            try:
                _handle_update(con, tg, u)
                handled += 1
            except Exception as e:
                store.log(con, "tg_update_error", None, etype=type(e).__name__, msg=str(e)[:150])
                try:
                    tg.send(f"⚠️ 버튼·답장을 처리하다 오류가 났어요({type(e).__name__}).\n👉 운영자 할 일: 같은 버튼을 한 번 더 눌러 주세요.")
                except Exception:
                    pass
            store.kv_set(con, "tg_offset", offset)


_SLACK_INBOX = not os.path.exists(os.path.expanduser("~/.config/slack-mirror-off"))


def _slack_inbox_take(tg):
    """~/.local/state/slack/inbox/<봇id>.jsonl 을 통째로 가져와 업데이트 목록으로(가져가면 파일 비움)."""
    try:
        bid = tg.base.rsplit("/bot", 1)[-1].split(":")[0]
        fp = os.path.expanduser("~/.local/state/slack/inbox/%s.jsonl" % bid)
        if not os.path.exists(fp) or os.path.getsize(fp) == 0:
            return []
        work = fp + ".%d" % os.getpid()
        os.replace(fp, work)
        out = [json.loads(l) for l in open(work, encoding="utf-8") if l.strip()]
        os.remove(work)
        return out
    except Exception:
        return []


def _handle_update(con, tg, u):
    global _BY
    if True:
            cb = u.get("callback_query")
            msg = u.get("message")
            _BY = ((cb or msg or {}).get("from") or {}).get("first_name")
            if cb:
                chat = str(((cb.get("message") or {}).get("chat") or {}).get("id"))
                if chat != tg.chat_id and chat != getattr(tg, "log_chat", None):
                    store.log(con, "tg_ignored_foreign", None, chat=chat)
                    return
                action, _, iid = (cb.get("data") or "").partition("|")
                store.log(con, "tg_cb", iid or None, action=action, by=(cb.get("from") or {}).get("first_name"))
                handle_action(con, tg, action, iid, message_id=(cb.get("message") or {}).get("message_id"), cb_id=cb.get("id"), who=(cb.get("from") or {}).get("first_name"))
            elif msg:
                chat = str((msg.get("chat") or {}).get("id"))
                rt = msg.get("reply_to_message") or {}
                if getattr(tg, "log_chat", None) and chat == tg.log_chat:
                    iid = store.kv_get(con, f"auto_note:L{rt.get('message_id')}") if rt else None
                    if iid and msg.get("text"):
                        store.log(con, "tg_reply_instruction", iid, by=(msg.get("from") or {}).get("first_name"), via="logchat")
                        handle_action(con, tg, "reply", iid, text=msg["text"])
                    return
                if chat != tg.chat_id:
                    store.log(con, "tg_ignored_foreign", None, chat=str((msg.get("chat") or {}).get("id")),
                              title=(msg.get("chat") or {}).get("title"))
                    return
                rt = msg.get("reply_to_message") or {}
                if rt and getattr(tg, "me_id", None) and (rt.get("from") or {}).get("id") != tg.me_id:
                    return
                iid = store.kv_get(con, f"edit_prompt:{rt.get('message_id')}") if rt else None
                if iid and msg.get("text"):
                    handle_action(con, tg, "reply", iid, text=msg["text"])
                    return
                aid = store.kv_get(con, f"action_prompt:{rt.get('message_id')}") if rt else None
                if aid and msg.get("text"):
                    _action(con, tg, lambda a: a.handle_reply(con, tg, aid, msg["text"]))
                    return
                txt = msg.get("text") or ""
                vid = store.kv_get(con, f"verify_prompt:{rt.get('message_id')}") if rt else None
                if not vid and rt and VERIFY_RX.search(txt) and len(txt) <= 30:
                    hit = con.execute("SELECT id FROM inquiries WHERE tg_message_id IN (?, ?) AND status='error'", (str(rt.get("message_id")), rt.get("message_id"))).fetchone()
                    vid = hit["id"] if hit else None
                if not vid and not rt and VERIFY_RX.search(txt) and len(txt) <= 30:
                    hit = con.execute("SELECT i.id FROM events e JOIN inquiries i ON i.id=e.inquiry_id WHERE e.kind='send_error' "
                                      "AND e.t >= datetime('now','localtime','-1 hour') AND i.status='error' ORDER BY e.seq DESC LIMIT 1").fetchone()
                    vid = hit["id"] if hit else None
                if vid and txt:
                    store.log(con, "tg_verify_request", vid, by=(msg.get("from") or {}).get("first_name"))
                    verify_and_report(con, tg, vid, reply_to=msg["message_id"])
                    return
                try:
                    import chat
                except ImportError:  # free-form chat module not included in the public release
                    chat = None
                if chat and chat.is_chat_message(con, tg, msg, getattr(tg, "me_id", None)):
                    chat.enqueue(con, tg, msg)
                    return
                if rt and msg.get("text"):
                    mid0 = rt.get("message_id")
                    iid = store.kv_get(con, f"auto_note:{mid0}")
                    if not iid:
                        hit = con.execute("SELECT id FROM inquiries WHERE tg_message_id=?", (str(mid0),)).fetchone() or \
                            con.execute("SELECT id FROM inquiries WHERE tg_message_id=?", (mid0,)).fetchone()
                        iid = hit["id"] if hit else None
                    if iid:
                        store.log(con, "tg_reply_instruction", iid, by=(msg.get("from") or {}).get("first_name"))
                        handle_action(con, tg, "reply", iid, text=msg["text"])


if __name__ == "__main__":
    c = store.connect()
    a = sys.argv[1:]
    if not a:
        print(__doc__)
    elif a[0] == "cards":
        send_cards(c, limit=int(a[a.index("--limit") + 1]) if "--limit" in a else None)
    elif a[0] == "poll":
        secs = int(a[a.index("--seconds") + 1]) if "--seconds" in a else None
        if secs:
            import signal
            signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(SystemExit("[tg] 시간 제한 강제 종료")))
            signal.alarm(secs + 20)
        try:
            poll(c, seconds=secs)
        except KeyboardInterrupt:
            print("\n[tg] 종료")
    elif a[0] == "chat":
        try:
            import chat
            print("[tg chat]", chat.run_job(c, make_tg(), a[1]))
        except ImportError:
            print("[tg chat] chat module not included in this release")
    elif a[0] == "rewrite":
        print("[tg rewrite]", rewrite_job(c, make_tg(), a[1]))
    elif a[0] == "act":
        _VIA_CLI = True
        print("[tg act]", a[1], a[2], "→", handle_action(c, make_tg(), a[1], a[2], text=(" ".join(a[3:]) if len(a) > 3 else None)))
    elif a[0] == "sim":
        tg = DryTG()
        print("[tg sim]", a[2], "→", handle_action(c, tg, a[2], a[1], text=(a[3] if len(a) > 3 else None)))
    else:
        print(__doc__)
