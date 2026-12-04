"""Bind the reused SE-lib providers to the shared application model settings."""
from contextlib import asynccontextmanager
from pathlib import Path

from .pm.providers.deepseek import DeepSeekProvider
from .pm.providers.fixture import TestFixtureProvider
from .pm.types import ModelLimits, ProviderResponse
from .se_contracts.constants import MAX_OUTPUT_TOKENS, TOKEN_RESERVE_PER_RUN

FIXTURES = {p.stem: p for p in Path(__file__).with_name("fixtures").glob("*.json")}


@asynccontextmanager
async def open_provider(settings, mode, fixture_id):
    if mode == "TEST":
        reply = ProviderResponse(content=FIXTURES[fixture_id].read_text(encoding="utf-8"), finish_reason="stop")
        yield TestFixtureProvider(fixture_id=fixture_id, fixtures={fixture_id: reply})
    else:
        limits = {settings.planning_model: ModelLimits(TOKEN_RESERVE_PER_RUN, MAX_OUTPUT_TOKENS)}
        async with DeepSeekProvider(api_key=settings.api_key, allowed_models=limits) as provider:
            yield provider
