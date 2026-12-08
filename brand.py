# -*- coding: utf-8 -*-
"""Brand helpers: which brand an inquiry belongs to and which rules/modules apply."""
import re

import config

_RX = re.compile(getattr(config, "BRAND_B_NAME_RX", r"브랜드B|브랜드B몰|brand_b_mall|brand_b"), re.I)


def row_brand(row):
    if getattr(config, "CS_BRAND", "brand_a") == "brand_b":
        return "brand_b"
    if not row or row.get("channel") != "coupang":
        return "brand_a"
    oj = row.get("order_json") or {}
    if not isinstance(oj, dict):
        oj = {}
    if _RX.search(f"{oj.get('product') or ''} {row.get('title') or ''}"):
        return "brand_b"
    vid = oj.get("vendor_item_id")
    if vid is not None and str(vid) in getattr(config, "BRAND_B_COUPANG_VENDOR_ITEM_IDS", ()):
        return "brand_b"
    return "brand_a"


def is_brand_b(row):
    return row_brand(row) == "brand_b"


def coupang_brand_b_in_brand_a(row):
    """브랜드A 봇 안에서 브랜드B 규칙으로 처리하는 쿠팡 문의인가(카드 머리말 [브랜드B] 용)."""
    return getattr(config, "CS_BRAND", "brand_a") == "brand_a" and is_brand_b(row)


def brand_a_ops_ok(row=None):
    """브랜드A 3PL·결제·클레임 모듈을 이 문의(또는 전체)에 써도 되나."""
    if not getattr(config, "BRAND_A_OPS_ENABLED", True):
        return False
    return row is None or not is_brand_b(row)
