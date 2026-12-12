"""Bind the reused SE-lib providers to the shared application model settings."""
from contextlib import asynccontextmanager
import os
from pathlib import Path

from .pm.providers.deepseek import DeepSeekProvider
from .pm.providers.fixture import TestFixtureProvider
from .pm.types import ModelLimits, ProviderResponse
from .se_contracts import PlanningMode
from .se_contracts.constants import MAX_OUTPUT_TOKENS, TOKEN_RESERVE_PER_RUN

FIXTURES = {p.stem: p for p in Path(__file__).with_name("fixtures").glob("*.json")}

#: Test-only: run REAL planning from a fixture so a frozen REAL plan (and thus the
#: execution stage) is reachable without an online model key.
OFFLINE_REAL_ENV = "FLOWSTUDIO_PLANNING_OFFLINE_FIXTURE"


class OfflineRealFixtureProvider(TestFixtureProvider):
    mode = PlanningMode.REAL

    @property
    def fixture_id(self):
        return None


def offline_real_fixture():
    return os.getenv(OFFLINE_REAL_ENV, "").strip()


@asynccontextmanager
async def open_provider(settings, mode, fixture_id):
    offline_real = offline_real_fixture()
    selected = offline_real if mode == "REAL" else fixture_id
    if mode == "TEST" or (mode == "REAL" and offline_real and fixture_id is None and selected in FIXTURES):
        reply = ProviderResponse(content=FIXTURES[selected].read_text(encoding="utf-8"), finish_reason="stop")
        cls = OfflineRealFixtureProvider if mode == "REAL" else TestFixtureProvider
        yield cls(fixture_id=selected, fixtures={selected: reply})
    else:
        limits = {settings.planning_model: ModelLimits(TOKEN_RESERVE_PER_RUN, MAX_OUTPUT_TOKENS)}
        async with DeepSeekProvider(api_key=settings.api_key, allowed_models=limits) as provider:
            yield provider
