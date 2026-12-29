from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.sources.tg_folder import MonitoredChat, TGFolderListener
from tests.test_review import vacancy


@pytest.mark.parametrize(
    "title",
    [
        "Подборка для джунов",
        "Подборка вакансий",
        "Ищу работу Java Developer",
        "Ish joyi kerak, loyiha va buyurtmalar ham qabul qilaman",
        "Java developer • open to work",
        "Иш жойи керак",
        "Java-разработчик с релокацией в Сербию",
        "Курс по Java",
        "Aston",
        "Junior Java Engineer\nTajriba: 5 yil",
    ],
)
async def test_no_noise_before_generation(pipe, title):
    pipe.gen.compose = AsyncMock()
    pipe.send_card = AsyncMock()
    await pipe.process(vacancy(source="tg", title=title))
    pipe.gen.compose.assert_not_awaited()
    pipe.send_card.assert_not_awaited()


async def test_uzbek_fields_role_and_grounded_letter(pipe):
    tg = TGFolderListener(pipe.c, pipe.process, pipe.db)
    msg = SimpleNamespace(id=42, date=datetime.now(UTC))
    await tg.consume(
        MonitoredChat(-100553, "Example"),
        msg,
        "Aston\n💼 Lavozim: Junior Java dasturchi\n🏢 Kompaniya: Example\n📍 Manzil: Toshkent\nOylik: 500 USD\nIsh turi: Masofaviy\nTalablar: Java, Kafka",
    )
    v = await pipe.db.get_vacancy(1)
    assert (v.title, v.company, v.salary, v.url) == (
        "Junior Java dasturchi",
        "Example",
        "500 USD",
        "https://t.me/c/553/42",
    )
    assert "Здравствуйте" in v.cover_letter and "Example" in v.cover_letter
    assert "Kafka" not in v.cover_letter and "Java 21" in v.cover_letter
    assert len(v.cover_letter.split()) < 65


async def test_location_policy(pipe):
    v = vacancy(location="Belgrade", work_format="On-site", eligible=None)
    assert not await pipe.process(v)
    pipe.c.allow_relocation = True
    assert await pipe.process(
        vacancy("2", location="Belgrade", work_format="On-site", eligible=None)
    )
    pipe.c.allow_relocation = False
    assert await pipe.process(
        vacancy("3", location="Belgrade", work_format="Remote", eligible=None)
    )


async def test_recover_old_roundup_without_repeating_good_cards(pipe):
    await pipe.process(vacancy(source="tg"))
    await pipe.process(vacancy("2"))
    await pipe.db.conn.execute("""UPDATE workflow SET evaluation=json_set(evaluation,'$.version',2),delivery='sent',
       raw=CASE WHEN id=1 THEN json_set(raw,'$.title','Подборка вакансий') ELSE raw END""")
    await pipe.recover()
    assert [
        tuple(r)
        for r in await pipe.db.rows("SELECT phase,delivery FROM workflow ORDER BY id")
    ] == [("filtered", "idle"), ("done", "sent")]
    assert len(await pipe.db.rows("SELECT * FROM letters")) == 2


async def test_translate_by_monitored_id_only(pipe):
    from telethon.tl.types import TextWithEntities
    from telethon.tl.types.messages import TranslateResult

    from src.translation import Translator

    tg = TGFolderListener(pipe.c, pipe.process, pipe.db)
    tg.authorized = True
    tg._monitored_chats = {-100553: MonitoredChat(-100553, "Example")}
    tg._client = AsyncMock(
        return_value=TranslateResult([TextWithEntities("Требуется разработчик", [])])
    )
    translator = Translator(pipe.db, pipe.c, tg, None)
    job = vacancy("-100553:42", "tg", raw_text="Dasturchi kerak")
    for _ in range(2):
        assert await translator.russian(job) == "Требуется разработчик"
    tg._client.assert_awaited_once()
    req = tg._client.call_args.args[0]
    assert (req.to_lang, req.peer, req.id, req.text) == ("ru", -100553, [42], None)
    job.external_id = "-100333:42"
    assert not await translator.russian(job)
    tg._client.assert_awaited_once()
    job.external_id = "-100553:42"
    job.raw_text += "!"
    tg._client.side_effect = TimeoutError("private")
    assert not await translator.russian(job)
    assert "private" not in await pipe.db.value("translation")
    assert not await translator.russian(job)
    assert tg._client.await_count == 2


async def test_llm_translation_opt_in_limits_and_sanitization(pipe):
    from src.translation import Translator

    provider = SimpleNamespace(
        generate=AsyncMock(return_value='{"ru":"Ищем разработчика Java"}')
    )
    tr = Translator(pipe.db, pipe.c, None, provider)
    v = vacancy(raw_text="Dasturchi kerak @contact https://job.example 998555555555")
    assert not await tr.russian(v)
    provider.generate.assert_not_called()
    pipe.c.translate_uz_with_llm = True
    pipe.c.llm_daily_requests = 2
    assert await tr.russian(v) == "Ищем разработчика Java"
    assert "contact" not in provider.generate.call_args.args[1]
    assert "job.example" not in provider.generate.call_args.args[1]
    assert "998" not in provider.generate.call_args.args[1]
    provider.generate.return_value = "[]"
    v.raw_text += " updated"
    assert not await tr.russian(v)
    assert not await tr.russian(v)
    assert provider.generate.await_count == 2


async def test_reserve_model_budget_for_uzbek_translation(pipe):
    from src.translation import Translator

    pipe.c.translate_uz_with_llm = True
    pipe.c.llm_daily_requests = 1
    provider = SimpleNamespace(
        name="mock", generate=AsyncMock(return_value='{"ru":"Нужен разработчик Java"}')
    )
    pipe.gen.provider = provider
    await pipe.process(vacancy())
    provider.generate.assert_not_awaited()
    tr = Translator(pipe.db, pipe.c, None, provider)
    assert (
        await tr.russian(vacancy("2", title="Java dasturchi kerak"))
        == "Нужен разработчик Java"
    )


async def test_other_stack_and_multiple_roles(pipe):
    assert not await pipe.process(vacancy(title="Junior Python developer"))
    assert not await pipe.process(
        vacancy(
            "2", "tg", post_links=["https://hh.ru/vacancy/1", "https://hh.ru/vacancy/2"]
        )
    )
    assert await pipe.process(vacancy("3", raw_text="Java. No relocation required."))


@pytest.mark.parametrize(
    "url",
    [
        "https://:pass@hh.uz/vacancy/12",
        "https://t.me/jobs/42\n",
        "https://www.linkedin.com.evil.example/jobs/view/5",
        "https://example.com/?to=https://hh.ru/vacancy/3",
    ],
)
def test_no_unverified_link_buttons(url):
    from src.presentation import source_buttons

    assert not source_buttons([url])
