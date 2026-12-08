# -*- coding: utf-8 -*-
"""SQLite 저장소 (data/cs.db). 고객 원문은 여기에만 저장하고 콘솔에는 찍지 않는다."""
import json
import re
import sqlite3
import time

import config

STATUSES = ("new", "drafted", "carded", "approved", "scheduled", "sent", "held", "skipped", "error")
JSON_COLS = ("order_json", "risk", "owner_actions", "unknowns", "lint")

SCHEMA = """
CREATE TABLE IF NOT EXISTS inquiries (
  id TEXT PRIMARY KEY,            -- channel:ext_id
  channel TEXT NOT NULL,
  ext_id TEXT NOT NULL,
  created_at TEXT,
  title TEXT,
  body TEXT,
  customer_masked TEXT,
  order_no TEXT,
  order_json TEXT,
  status TEXT NOT NULL DEFAULT 'new',
  category TEXT,
  risk TEXT,
  owner_actions TEXT,
  unknowns TEXT,
  draft TEXT,
  final_text TEXT,
  tg_message_id TEXT,
  updated_at TEXT,
  lint TEXT                       -- 자동 검사 경고(json). 브리프 컬럼 외 추가
);
CREATE INDEX IF NOT EXISTS ix_inq_status ON inquiries(status);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  t TEXT NOT NULL,
  inquiry_id TEXT,
  kind TEXT NOT NULL,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def connect():
    con = sqlite3.connect(config.DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(inquiries)")}
    if "lint" not in cols:
        con.execute("ALTER TABLE inquiries ADD COLUMN lint TEXT")
        con.commit()
    return con


def _dump(v):
    return None if v is None else json.dumps(v, ensure_ascii=False)


def row_to_dict(r):
    if r is None:
        return None
    d = dict(r)
    for c in JSON_COLS:
        if d.get(c):
            try:
                d[c] = json.loads(d[c])
            except Exception:
                pass
    return d


def log(con, kind, inquiry_id=None, **detail):
    con.execute("INSERT INTO events(t, inquiry_id, kind, detail) VALUES (?,?,?,?)",
                (now(), inquiry_id, kind, json.dumps(detail, ensure_ascii=False) if detail else None))
    con.commit()


def get(con, iid):
    return row_to_dict(con.execute("SELECT * FROM inquiries WHERE id=?", (iid,)).fetchone())


def by_status(con, *statuses, channel=None):
    q = "SELECT * FROM inquiries WHERE status IN (%s)" % ",".join("?" * len(statuses))
    args = list(statuses)
    if channel:
        q += " AND channel=?"
        args.append(channel)
    q += " ORDER BY created_at"
    return [row_to_dict(r) for r in con.execute(q, args).fetchall()]


def upsert(con, rec, answered=False):
    """수집기에서 부른다. 반환: 'new' | 'skipped_new' | 'updated' | 'closed' | 'same'"""
    iid = f"{rec['channel']}:{rec['ext_id']}"
    cur = get(con, iid)
    ts = now()
    if cur is None:
        status = "skipped" if answered else "new"
        con.execute(
            "INSERT INTO inquiries(id, channel, ext_id, created_at, title, body, customer_masked, order_no, order_json, status, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (iid, rec["channel"], str(rec["ext_id"]), rec.get("created_at"), rec.get("title"), rec.get("body"),
             rec.get("customer_masked"), rec.get("order_no"), _dump(rec.get("order_json")), status, ts))
        con.commit()
        log(con, "collected", iid, status=status)
        return "skipped_new" if answered else "new"
    if answered and cur["status"] in ("new", "drafted", "carded", "held", "error"):
        con.execute("UPDATE inquiries SET status='skipped', updated_at=? WHERE id=?", (ts, iid))
        con.commit()
        log(con, "answered_in_channel", iid, prev=cur["status"])
        return "closed"
    changed = False
    for col in ("title", "body", "customer_masked", "order_no", "created_at"):
        v = rec.get(col)
        if v and v != cur.get(col):
            con.execute(f"UPDATE inquiries SET {col}=?, updated_at=? WHERE id=?", (v, ts, iid))
            changed = True
    if rec.get("order_json") and rec["order_json"] != cur.get("order_json"):
        con.execute("UPDATE inquiries SET order_json=?, updated_at=? WHERE id=?", (_dump(rec["order_json"]), ts, iid))
        changed = True
    con.commit()
    return "updated" if changed else "same"


def update(con, iid, **fields):
    if "status" in fields and fields["status"] not in STATUSES:
        raise ValueError(fields["status"])
    sets, args = [], []
    for k, v in fields.items():
        sets.append(f"{k}=?")
        args.append(_dump(v) if k in JSON_COLS else v)
    sets.append("updated_at=?")
    args += [now(), iid]
    con.execute(f"UPDATE inquiries SET {', '.join(sets)} WHERE id=?", args)
    con.commit()


def kv_get(con, k, default=None):
    r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def kv_set(con, k, v):
    con.execute("INSERT INTO kv(k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))
    con.commit()


PHONE_RX = re.compile(r"(01[016789]|0\d{1,2})[-\s.]?(\d{3,4})[-\s.]?(\d{4})")


def mask_phone(s):
    return PHONE_RX.sub(lambda m: "***-" + m.group(3), s or "")


def mask_name(name):
    name = (name or "").strip()
    if not name:
        return ""
    return name[0] + "*" * max(1, len(name) - 1)


def counts(con):
    return {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) n FROM inquiries GROUP BY status")}


if __name__ == "__main__":
    c = connect()
    print("tables ok", counts(c))
