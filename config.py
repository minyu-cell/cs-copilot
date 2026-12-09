# -*- coding: utf-8 -*-
"""브랜드A CS봇 v1 설정. 스위치는 전부 여기서만 바꾼다."""
import os
import shutil

HOME = os.path.expanduser("~")
BASE = os.environ.get("CS_HOME", os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA, "cs.db")
OUTBOX = os.path.join(DATA, "outbox")
RAW = os.path.join(DATA, "raw")
DRY_DIR = os.path.join(DATA, "dry_run")
LOG_DIR = os.path.join(BASE, "logs")
for _d in (DATA, OUTBOX, RAW, DRY_DIR, LOG_DIR):
    os.makedirs(_d, exist_ok=True)

CS_DIR = os.environ.get("CS_RULES_DIR", os.path.join(BASE, "rules_example"))
KB_PATH = CS_DIR + "/문의내역/CS지식베이스(말투·처리법).txt"
POLICY_PATH = CS_DIR + "/정책확정.txt"

POST_ENABLED = True

POST_CHANNELS = {"cafe24", "smartstore", "coupang2"}

CHANNELS = {"cafe24": True, "smartstore": True, "coupang2": True}

AUTO_SEND_CATEGORIES = ["C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08", "C09", "C10", "C11", "C13", "C14"]
AUTO_SEND_CHANNELS = ("cafe24", "smartstore", "coupang2")

AUTO_PAYFLOW_CATEGORIES = ("C05", "C08")
AUTO_PAYFLOW_BLOCK_WORDS = ("환불해 드", "환불해드", "환불 해 드", "환불 처리해", "전액 환불", "면제", "무료", "무상")

PERMANENT_APPROVAL_FLAGS = ["money", "exchange_order", "complaint", "b2b", "unknown_fact"]
PERMANENT_APPROVAL_CATEGORIES = ["C12"]

CATEGORIES = {
    "C01": "배송일정·출고", "C02": "배송조회·송장·미수령", "C03": "주문변경", "C04": "주문취소",
    "C05": "교환", "C06": "반품·환불", "C07": "파손·불량", "C08": "AS·보증플랜",
    "C09": "제품정보·선택", "C10": "사용법·관리", "C11": "결제·가격·혜택", "C12": "B2B·대량·제휴",
    "C13": "계정·사이트 오류", "C14": "기타",
}
RISK_FLAGS = ("money", "exchange_order", "complaint", "b2b", "unknown_fact", "ask_owner")

CAFE24_MALL_ID = "brand_a"
CAFE24_TOKEN_FILE = os.path.join(HOME, "dashboard/data/cafe24-token.json")
CAFE24_API_VERSION = "2026-03-01"
CAFE24_BOARD_NO = 6
CAFE24_FETCH_LIMIT = 100
CAFE24_COLLECT_SLOT_SEC = 900
CAFE24_TOKEN_MARGIN_SEC = 120
CAFE24_TOKEN_REAL_LIFE_SEC = 115 * 60

CAFE24_REPLY = {"title": "답변 드립니다.", "writer": "운영자", "member_id": "brand_a", "reply_mail": "Y"}

CLAUDE_BIN = os.environ.get("CS_CLAUDE_BIN") or shutil.which("claude") or "claude"
CLAUDE_CMD = [CLAUDE_BIN, "-p", "--model", "sonnet", "--no-session-persistence",
              "--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--effort", "medium"]
CLAUDE_CWD = "/tmp/brand_a_cs_draft"
CLAUDE_TIMEOUT = 600

# Drafter: "claude" (claude -p CLI, default) or "grok" (xAI API over HTTPS).
# With grok, a failed Grok call falls back to the claude CLI, then codex.
DRAFTER = os.environ.get("CS_DRAFTER", "claude").strip().lower()
GROK_BASE_URL = os.environ.get("CS_GROK_BASE_URL", "https://api.x.ai/v1").rstrip("/")
GROK_MODEL = os.environ.get("CS_GROK_MODEL", "grok-4.7")
GROK_KEYCHAIN = ("xai-api", "cs-copilot")  # API key: env XAI_API_KEY, else this Keychain item
GROK_TIMEOUT = 180
GROK_TEMPERATURE = 0.3
DRAFT_MAX_PER_CYCLE = 5
NAVERPAY_MAX_CHARS = 1000

TG_TOKEN_KEYCHAIN = ("telegram-cs-bot", "brand_a")
TG_CHAT_KEYCHAIN = ("telegram-cs-chat", "brand_a")
TG_POLL_TIMEOUT = 50
MAIN_CONVO_ONLY = True
AUTO_NOTE_MAIN = True
CS_APPROVER = "담당자"
OWNER_REFUND_MIN = 100000
TG_MAX_CARDS_PER_CYCLE = 5
CARD_FOOTER_LOCKED = "발송 잠금 상태 — 첫 실제 발송은 운영자와 함께"
ALERT_MIN_GAP_SEC = 3 * 3600
CARD_REMIND_MIN = 30
CARD_REMIND_HOURS = ("09:00", "18:00")


KAKAO_PREV_BLOCK = False
KAKAO_CONTEXT_N = 14
KAKAO_WELCOME_TYPES = (71,)
KAKAO_SEND_WAIT_MS = 15000

PHOTO_DIR = os.path.join(DATA, "photos")
PHOTO_KEEP_DAYS = 7
PHOTO_MAX_PER_INQUIRY = 4
PHOTO_MAX_BYTES = 15 * 1024 * 1024
PHOTO_MAX_PER_CYCLE = 2
os.makedirs(PHOTO_DIR, mode=0o700, exist_ok=True)

CLAUDE_PHOTO_CMD = [CLAUDE_BIN, "-p", "--model", "sonnet", "--no-session-persistence",
                    "--restricted", "--safe-mode", "--tools", "Read", "--allowedTools", "Read",
                    "--permission-mode", "dontAsk", "--strict-mcp-config", "--disable-slash-commands",
                    "--output-format", "json", "--effort", "medium"]
CLAUDE_PHOTO_TIMEOUT = 300
RULES_CACHE = os.path.join(DATA, "rules_cache")

COUPANG_RECENT_DAYS = 7
ESM_RECENT_DAYS = 7
COUPANG_MAX_CHARS = 2000
ESM_MAX_CHARS = 1000

ESM_VIA_API = False
ESM_API_MASTER_ID = "your-esm-id"
ESM_API_SELLER_IDS = {"A": "your-esm-id", "G": "your-esm-id"}
ESM_API_KEYCHAIN = ("esm-trading-api", "your-esm-id")
ESM_API_MAX_BYTES = 1000

RELOGIN_CHANNELS = {"esm", "coupang", "kakao", "naverpay"}
TAB_BACKOFF_SEC = 3600

PAY_LINK_IN_DRAFT = True
PAY_LINK_CHANNELS = {"kakao", "cafe24"}
PAY_WATCH_ENABLED = True
PAY_WATCH_INTERVAL_SEC = 60
PAY_WATCH_LOOKBACK_DAYS = 4
PAY_REMATCH_HOURS = 96
PAY_UNLINKED_ASK_HOURS = 2
PAY_UNLINKED_ALERT_HOURS = 24
PAY_UNLINKED_ENABLED = True
PAY_MATCH_DAYS = 30
PAY_FOLLOWUP_BIZDAYS = 2
PAY_FOLLOWUP_HOUR = 10

CARE_BANK_ENABLED = True
CARE_BANK_CHANNELS = {"kakao", "cafe24"}
CARE_BANK_ACCOUNT = "○○은행 000-000000-00000 (예금주 홍길동)"
CARE_BANK_DIGITS = "00000000000000"
CARE_DEP_WAIT_DAYS = 7
CARE_DEP_MAX_QTY = 6
CARE_DEP_LEDGER = os.path.expanduser("~/deposit_match/ledger.json")
CARE_DEP_WAIT_FILE = os.path.expanduser("~/deposit_match/expect_cs.json")
CARE_DEP_MATCH_FILE = os.path.expanduser("~/deposit_match/cs_match.json")

C24_ORDER_WATCH_ENABLED = True
C24_AUTO_CANCEL_ENABLED = True
C24_AUTO_APPROVE_CANCEL = True
C24_ORDER_WATCH_INTERVAL_SEC = 180
C24_UNPAID_LOOKBACK_DAYS = 7
C24_UNPAID_REMIND_HOURS = 3
C24_UNPAID_REMIND_WINDOW = (8, 22)
C24_CANCEL_LOOKBACK_HOURS = 24

NP_CLAIMS_ENABLED = True

KP_CLAIMS_ENABLED = True
KP_RETURN_AUTO_REFUND = True
KP_AUTO_COLLECT_CHECK = True
KP_SHOP_KEY = "YOUR_KAKAOPAY_SHOP_KEY"
KP_SHOP_ID = 0
NP_AUTO_CANCEL_ENABLED = True
NP_RETURN_REFUND_ENABLED = True

NP_RETURN_AUTO_REFUND = True
NP_RETURN_WAIT_BIZDAYS = 3

PAY_AUTO_ENABLED = True

PAYLINK_AUTO_HOLD = True
PAYLINK_MARK_SHIPPED = True
PAYLINK_SELF_CARRIER = "0001"

SPLIT_AUTO_ENABLED = True

SPLIT_FIRST_CONFIRM = True

SHIP_NOTIFY_ENABLED = True
SHIP_NOTIFY_HOURS = ("09:00", "21:00")
KAKAO_SEND_HOURS = ("09:00", "18:00")
SHIP_NOTIFY_DAYS = 14
SHIP_NOTIFY_CHECK_GAP_SEC = 1200

SHOP_URL = "https://example.com"
CATALOG_TTL_SEC = 6 * 3600

STALE_WAIT_CYCLES = 2
NEED_INPUT_NUDGE_ENABLED = True
REFUND_PROC_AUTO = True
KNOWN_FEE_AMOUNTS = ("5,000원", "20,000원")
BB_PICKUP_ENABLED = False

KAKAO_BUY_ENABLED = False
CS_BRAND_ID = os.environ.get("CS_BRAND", "brand_a")
CS_BRAND = "brand_b" if CS_BRAND_ID == "brand_c" else CS_BRAND_ID
BRAND_NAME = "브랜드A"
BRAND_GREETING = "안녕하세요, 고객님 브랜드A입니다."
BRAND_CLOSING = "감사합니다."
CAFE24_ADMIN_WRITER = None
CAFE24_TOKEN_AUTO_REFRESH = False
BRAND_A_OPS_ENABLED = True
ALIMTALK_MATCH_ENABLED = True
WMS_BUTTONS_ENABLED = True

BRAND_B_CS_DIR = os.path.join(HOME, "cs-rules", "brand_b")
BRAND_B_KB_PATH = BRAND_B_CS_DIR + "/문의내역/CS지식베이스(말투·처리법).txt"
BRAND_B_POLICY_PATH = BRAND_B_CS_DIR + "/정책확정.txt"
BRAND_B_RULES_CACHE = os.path.join(RULES_CACHE, "brand_b")
BRAND_B_GREETING = "안녕하세요, 고객님 브랜드B입니다."
BRAND_B_NAME_RX = r"브랜드B|브랜드B몰|brand_b_mall|brand_b"

BRAND_B_COUPANG_VENDOR_ITEM_IDS = {"10000000001", "10000000002", "10000000003", "10000000004", "10000000005"}

NAVERPAY_BACKEND = "rbrowser"
NAVERPAY_LOGIN = None
NAVERPAY_MERCHANT_ID = None

BRAND_C_COUPANG_RX = r"브랜드C|brand_c"
BRAND_C_COUPANG_VIDS = ("10000000006",)
COUPANG_ITEM_RX, COUPANG_ITEM_VIDS = None, ()

BRAND_D_COUPANG_RX = r"브랜드D|brand_d"
BRAND_D_COUPANG_VIDS = ("10000000007", "10000000008", "10000000009", "10000000010")
COUPANG_SKIP_RX = r"(?:%s)|(?:%s)" % (BRAND_C_COUPANG_RX, BRAND_D_COUPANG_RX)
COUPANG_SKIP_VIDS = BRAND_C_COUPANG_VIDS + BRAND_D_COUPANG_VIDS
COUPANG_WING_FALLBACK = True

if CS_BRAND == "brand_b":
    try:
        from brand_b_overrides import *
        if CS_BRAND_ID == "brand_c":
            from brand_c_overrides import *
    except ImportError:
        pass

OEDNOTE_ON = True
OEDNOTE_PATH = CS_DIR + "/오답노트.txt"

CHAT_VIA_BRAND_A = False
