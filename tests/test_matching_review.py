import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import Settings
from src.matching import evaluate
from tests.test_review import vacancy


@pytest.mark.parametrize(
    "title",
    [
        "Sales manager Java",
        "Junior Sales Specialist",
        "Ведущий Java разработчик",
        "Старший Java разработчик",
        "Менеджер по продажам",
    ],
)
async def test_irrelevant_role_cannot_score_with_java_in_body(pipe, title):
    v = vacancy(title=title)
    m = evaluate(v, pipe.gen.load_profile(), pipe.filters, pipe.c)
    assert m["reject"] and m["score"] == 0


@pytest.mark.parametrize(
    "text",
    [
        "not available in Uzbekistan",
        "Applicants from Uzbekistan are not eligible",
        "кандидатов из Узбекистана не рассматриваем",
    ],
)
async def test_explicit_geo_exclusions(pipe, text):
    v = vacancy(raw_text="Java Spring Boot " + text, eligible=None)
    m = evaluate(v, pipe.gen.load_profile(), pipe.filters, pipe.c)
    assert "location excluded" in m["reject"]


async def test_profile_negation_cannot_become_evidence(pipe, tmp_path):
    file = tmp_path / "profile.md"
    file.write_text(
        "Skills: Java, Spring Boot\nNo experience with Kafka\nInterested in AWS\nНе работал с Docker"
    )
    pipe.gen.profile_path = file
    v = vacancy(raw_text="Java Kafka AWS Docker")
    m = evaluate(v, pipe.gen.load_profile(), pipe.filters, pipe.c)
    assert m["matched"] == ["Java"]
    assert m["missing"] == ["AWS", "Docker", "Kafka"]
    result = await pipe.gen.compose(v, m, pipe.db, pipe.c)
    assert "Kafka" not in result[0]


async def test_preferred_gaps_and_explanation(pipe):
    v = vacancy(preferred=["PostgreSQL", "Rust"])
    m = evaluate(v, pipe.gen.load_profile(), pipe.filters, pipe.c)
    assert m["missing_preferred"] == ["Rust"]
    assert "PostgreSQL" in m["matched"]
    assert "Rust" in m["explanation"]


async def test_budget_and_cache_across_candidates(pipe):
    c = Settings(
        _env_file=None, llm_daily_budget_usd="0.09", llm_request_cost_cap_usd="0.05"
    )
    pipe.gen.provider = SimpleNamespace(
        name="mock", generate=AsyncMock(return_value=json.dumps(["Java"]))
    )
    for k in ("1", "2"):
        v = vacancy(k, company="Example " + k)
        await pipe.gen.compose(v, {"matched": ["Java"]}, pipe.db, c)
    pipe.gen.provider.generate.assert_awaited_once()


async def test_concurrent_content_cache(pipe):
    import asyncio

    async def answer(*args):
        await asyncio.sleep(0.03)
        return '["Java"]'

    pipe.gen.provider = SimpleNamespace(
        name="mock", generate=AsyncMock(side_effect=answer)
    )
    await asyncio.gather(*(pipe.process(vacancy(str(n))) for n in range(3)))
    pipe.gen.provider.generate.assert_awaited_once()


async def test_stale_profile_blocks_connector(pipe, tmp_path):
    from tests.test_review import adapter

    file = tmp_path / "profile.md"
    file.write_text("Skills: Java Spring Boot")
    pipe.gen.profile_path = file
    pipe.c.profile_path = str(file)
    pipe.c.dry_run = False
    assert await pipe.process(vacancy())
    assert await pipe.apps.approve(1, 1)
    file.write_text("Skills: Go")
    con = adapter()
    await pipe.apps.apply(1, 1, con)
    con.submit.assert_not_awaited()


@pytest.mark.parametrize(
    "base",
    ["https://", "https://api.example/#fragment", "https://name@api.example/path"],
)
def test_invalid_model_endpoint(base):
    with pytest.raises(ValueError):
        Settings(_env_file=None, openai_base_url=base)
