"""Regression scenarios from the second review of PR #1."""

import pytest

from src.config import Settings
from src.cover_letter import CoverLetterGenerator
from src.db import Database
from src.filters import VacancyFilter
from src.pipeline import VacancyPipeline


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    # Production environment bindings must not participate in tests.
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
        monkeypatch.delenv(field, raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.fixture
async def pipe(tmp_path):
    c = Settings(_env_file=None, app_mode="approved_apply", resume_ref="r")
    async with Database(tmp_path / "test.db") as db:
        yield VacancyPipeline(
            db=db,
            settings=c,
            vacancy_filter=VacancyFilter.from_yaml(c.resolved_filters_path),
            cover_letter_gen=CoverLetterGenerator(c.resolved_profile_path),
        )
