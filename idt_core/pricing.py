"""What a description costs, for `idt stats`, ImageDescriber's cost meter and
Test Key.

The prices are app-kit's one table, ``theideaplace_appkit.ai.prices``
(``prices.json``, TheIdeaPlace/app-kit#51), shared with The Chat Place: list
prices in US dollars per million tokens, copied from Anthropic's and OpenAI's
pricing pages. app-kit's weekly **Model prices** workflow compares that table
with the pages and keeps an issue open there while they differ, so IDT has no
table or price check of its own. A new model in IDT's lists needs its price in
app-kit first; ``pytest_tests/unit/test_pricing_and_price_check.py`` fails
until it has one.

What stays here is IDT's: which providers charge nothing per token, the
running cost meter, and costs said in IDT's style (app-kit's ``FIGURES``).
Standard rates (not batch or priority). A promotional price is used until it
ends, then the list price after it.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

from theideaplace_appkit.ai import prices as _shared

#: IDT's provider names -> app-kit's price table's.
_TABLE_PROVIDER = {"claude": "anthropic", "openai": "openai"}

#: Providers that don't bill per token, and what's shown instead of a price.
#: app-kit's, plus Codex (OpenAI models on a ChatGPT plan), which app-kit's
#: table doesn't list yet.
NO_PER_TOKEN_CHARGE = {**_shared.NO_PER_TOKEN_CHARGE, "codex": "ChatGPT plan"}


def provider_prices(provider: str) -> Dict[str, "_shared.Price"]:
    """{model: Price} for one of IDT's providers ("claude" or "openai"), each
    model's price in force now, models kept only for old workspaces included
    (``Price.kept_for_old_records``). Empty for any other provider. A model
    whose every price has ended is left out, as :func:`rates_for` prices it."""
    out = {}
    for model in _shared.table().get(_TABLE_PROVIDER.get(provider, ""), {}):
        price = _shared.rates_for(model, exact=True)
        if price is not None:
            out[model] = price
    return out


def kept_for_old_workspaces() -> frozenset:
    """Models priced only so old workspaces described with them can still be
    costed: their providers no longer offer them."""
    return frozenset(model for table in _shared.table().values()
                     for model, periods in table.items()
                     if any(p.kept_for_old_records for p in periods))


def rates_for(model: str) -> Optional[Tuple[float, float]]:
    """(input, output) per million tokens now, or None. A dated snapshot such
    as "gpt-5-mini-2025-08-07" is priced as its model."""
    price = _shared.rates_for(model or "")
    return None if price is None else (float(price.input), float(price.output))


def flat_prices() -> Dict[str, Tuple[float, float]]:
    """{model_id: (input, output)} across every provider, read-only, for
    tests and scripts. Pricing goes through :func:`rates_for`."""
    return {model: (float(p.input), float(p.output))
            for provider in _TABLE_PROVIDER for model, p in provider_prices(provider).items()}


def no_charge_note(provider: str, model: str) -> str:
    """Why a provider/model has no per-token price, or "" if it should have one.
    ``provider`` is the canonical name (registry's capabilities_for(...).provider)."""
    from .providers.ollama import is_cloud_model

    note = NO_PER_TOKEN_CHARGE.get(provider, "")
    if provider in ("ollama", "ollama cloud") and is_cloud_model(model or ""):
        note = "Ollama plan"
    return note


def _tokens(value) -> int:
    """A token count app-kit accepts: a whole number, 0 or more. Workspaces
    hold None for a provider that reports nothing, and JSON can give 12.0."""
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def cost_of(model: str, input_tokens, output_tokens, *, one_request: bool = True
            ) -> Optional[float]:
    """What this many tokens cost in US dollars, or None when the model has no
    price. ``one_request=False`` is for counts added up over many
    descriptions: they're charged the standard rates, since a long-context
    rate applies to one long prompt, never to a sum of short ones."""
    try:
        cost = _shared.estimate(model or "", _tokens(input_tokens), _tokens(output_tokens),
                                long_context=None if one_request else False)
    except _shared.Unpriced:
        return None
    return float(cost)


class CostMeter:
    """A batch's running cost, like a taxi meter: add each described picture
    as it finishes, read the total any time.

    Each picture is priced once, when it's added. Re-pricing every picture on
    every progress update grew with the square of the batch, about 0.2 s of
    blocked UI per picture late in a 7,000-picture batch (#451 review).
    Provider names are made canonical, so "anthropic" and "claude" price alike.
    """

    def __init__(self):
        self.cost = 0.0
        self.priced = 0
        self.note = ""          # why nothing could be priced, if so

    def add(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        from .providers.registry import capabilities_for

        canonical = capabilities_for(provider or "").provider
        c, n = estimate(canonical, model or "", input_tokens, output_tokens)
        if c is None:
            self.note = self.note or n
            return
        self.cost += c
        self.priced += 1

    def reading(self) -> dict:
        """{"cost", "avg", "note"}: cost and avg are None when nothing was
        priced, and note then says why."""
        if not self.priced:
            return {"cost": None, "avg": None, "note": self.note}
        return {"cost": self.cost, "avg": self.cost / self.priced, "note": ""}


def running_cost(records) -> dict:
    """The meter's reading for a list of records (dicts with provider, model,
    input, output). For a batch in progress use CostMeter, which keeps the
    total as it goes."""
    meter = CostMeter()
    for r in records:
        meter.add(r.get("provider", ""), r.get("model", ""), r.get("input", 0), r.get("output", 0))
    return meter.reading()


def format_dollars(amount) -> str:
    """A cost, read aloud easily: under a dollar in cents, from a dollar up in
    dollars and cents. app-kit's ``cost_words`` in IDT's ``FIGURES`` style.

    "0.096 cents", "2.1 cents", "62 cents", "$1.24", "$1,234.50". Under ten
    cents it keeps two significant figures, so a real cost is never rounded
    to nothing, and below 0.0001 cents it says "less than 0.0001 cents" (IDT's
    own version said "6e-05 cents" for 0.00006 cents, #556). All in cents
    under a dollar so the batch window's lines can be compared by ear: it read
    "Estimated Cost So Far: $0.02" beside "Average Cost per Image: 0.11
    cents", which sounded as if they didn't add up (11/19/2026; it was 2.1
    cents over 19 pictures).
    """
    return _shared.cost_words(amount, style=_shared.FIGURES)


def estimate(provider: str, model: str, input_tokens: int, output_tokens: int):
    """(cost or None, note) for one request's tokens.

    note is "" when there's a cost, else the reason there isn't one:
    "no charge", "Ollama plan", "your plan" (Claude Code), "ChatGPT plan" (Codex)
    or "no price".
    """
    note = no_charge_note(provider, model)
    if note:
        return None, note
    cost = cost_of(model, input_tokens, output_tokens)
    if cost is None:
        return None, "no price"
    return cost, ""
