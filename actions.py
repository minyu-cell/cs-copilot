# -*- coding: utf-8 -*-
"""Warehouse (3PL) action buttons — reship / return pickup / quantity change / cancel before shipping.

The real implementation drives a specific warehouse system and is not included in the public release.
This module keeps the interface that tg.py and draft.py call, so the rest of the bot runs without it:
card buttons are empty, and button/reply handlers answer "not included".
Plug in your own warehouse integration by implementing the same functions.
"""
import datetime as dt
import re

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
  aid INTEGER PRIMARY KEY AUTOINCREMENT,
  inquiry_id TEXT NOT NULL,
  kind TEXT NOT NULL,             -- reship | pickup | qty | cancel
  status TEXT NOT NULL,           -- need_input | ready | queued | submitting | dry_done | submitted | verified | failed | aborted
  params TEXT,
  payload TEXT,
  summary TEXT,
  result TEXT,
  tg_message_id TEXT,
  created_at TEXT,
  updated_at TEXT,
  UNIQUE(inquiry_id, kind)
);
"""

NOT_INCLUDED = "Warehouse module not included in this release"
ORDNO_RX = re.compile(r"(?<!\d)(20\d{6}-\d{7})(?!\d)")
# Payment-link products (e.g. return-shipping fee) are not real orders; list their product numbers in config.
PAYLINK_NOS = set(getattr(config, "PAYLINK_PRODUCT_NOS", ()))
PAYLINK_NAME_RX = re.compile(r"반품\s*배송비|교환\s*배송비")


class _Warehouse:
    """Minimal stand-in for the warehouse client."""

    @staticmethod
    def is_business_day(d):
        return d.weekday() < 5


wms = _Warehouse()


def ensure(con):
    con.executescript(SCHEMA)


def _is_paylink(o):
    """True if every item of the order is a payment-link product."""
    its = (o or {}).get("items") or []
    return bool(its) and all(int(i.get("product_no") or 0) in PAYLINK_NOS or PAYLINK_NAME_RX.search(i.get("product_name") or "") for i in its)


def _order_id(row):
    """Pick the order this inquiry is about (skips payment-link and fully cancelled orders)."""
    os_ = ((row.get("order_json") or {}).get("orders") or [])
    by_id = {o.get("order_id"): o for o in os_ if o.get("order_id")}
    ok = lambda oid: not _is_paylink(by_id.get(oid)) and not (by_id.get(oid) and all(
        str(i.get("order_status") or "")[:1] == "C" for i in (by_id[oid].get("items") or [{"order_status": "C"}])))
    for t in row.get("owner_actions") or []:
        for m in ORDNO_RX.finditer(t or ""):
            if m.group(1) in by_id and ok(m.group(1)):
                return m.group(1)
    if row.get("order_no") and (row["order_no"] not in by_id or ok(row["order_no"])):
        return row["order_no"]
    return next((o["order_id"] for o in os_ if o.get("order_id") and ok(o["order_id"])), None)


def card_buttons(row, cache=None):
    """Extra buttons for an approval card. None without a warehouse module."""
    return []


def handle_callback(con, tg, data, message_id=None, cb_id=None):
    if tg is not None:
        tg.answer_cb(cb_id, NOT_INCLUDED)
    return None


def handle_reply(con, tg, aid, text):
    return None


def run_queue(con, tg=None):
    """Process queued warehouse jobs. Returns the number processed."""
    ensure(con)
    return 0


def today_is_business_day():
    return wms.is_business_day(dt.date.today())
