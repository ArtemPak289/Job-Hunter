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
