"""Prices from app-kit's shared table, and the batch window's cost meter.

The table is app-kit's ``theideaplace_appkit.ai.prices`` (app-kit#51); app-kit's
weekly Model prices workflow checks it against the providers' pricing pages.
What IDT still has to hold up is here: every model it offers is priced, its
costs read the way they always have (app-kit's FIGURES style), and it keeps no
table of its own to drift from the shared one.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from idt_core import pricing  # noqa: E402
from theideaplace_appkit.ai import prices as shared  # noqa: E402

pytestmark = pytest.mark.unit


# --- One table, app-kit's ---------------------------------------------------

def test_idt_keeps_no_price_table_of_its_own():
    """The duplicate table is gone: any price IDT gives is app-kit's."""
    assert not hasattr(pricing, "PRICES")
    assert not hasattr(pricing, "Price")
    for model, (inp, out) in pricing.flat_prices().items():
        price = shared.rates_for(model)
        assert (float(price.input), float(price.output)) == (inp, out), model


def test_every_offered_claude_model_has_a_price():
    """What the weekly check's "Offered by IDT, no price" used to catch: a model
    added to IDT's list needs its price in app-kit first."""
    from idt_core.providers.claude import CLAUDE_MODELS
    priced = pricing.provider_prices("claude")
    for model in CLAUDE_MODELS:
        assert model in priced, model


def test_every_offered_openai_model_has_a_price():
    from idt_core.providers.openai_provider import OPENAI_MODELS
    priced = pricing.provider_prices("openai")
    for model in OPENAI_MODELS:
        assert model in priced, model


def test_gpt_5_6_sol_is_charged_the_pricing_pages_price_now():
    """#526: the page says $5 / $30 since the promotional $4 / $20 ended on
    November 29, 2026 (10:00 UTC); IDT's own table still had $4 / $20."""
    assert pricing.rates_for("gpt-5.6-sol") == (5.0, 30.0)
    before = shared.rates_for("gpt-5.6-sol", as_of=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert (before.input, before.output) == (4, 20)


def test_kept_for_old_workspaces_are_priced_but_marked():
    kept = pricing.kept_for_old_workspaces()
    assert {"claude-haiku-3-5-20241022", "o4-mini", "gpt-5-nano"} <= kept
    for model in kept:
        assert pricing.rates_for(model) is not None, model


def test_dated_snapshot_is_priced_as_its_model():
    assert pricing.rates_for("gpt-5-mini-2025-08-07") == pricing.rates_for("gpt-5-mini")


def test_unknown_and_empty_models_have_no_price():
    assert pricing.rates_for("claude-future-9") is None
    assert pricing.rates_for("") is None
    assert pricing.rates_for(None) is None
    assert pricing.provider_prices("ollama") == {}


# --- Estimates --------------------------------------------------------------

@pytest.mark.parametrize("provider, model, note", [
    ("ollama", "moondream", "no charge"),
    ("ollama", "kimi-k2.5:cloud", "Ollama plan"),
    ("claude-code", "haiku", "your plan"),
    ("codex", "gpt-6-sol", "ChatGPT plan"),
    ("claude", "claude-future-9", "no price"),
])
def test_estimate_says_why_there_is_no_price(provider, model, note):
    assert pricing.estimate(provider, model, 1000, 100) == (None, note)


def test_estimate_prices_tokens():
    cost, note = pricing.estimate("claude", "claude-haiku-5-5", 3925, 932)
    assert note == "" and cost == pytest.approx((3925 * 0.10 + 932 * 0.50) / 1e6)
    assert isinstance(cost, float)


@pytest.mark.parametrize("tokens", [None, 12.0, "x", -5])
def test_estimate_takes_any_token_count_a_workspace_holds(tokens):
    """app-kit refuses anything but a whole number 0 or more; a workspace holds
    None for a provider that reported nothing, and JSON can give 12.0."""
    cost, note = pricing.estimate("claude", "claude-haiku-5-5", tokens, 0)
    assert note == "" and cost >= 0


def test_one_long_request_is_charged_the_long_context_rate():
    long_prompt = 150_000
    one = pricing.cost_of("claude-haiku-5-5", long_prompt, 0)
    summed = pricing.cost_of("claude-haiku-5-5", long_prompt, 0, one_request=False)
    assert one == pytest.approx(long_prompt * 0.50 / 1e6)
    assert summed == pytest.approx(long_prompt * 0.10 / 1e6)


# --- Costs as words ---------------------------------------------------------

@pytest.mark.parametrize("amount, text", [
    # From a dollar up: dollars and cents.
    (12.5, "$12.50"), (1234.5, "$1,234.50"), (1.0, "$1.00"), (0.9951, "$1.00"),
    # Under a dollar: cents, so lines in the batch window compare by ear
    # ("$0.02" beside "0.11 cents" sounded wrong; it was 2.1 cents).
    (0.36, "36 cents"), (0.62, "62 cents"), (0.0212, "2.1 cents"),
    (0.0011, "0.11 cents"), (0.00096, "0.096 cents"), (0.000005, "0.0005 cents"),
    (0.004999, "0.5 cents"), (0.01, "1 cent"), (0.009996, "1 cent"),
    (0.0996, "10 cents"), (0, "0 cents"),
    # Edges (#495 review): exactly 0.995 rounds to a dollar; never negative
    # or in scientific notation.
    (0.995, "$1.00"), (0.99499, "99 cents"), (-5, "0 cents"),
    (1e-7, "less than 0.0001 cents"), (1e-6, "0.0001 cents"),
])
def test_format_dollars(amount, text):
    assert pricing.format_dollars(amount) == text


@pytest.mark.parametrize("cents", [0.00006, 0.00005, 0.000099, 0.0000951])
def test_tiny_amounts_are_never_read_in_scientific_notation(cents):
    """#556: 0.00006 cents read "6e-05 cents", which a screen reader says as
    "6 e minus 05 cents"."""
    text = pricing.format_dollars(cents / 100)
    assert text == "less than 0.0001 cents"
    assert "e-" not in text


def test_format_dollars_takes_the_shared_estimates_decimal():
    assert pricing.format_dollars(shared.estimate("claude-haiku-5-5", 3925, 932)) == "0.086 cents"


# --- The meter ----------------------------------------------------------------

def test_cost_meter_prices_each_picture_once_and_canonicalizes(monkeypatch):
    calls = []
    real = pricing.estimate
    monkeypatch.setattr(pricing, "estimate", lambda *a: calls.append(a) or real(*a))
    meter = pricing.CostMeter()
    for _ in range(3):
        meter.add("anthropic", "claude-haiku-5-5", 3925, 932)   # CLI's name for Claude
    reading = meter.reading()
    reading2 = meter.reading()            # reading again prices nothing
    assert len(calls) == 3
    assert calls[0][0] == "claude"
    assert reading == reading2
    assert reading["cost"] == pytest.approx(3 * (3925 * 0.10 + 932 * 0.50) / 1e6)


def test_cost_meter_is_fast_for_a_big_batch():
    import time
    meter = pricing.CostMeter()
    for _ in range(7000):
        meter.add("claude", "claude-haiku-5-5", 3925, 932)
    start = time.perf_counter()
    for _ in range(100):
        meter.reading()
    assert time.perf_counter() - start < 0.05      # constant work per update


def test_running_cost_adds_up_the_batch_so_far():
    recs = [{"provider": "claude", "model": "claude-haiku-5-5", "input": 3925, "output": 932}] * 38
    meter = pricing.running_cost(recs)
    one = (3925 * 0.10 + 932 * 0.50) / 1e6
    assert meter["cost"] == pytest.approx(38 * one)
    assert meter["avg"] == pytest.approx(one)
    assert meter["note"] == ""


def test_running_cost_for_a_free_model_says_why():
    meter = pricing.running_cost([{"provider": "ollama", "model": "moondream",
                                   "input": 500, "output": 50}])
    assert meter == {"cost": None, "avg": None, "note": "no charge"}


# The batch window's cost rows are tested in test_cost_meter_every_batch.py:
# they need wx, which would make this whole file a GUI test.


def test_idt_runs_no_price_check_of_its_own():
    """app-kit's Model prices workflow checks the shared table; a second check
    here would file issues against a table IDT no longer has."""
    assert not (_ROOT / "tools" / "check_model_prices.py").exists()
    assert not (_ROOT / ".github" / "workflows" / "model-prices.yml").exists()


def test_the_cli_reads_no_prices_until_asked(monkeypatch):
    """A missing or broken prices.json fails `idt stats`, not `idt version`:
    importing the CLI doesn't build the table, asking for it does."""
    from cli import main as cli_main

    assert "STATS_COST_TABLE" not in vars(cli_main)
    asked = []
    monkeypatch.setattr(pricing, "flat_prices", lambda: asked.append(1) or {"m": (1.0, 2.0)})
    assert cli_main.STATS_COST_TABLE == {"m": (1.0, 2.0)}
    assert asked == [1]
    with pytest.raises(AttributeError):
        cli_main.NO_SUCH_THING
