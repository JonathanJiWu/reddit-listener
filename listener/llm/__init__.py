"""Analysis engines: Claude (via the Anthropic API) and an offline heuristic engine."""

from __future__ import annotations

from listener.config import Settings
from listener.llm.base import Engine


def get_engine(settings: Settings) -> Engine:
    if settings.engine_name() == "anthropic":
        from listener.llm.claude import ClaudeEngine

        return ClaudeEngine(settings)
    from listener.llm.heuristic import HeuristicEngine

    return HeuristicEngine()
