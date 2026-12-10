"""Unit tests for Bisi's no-AI answers (quick_answer) and FOLLOWUP parsing (split_follow_up)."""

from datetime import date

import pytest

from app.models import Character
from app.services import bisi
from app.services.bisi import ChatContext, chat_reply, quick_answer, split_follow_up
from app.services.eval import count_sentences

FIXED_DAY = date(2026, 1, 1)


def make_character(menu: list[dict]) -> Character:
    return Character(
        workspace_id=1,
        name="Bisi",
        greeting="Welcome! Sit down, food is ready.",
        personality="Warm, cheerful, a little playful.",
        menu=menu,
    )


def make_ctx(**kwargs) -> ChatContext:
    return ChatContext(stand_name="Test Stand", **kwargs)


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    """Pin the date so the recommendation pick depends only on ctx.seed."""
    monkeypatch.setattr(bisi, "today_in_nigeria", lambda: FIXED_DAY)


def seed_picking(menu: list[dict], index: int) -> int:
    """The ctx.seed that makes quick_answer recommend menu[index]."""
    return (index - FIXED_DAY.toordinal()) % len(menu)


MIXED_MENU = [
    {"item": "Jollof Rice", "price": 1500},
    {"item": "Puff Puff", "price": None},
    {"item": "Moi Moi", "price": 500},
]


# --- quick_answer with price: None ------------------------------------------


def test_item_match_without_price_says_ask_vendor():
    reply = quick_answer("I want puff puff", make_character(MIXED_MENU), make_ctx())
    assert "Puff Puff" in reply
    assert "vendor" in reply
    assert "₦" not in reply


def test_item_match_with_price_unchanged():
    reply = quick_answer("how is the jollof today?", make_character(MIXED_MENU), make_ctx())
    assert reply == "Jollof Rice na ₦1,500. E sweet well well!"


def test_recommendation_of_unpriced_item_says_ask_vendor():
    ctx = make_ctx(seed=seed_picking(MIXED_MENU, 1))
    reply = quick_answer("what should i eat?", make_character(MIXED_MENU), ctx)
    assert "Puff Puff" in reply
    assert "vendor" in reply
    assert "₦" not in reply


def test_recommendation_of_priced_item_shows_price():
    ctx = make_ctx(seed=seed_picking(MIXED_MENU, 0))
    reply = quick_answer("what should i eat?", make_character(MIXED_MENU), ctx)
    assert "Jollof Rice (₦1,500)" in reply


def test_price_listing_puts_priced_items_first_and_keeps_unpriced():
    reply = quick_answer("how much una dey sell?", make_character(MIXED_MENU), make_ctx())
    assert reply.index("Moi Moi ₦500") < reply.index("Jollof Rice ₦1,500") < reply.index("Puff Puff")
    assert "Puff Puff (ask the vendor for the price)" in reply


def test_menu_listing_with_no_prices_at_all():
    menu = [{"item": "Jollof Rice", "price": None}, {"item": "Puff Puff"}]
    reply = quick_answer("show me the menu", make_character(menu), make_ctx())
    assert "Jollof Rice (ask the vendor for the price)" in reply
    assert "Puff Puff (ask the vendor for the price)" in reply
    assert "₦" not in reply


def test_menu_text_handles_missing_price():
    text = bisi._menu_text(make_character(MIXED_MENU))
    assert "- Jollof Rice: ₦1,500" in text
    assert "- Puff Puff: price not set (the vendor can tell them)" in text

# --- closing-turn fallback length -------------------------------------------
# On the last message of a chat, the reply is quick_answer() + closing_line().
# Together they must stay within 3 sentences, for every branch of quick_answer().

@pytest.mark.parametrize(
    ("raw", "expected_reply", "expected_question"),
    [
        (
            "Catch you next plate!\nFOLLOWUP: How was your weekend?",
            "Catch you next plate!",
            "How was your weekend?",
        ),
        (
            'Time to check the pot!\nfollowup: "Did you enjoy the jollof?"',
            "Time to check the pot!",
            "Did you enjoy the jollof?",
        ),
        ("Pot dey boil, see you soon!\nFOLLOWUP: none", "Pot dey boil, see you soon!", None),
        ("Pot dey boil!\nFOLLOWUP: None.", "Pot dey boil!", None),
        ("  Just a normal reply.  ", "Just a normal reply.", None),
        ("See you!\nFOLLOWUP:", "See you!", None),
        ("See you!\nFOLLOWUP: " + "a" * 121, "See you!", None),
        (
            "See you!\nFOLLOWUP: How was the exam?\nExtra line the model added",
            "See you!",
            "How was the exam?",
        ),
    ],
    ids=["standard", "lowercase-quoted", "none", "none-dot", "no-marker", "empty", "too-long", "multi-line"],
)
def test_split_follow_up(raw, expected_reply, expected_question):
    reply, question = split_follow_up(raw)
    assert reply == expected_reply
    assert question == expected_question
    assert "followup" not in reply.lower()


# --- closing-turn fallback length -------------------------------------------
# On the last message of a chat, the reply is quick_answer() + closing_line().
# Together they must stay within 3 sentences, for every branch of quick_answer().

SPECIAL = {"special": "Pepper soup"}


@pytest.mark.parametrize(
    ("message", "ctx_kwargs"),
    [
        ("Any special today?", SPECIAL),
        ("Any special today?", {}),
        ("What should I eat?", SPECIAL),
        ("What should I eat?", {"seed": seed_picking(MIXED_MENU, 1)}),  # Puff Puff, no price
        ("What should I eat?", {"seed": seed_picking(MIXED_MENU, 0)}),  # Jollof Rice, priced
        ("I want puff puff before I go", {}),
        ("I go take jollof before I go", {}),
        ("How much una dey sell?", {}),
        ("When I go get jara?", {}),
        ("Thanks for the gist, bye!", {}),
    ],
    ids=[
        "special-set", "special-none", "recommend-special", "recommend-unpriced",
        "recommend-priced", "item-unpriced", "item-priced", "price-listing", "jara", "default",
    ],
)
def test_closing_fallback_stays_within_three_sentences(monkeypatch, message, ctx_kwargs):
    monkeypatch.setattr(bisi, "_ai_configured", lambda: False)  # force the no-AI path
    ctx = make_ctx(customer_name="Tunde", closing=True, **ctx_kwargs)
    reply, source, follow_up = chat_reply(
        character=make_character(MIXED_MENU),
        ctx=ctx,
        message=message,
        history=[],
        workspace_id=1,
    )
    assert source == "quick"
    assert follow_up is None
    assert 1 <= count_sentences(reply) <= 3, reply