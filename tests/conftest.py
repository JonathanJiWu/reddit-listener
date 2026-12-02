from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

SMALL_THREAD = """\
title: Should I pay off my 4% car loan early or invest the money?
subreddit: personalfinance
author: careful_saver
score: 812
created: 2026-11-20T14:00:00Z
flair: Debt

I have $9,000 left on a car loan at 4% APR. I also have an emergency fund of 6 months.
Should I throw my $10k bonus at the loan or put it in an index fund?

EDIT: I'm 29 and already max my 401k match.
---
c1 index_ian 950 | Invest it. Broad index funds have historically averaged more than 4% a year, see [this chart](https://example.com/returns).
  c2 careful_saver 300 | Even after inflation?
    c3 index_ian 280 | Yes, the long-run real return is around 7%, though nothing is guaranteed.
  c4 cautious_carla 120 | > Broad index funds have historically averaged more than 4%
                        |
                        | Past returns aren't a promise. Over 5 years you can easily lose money.
c5 debtfree_dan 640 {edited} | Pay it off. A guaranteed 4% return is nothing to sneeze at, and you'll sleep better.
  c6 index_ian 90 | Sleeping better is valid but it's an emotional argument.
  c7 planner_pat 210 | I'm a financial planner. At 4% it's honestly close to a coin flip; I'd split it.
c8 AutoModerator 1 {sticky,mod} | Please remember the rules. I am a bot, and this action was performed automatically.
c9 [deleted] 12 {deleted} | [deleted]
  c10 split_sam 45 | Whatever they said, splitting 50/50 is what I did and it felt great.
c11 lol_larry 3 | lol just buy crypto
"""


@pytest.fixture
def small_thread_text() -> str:
    return SMALL_THREAD


@pytest.fixture
def small_bundle(small_thread_text):
    from listener.reddit.fixtures import fixture_bundle

    return fixture_bundle(small_thread_text, default_post_id="pf1")


@pytest.fixture
def small_snapshot(small_bundle):
    from listener.reddit.normalize import normalize_bundle

    return normalize_bundle(small_bundle)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    from listener.config import get_settings

    env = {
        "LISTENER_DATA_DIR": str(tmp_path / "data"),
        "LISTENER_LLM": "heuristic",
        "LISTENER_TTS": "tone",
        "LISTENER_PUBLIC_URL": "http://testserver",
    }
    for key in list(os.environ):
        if key.startswith("LISTENER_") or key == "ANTHROPIC_API_KEY":
            monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    s = get_settings()
    s.ensure_dirs()
    return s


@pytest.fixture
def store(settings):
    from listener.store import Store

    st = Store(settings.db_path, settings.data_dir)
    yield st
    st.close()
