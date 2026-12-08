# -*- coding: utf-8 -*-
"""Coupang OPEN API client (HMAC-SHA256). Keys: env COUPANG_ACCESS / COUPANG_SECRET / COUPANG_VENDOR, or macOS Keychain service below."""
import datetime as dt
import hashlib
import hmac
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://api-gateway.coupang.com"
SVC = os.environ.get("COUPANG_KEYCHAIN_SERVICE", "coupang-openapi")


def _kc(acct):
    v = os.environ.get("COUPANG_" + acct.upper())
    if v:
        return v
    try:
        return subprocess.check_output(["security", "find-generic-password", "-s", SVC, "-a", acct, "-w"], text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:
        return ""


ACCESS, SECRET, VENDOR = _kc("access"), _kc("secret"), _kc("vendor")


def _auth(method, path, query):
    signed = dt.datetime.now(dt.timezone.utc).strftime("%y%m%dT%H%M%SZ")
    sig = hmac.new(SECRET.encode(), (signed + method + path + query).encode(), hashlib.sha256).hexdigest()
    return "CEA algorithm=HmacSHA256, access-key=%s, signed-date=%s, signature=%s" % (ACCESS, signed, sig)


def call(method, path, params=None, body=None):
    query = urllib.parse.urlencode(params or {})
    url = HOST + path + ("?" + query if query else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": _auth(method, path, query), "Content-Type": "application/json;charset=UTF-8",
        "X-Requested-By": VENDOR})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def ordersheets(status, days=7):
    """status: ACCEPT(결제완료) INSTRUCT(상품준비중) DEPARTURE(배송지시) DELIVERING FINAL_DELIVERY NONE_TRACKING"""
    kst = dt.timezone(dt.timedelta(hours=9))
    to = dt.datetime.now(kst).date()
    frm = to - dt.timedelta(days=days)
    path = "/v2/providers/openapi/apis/api/v4/vendors/%s/ordersheets" % VENDOR
    out, token = [], ""
    while True:
        p = {"createdAtFrom": frm.isoformat(), "createdAtTo": to.isoformat(), "status": status, "maxPerPage": 50}
        if token:
            p["nextToken"] = token
        code, js = call("GET", path, p)
        if code != 200:
            raise RuntimeError("ordersheets %s %s: %s" % (status, code, str(js)[:300]))
        out += js.get("data") or []
        token = js.get("nextToken") or ""
        if not token:
            return out


def acknowledge(shipment_box_ids):
    """결제완료 → 상품준비중(발주확인)."""
    path = "/v2/providers/openapi/apis/api/v4/vendors/%s/ordersheets/acknowledgement" % VENDOR
    return call("PUT", path, body={"vendorId": VENDOR, "shipmentBoxIds": [int(x) for x in shipment_box_ids]})


def upload_invoice(rows):
    """rows=[{shipmentBoxId, orderId, vendorItemId, deliveryCompanyCode('CJGLS'), invoiceNumber}] → 송장 업로드(배송지시)."""
    path = "/v2/providers/openapi/apis/api/v4/vendors/%s/orders/invoices" % VENDOR
    dto = [{"shipmentBoxId": int(r["shipmentBoxId"]), "orderId": int(r["orderId"]), "vendorItemId": int(r["vendorItemId"]),
            "deliveryCompanyCode": r.get("deliveryCompanyCode", "CJGLS"), "invoiceNumber": str(r["invoiceNumber"]),
            "splitShipping": False, "preSplitShipped": False, "estimatedShippingDate": ""} for r in rows]
    return call("POST", path, body={"vendorId": VENDOR, "orderSheetInvoiceApplyDtos": dto})


if __name__ == "__main__":
    for st in ("ACCEPT", "INSTRUCT", "DEPARTURE"):
        rows = ordersheets(st, days=7)
        print(st, len(rows))
