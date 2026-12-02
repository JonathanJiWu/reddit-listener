"""Approximate list prices per million tokens, keyed by model family.

Prices change; these are December 2026 figures used for estimates and per-stage cost logs.
Override with LISTENER_PRICE_<FAMILY>="input,output" (USD per million tokens).
"""

from __future__ import annotations

import os

PRICES = {  # family: (input, output) USD per million tokens
    "opus": (4.0, 20.0),
    "sonnet": (2.0, 10.0),
    "haiku": (0.10, 0.50),
}
CACHE_READ_FACTOR = {"opus": 0.05, "sonnet": 0.05, "haiku": 0.10}
CACHE_WRITE_FACTOR = 1.25
BATCH_FACTOR = 0.5


def family(model: str | None) -> str:
    name = (model or "").lower()
    for fam in PRICES:
        if fam in name:
            return fam
    return "opus"


def prices(model: str | None) -> tuple[float, float]:
    fam = family(model)
    override = os.environ.get(f"LISTENER_PRICE_{fam.upper()}")
    if override:
        try:
            inp, out = (float(x) for x in override.split(","))
            return inp, out
        except ValueError:
            pass
    return PRICES[fam]


def cost(model: str | None, *, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0,
         batch: bool = False) -> float:
    inp, out = prices(model)
    fam = family(model)
    usd = (input_tokens * inp + output_tokens * out + cache_read * inp * CACHE_READ_FACTOR[fam]
           + cache_write * inp * CACHE_WRITE_FACTOR) / 1_000_000
    return round(usd * (BATCH_FACTOR if batch else 1.0), 6)


def estimate(model: str | None, *, input_tokens: int, output_tokens: int, cached_fraction: float = 0.0) -> float:
    cached = int(input_tokens * cached_fraction)
    return cost(model, input_tokens=input_tokens - cached, output_tokens=output_tokens, cache_read=cached)
