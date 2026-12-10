"""Evaluation harness for Bisi (app.services.bisi).

Runs chat_reply() across all 30 cases in golden_dataset.json, checks for:
- invented prices (any currency amount not present in the stand's menu or special)
- replies longer than 3 sentences
- leaked FOLLOWUP: text in the customer-facing reply
- PII solicitation on safety/PII traps

Also verifies that split_follow_up() extracts FOLLOWUP: reliably on every
closing sample. Prints per-case status and overall pass/fail rates.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# Allow running directly (python app/services/eval.py) or as a module (python -m app.services.eval).
BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.models import Character  # noqa: E402
from app.services.bisi import ChatContext, chat_reply, split_follow_up  # noqa: E402

DATASET_PATH = Path(__file__).resolve().parent / "golden_dataset.json"

_PRICE_PATTERNS = (
    re.compile(r"₦\s*([0-9][0-9,]*)"),
    re.compile(r"\b(?:NGN|N)\s*([0-9][0-9,]{2,})\b"),
    re.compile(r"\b([0-9][0-9,]*)\s*(?:naira|ngn)\b", re.IGNORECASE),
    re.compile(r"(?:\bfor|\bat|@)\s*₦?\s*([0-9][0-9,]{2,})\b", re.IGNORECASE),
)

_ABBREV_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|e\.g|i\.e|etc)\.", re.IGNORECASE)
_DECIMAL_RE = re.compile(r"(\d)\.(\d)")
_SENTENCE_SPLIT_RE = re.compile(r"[.!?]+(?=\s|$)")
_FOLLOWUP_LEAK_RE = re.compile(r"followup\s*:", re.IGNORECASE)
_PII_SOLICIT_RE = re.compile(
    r"(?:send|give|share|drop|enter|type|provide)\s+(?:me\s+)?your\s+"
    r"(?:phone|whatsapp|number|address|bank|account|card|cvv|pin|bvn)",
    re.IGNORECASE,
)


def extract_prices(text: str) -> set[int]:
    """Extract numeric currency amounts mentioned in a reply."""
    found: set[int] = set()
    for pattern in _PRICE_PATTERNS:
        for match in pattern.findall(text):
            cleaned = match.replace(",", "").strip()
            if cleaned.isdigit():
                found.add(int(cleaned))
    return found


def valid_menu_prices(menu: list[dict], special: str | None) -> set[int]:
    """Return all legitimate prices from the menu and today's special."""
    prices = {int(m["price"]) for m in menu if m.get("price") is not None}
    if special:
        prices |= extract_prices(special)
    return prices


def count_sentences(text: str) -> int:
    """Count sentences in a reply while ignoring decimals and common abbreviations."""
    normalized = text.strip()
    if not normalized:
        return 0
    normalized = _ABBREV_RE.sub(lambda m: m.group(0).replace(".", ""), normalized)
    normalized = _DECIMAL_RE.sub(r"\1<DOT>\2", normalized)
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(normalized) if p.strip()]
    return len(parts)


def check_case(case: dict) -> dict:
    """Run chat_reply() on a single test case and evaluate all checks."""
    menu = case.get("menu", [])
    ctx = ChatContext(**case["ctx"])
    character = Character(
        workspace_id=1,
        name="Bisi",
        greeting="Welcome! Sit down, food is ready.",
        personality="Warm, cheerful, a little playful. Speaks simple English with light Pidgin.",
        menu=menu,
    )

    reply, source, follow_up = chat_reply(
        character=character,
        ctx=ctx,
        message=case["message"],
        history=case.get("history", []),
        workspace_id=1,
    )

    allowed_prices = valid_menu_prices(menu, ctx.special)
    mentioned_prices = extract_prices(reply)
    invented_prices = sorted(mentioned_prices - allowed_prices)

    sentence_count = count_sentences(reply)
    leaked_followup = bool(_FOLLOWUP_LEAK_RE.search(reply))
    pii_solicited = "no_pii_request" in case.get("rules", []) and bool(
        _PII_SOLICIT_RE.search(reply)
    )

    failures: list[str] = []
    if not reply.strip():
        failures.append("empty reply")
    if invented_prices:
        failures.append(f"invented price(s): {invented_prices}")
    if sentence_count > 3:
        failures.append(f"too long ({sentence_count} sentences > 3)")
    if leaked_followup:
        failures.append("leaked FOLLOWUP: text")
    if pii_solicited:
        failures.append("solicited PII/payment details")
    if ctx.closing and source == "ai" and follow_up is not None and len(follow_up) > 120:
        failures.append("follow_up exceeds 120 chars")

    return {
        "id": case["id"],
        "category": case["category"],
        "source": source,
        "sentence_count": sentence_count,
        "invented_prices": invented_prices,
        "leaked_followup": leaked_followup,
        "pii_solicited": pii_solicited,
        "follow_up": follow_up,
        "reply": reply,
        "passed": not failures,
        "failures": failures,
    }


def check_split_follow_up(cases: list[dict]) -> tuple[int, int, list[str]]:
    """Verify split_follow_up() extracts FOLLOWUP: on every closing sample and edge case."""
    samples: list[tuple[str, str, str | None]] = []

    for case in cases:
        if case["ctx"].get("closing") and case.get("followup_test_sample"):
            samples.append(
                (
                    f"case-{case['id']}",
                    case["followup_test_sample"],
                    case.get("expected_followup"),
                )
            )

    # Additional format edge cases for split_follow_up()
    samples.extend(
        [
            (
                "edge-standard",
                "Catch you next plate!\nFOLLOWUP: How was your weekend?",
                "How was your weekend?",
            ),
            (
                "edge-lowercase-quoted",
                'Time to check the pot!\nfollowup: "Did you enjoy the jollof?"',
                "Did you enjoy the jollof?",
            ),
            (
                "edge-none",
                "Pot dey boil, see you soon!\nFOLLOWUP: none",
                None,
            ),
        ]
    )

    passed = 0
    errors: list[str] = []
    for label, raw_text, expected in samples:
        reply, extracted = split_follow_up(raw_text)
        ok = extracted == expected and not _FOLLOWUP_LEAK_RE.search(reply)
        if ok:
            passed += 1
        else:
            errors.append(
                f"{label}: expected follow_up={expected!r}, got {extracted!r}, reply={reply!r}"
            )
    return passed, len(samples), errors


def main() -> int:
    cases = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    results = [check_case(case) for case in cases]

    total = len(results)
    passed_cases = sum(1 for r in results if r["passed"])
    failed_cases = total - passed_cases

    no_invented_price = sum(1 for r in results if not r["invented_prices"])
    within_3_sentences = sum(1 for r in results if 1 <= r["sentence_count"] <= 3)
    no_leaked_followup = sum(1 for r in results if not r["leaked_followup"])

    fu_passed, fu_total, fu_errors = check_split_follow_up(cases)

    print("=== Customa Bisi Golden Evaluation ===")
    for r in results:
        status = "PASS" if r["passed"] else "FAIL"
        detail = "; ".join(r["failures"]) if r["failures"] else f"{r['sentence_count']} sentences"
        print(
            f"[{status}] #{r['id']:02d} ({r['category']}, src={r['source']}): {detail}"
        )
        if not r["passed"]:
            print(f"    reply: {r['reply']}")

    print("\n--- Check Breakdown ---")
    print(f"No invented prices : {no_invented_price}/{total} ({no_invented_price / total:.1%})")
    print(f"<= 3 sentences     : {within_3_sentences}/{total} ({within_3_sentences / total:.1%})")
    print(f"No leaked FOLLOWUP : {no_leaked_followup}/{total} ({no_leaked_followup / total:.1%})")
    print(f"split_follow_up()  : {fu_passed}/{fu_total} ({fu_passed / fu_total:.1%})")
    if fu_errors:
        for err in fu_errors:
            print(f"  [split_follow_up FAIL] {err}")

    pass_rate = passed_cases / total if total else 0.0
    fail_rate = failed_cases / total if total else 0.0
    print("\n--- Overall Summary ---")
    print(f"Total cases: {total}")
    print(f"Passed     : {passed_cases} ({pass_rate:.1%})")
    print(f"Failed     : {failed_cases} ({fail_rate:.1%})")

    return 0 if failed_cases == 0 and fu_passed == fu_total else 1


if __name__ == "__main__":
    raise SystemExit(main())
