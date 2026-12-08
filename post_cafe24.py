# -*- coding: utf-8 -*-
"""카페24 문의 답글 등록. 기본 dry_run=True — 요청 본문만 만들어 data/dry_run/ 에 저장하고 API를 부르지 않는다."""
import html
import json
import os
import sys
import urllib.request

import collect_cafe24 as c24
import config
import store


def text_to_html(text):
    out = []
    for line in (text or "").split("\n"):
        out.append(f"<p>{html.escape(line)}</p>" if line.strip() else "<p>&nbsp;</p>")
    return "".join(out)


def _api403(e):
    return isinstance(e, c24.ApiError) and str(e).startswith("403")


def _latest_admin_reply():
    try:
        d = c24.api_get(f"boards/{config.CAFE24_BOARD_NO}/articles", {"limit": 30, "offset": 0})
    except c24.ApiError as e:
        if _api403(e):
            return None
        raise
    for a in d.get("articles", []):
        if a.get("reply_depth") and a.get("member_id") == config.CAFE24_REPLY["member_id"]:
            return a
    return None


def _find_article_admin(no):
    import c24_admin_board
    try:
        known = {r[0] for r in store.connect().execute("select ext_id from inquiries where channel=?", ("cafe24",))}
    except Exception:
        known = set()
    arts = c24_admin_board.fetch_articles(known)
    no = int(no)
    parent = next((a for a in arts if a.get("article_no") == no), None)
    if not parent:
        raise ValueError(f"원글 {no}을 관리자 목록 최근 {config.CAFE24_FETCH_LIMIT}개에서 못 찾음")
    return parent, c24.threads(arts).get(no, [])


def _find_article(no, pages=3):
    try:
        return _find_article_api(no, pages)
    except c24.ApiError as e:
        if not _api403(e):
            raise
        return _find_article_admin(no)


def _find_article_api(no, pages=3):
    """단건 GET(boards/{b}/articles/{no})은 404(No API found) → 목록에서 찾는다. (원글, 답글 목록)"""
    no = int(no)
    arts = []
    for k in range(pages + 1):
        page = c24.api_get(f"boards/{config.CAFE24_BOARD_NO}/articles", {"limit": 100, "offset": k * 100}).get("articles", [])
        arts += page
        i = next((j for j, a in enumerate(arts) if a.get("article_no") == no), None)
        if len(page) < 100:
            break
        if i is not None and any(not a.get("reply_depth") for a in arts[i + 1:]):
            break
        if i is None and k + 1 >= pages:
            break
    parent = next((a for a in arts if a.get("article_no") == no), None)
    if not parent:
        raise ValueError(f"원글 {no}을 최근 {pages * 100}개 글에서 못 찾음")
    byno = {a.get("article_no"): a for a in arts}
    kids = [a for a in arts if a.get("reply_depth") and a.get("deleted") != "T" and c24.thread_root(a, byno) == no]
    return parent, kids


class FollowupPublic(ValueError):
    """송장 안내 답글을 비회원의 공개글에 달면 송장번호가 누구에게나 보일 수 있어 등록하지 않는다."""


def build_request(row, text=None, followup=False):
    parent, kids = _find_article(row["ext_id"])
    if parent.get("reply_depth"):
        raise ValueError("원글이 아니라 답글임")
    if not followup and (kids or parent.get("reply_status") == "C"):
        last = max(kids, key=lambda a: int(a.get("article_no") or 0)) if kids else None
        if not (last is not None and not c24.is_admin(last)):
            raise ValueError("이미 답변된 원글 — 중복 답글 방지로 중단")
    secret = parent.get("secret") or "F"
    if followup:
        if secret != "T" and not parent.get("member_id"):
            raise FollowupPublic("비회원 공개글 — 송장번호를 공개 답글로 달 수 없음")
        secret = "T"
    ref = {} if parent.get("_src") == "admin_html" else (_latest_admin_reply() or {})
    req = {
        "writer": config.CAFE24_REPLY["writer"],
        "title": config.CAFE24_REPLY["title"],
        "content": text_to_html(text or row.get("final_text") or row.get("draft")),
        "client_ip": ref.get("client_ip") or "미확인",
        "reply_article_no": int(row["ext_id"]),
        "secret": secret,
        "member_id": config.CAFE24_REPLY["member_id"],
        "reply_mail": config.CAFE24_REPLY["reply_mail"],
        "input_channel": "P",
        "board_category_no": parent.get("board_category_no"),
        "category_no": parent.get("category_no"),
    }
    if parent.get("product_no"):
        req["product_no"] = parent["product_no"]
    return {"shop_no": 1, "requests": [req], "_plain": (text or row.get("final_text") or row.get("draft") or "")}, parent


def post(row, dry_run=True, text=None, followup=False):
    body, parent = build_request(row, text, followup=followup)
    path = os.path.join(config.DRY_DIR, f"cafe24_{row['ext_id']}{'_ship' if followup else ''}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(body, f, ensure_ascii=False, indent=1)
    keys = sorted(body["requests"][0].keys())
    if dry_run or not config.POST_ENABLED or "cafe24" not in getattr(config, "POST_CHANNELS", set()):
        return {"dry_run": True, "keys": keys, "file": path, "parent_reply_status": parent.get("reply_status"),
                "secret": body["requests"][0]["secret"]}

    if parent.get("_src") == "admin_html":
        return _post_admin(row, body, parent)
    req = urllib.request.Request(c24.API + f"boards/{config.CAFE24_BOARD_NO}/articles",
                                 data=json.dumps({k: v for k, v in body.items() if k != "_plain"}).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + c24._token(), "Content-Type": "application/json",
                                          "X-Cafe24-Api-Version": config.CAFE24_API_VERSION})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.loads(r.read())
    arts = res.get("articles") or []
    return {"dry_run": False, "article_no": arts[0].get("article_no") if arts else None}


def _post_admin(row, body, parent):
    import c24_admin_board
    text = (body.get("_plain") or "")
    r = c24_admin_board.post_reply(int(row["ext_id"]), text, secret=body["requests"][0]["secret"],
                                   board_group=parent.get("board_group") or "5")
    try:
        store.log(store.connect(), "cafe24_admin_post", row.get("id"), article_no=r.get("article_no"),
                  status_ajax=r.get("status_ajax"), dialog=r.get("dialog"))
    except Exception:
        pass
    return {"dry_run": False, "article_no": r.get("article_no"), "via": "admin_html"}


if __name__ == "__main__":
    con = store.connect()
    iid = sys.argv[1] if len(sys.argv) > 1 else None
    rows = [store.get(con, iid)] if iid else [r for r in store.by_status(con, "drafted", "carded", "approved", channel="cafe24")]
    for r in rows[:3]:
        res = post(r, dry_run=True)
        store.log(con, "post_dry_run", r["id"], keys=res["keys"])
        print("[post_cafe24 dry_run]", r["id"], "keys=", res["keys"], "secret=", res["secret"],
              "parent_reply_status=", res["parent_reply_status"])
