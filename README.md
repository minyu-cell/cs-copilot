# cs-copilot

An AI customer-support copilot for a small online business in Korea. It collects customer inquiries from several sales channels, writes a reply draft with an LLM, runs automatic safety checks, and either sends the reply automatically (safe categories) or asks a human to approve it with one tap in a Telegram card.

This repository is the **public skeleton** of the system we run every day: the pipeline, gate and approval flow are real production code; product details, brand policies, customer data, browser-login integrations and payment/warehouse automations have been removed or replaced with generic placeholders (브랜드A/B, A형/B형). Most source comments were removed; prompts and user-facing text are in Korean.

## Pipeline

```
collect  ─►  store  ─►  draft  ─►  checks  ─►  card / auto-send  ─►  post  ─►  learn
(channels)  (SQLite)   (LLM)     (rules)     (Telegram buttons)    (channels)  (rule candidates)
```

| Step | Files | What it does |
|---|---|---|
| Collect | `collect_cafe24.py`, `collect_coupang2.py`, `collect_smartstore.py`, `coupang_api.py` | Pull new inquiries via official APIs (Cafe24 board, Coupang Open API, Naver Smartstore). Thread-aware: a customer's "ok, thanks" after our answer closes the ticket without a reply (`ack.py`). |
| Store | `store.py` | SQLite: inquiries, status machine (`new → drafted → carded → sent / held / skipped`), event log, key-value state. Phone numbers are masked before anything leaves the DB. |
| Draft | `draft.py`, `lookup.py` | Builds the prompt from the rulebook + confirmed policy + channel rules + the inquiry + real order/shipping lookups, then calls the drafter: `claude -p` CLI (default) or **xAI Grok** over the API, with automatic fallback (Grok → `claude` → `codex`). |
| Checks | `draft.py`, `rules_digest.py` | Automatic gate on every draft: promises without a record, banned words, channel length limits, numbers without a source, money/refund/complaint flags that always require a human. Detects conflicting rules and asks a human to pick one. |
| Approve | `tg.py`, `staff_act.py`, `actions.py` | One card per inquiry with buttons (send / edit / hold / done). Staff can also act from a CLI through the same gate. `actions.py` is only the interface for warehouse buttons (reship / pickup); the real warehouse integration is not included. |
| Post | `post_cafe24.py`, `post_coupang2.py`, `post_smartstore.py` | Post the approved reply back to the channel; duplicate-send protection. |
| Learn | `learn.py` | Compares AI drafts with what humans actually sent and proposes new one-line rules for approval. |
| Run | `cycle.py`, `unified.py`, `cs_status.py`, `config.py`, `brand.py` | One collection cycle (run every 10 min by launchd), multi-brand config, status report. |

## Try it

Requires Python 3.10+ and either an LLM CLI (`claude` or `codex`) on PATH or an xAI API key for Grok. The Smartstore collector needs `bcrypt`:

```bash
pip install -r requirements.txt
python3 collect_cafe24.py selftest     # 12 offline thread-state tests, no network
```

Configuration lives in `config.py` (switches, limits, channel on/off). Secrets are never in code: API tokens and bot tokens are read from the macOS Keychain or environment variables (e.g. `COUPANG_ACCESS`, `COUPANG_SECRET`, `COUPANG_VENDOR`). Put your own rulebook in `rules_example/` or point `CS_RULES_DIR` to it. See `.env.example` for the main environment variables.

## Using Grok as the drafter

```bash
export CS_DRAFTER=grok
export XAI_API_KEY=...            # or store it in the Keychain: service "xai-api", account "cs-copilot"
export CS_GROK_MODEL=grok-4.7     # optional; any model id from docs.x.ai
```

`call_grok()` in `draft.py` sends the same prompt the CLI drafters get to xAI's OpenAI-compatible `/v1/chat/completions` endpoint (standard library only, no extra dependency) and returns the same result shape, so the safety checks, approval cards and fallback work unchanged. If Grok fails (no key, HTTP error, empty answer), the cycle falls back to `claude -p`, then `codex`, and the Grok error is kept on the result as `grok_err`. The API key is never written to logs or raw outputs.

## Not included (removed or disabled)

Browser-based channels (Naver Pay center, Kakao channel chat, Coupang Wing), automatic login, payment-link and bank-deposit matching, refunds/returns automation, 3PL warehouse orders, free-form chat with the bot, our real policies and all customer data. Card buttons that belong to these features answer "not included" or an error.

## License

MIT — see [LICENSE](LICENSE).
