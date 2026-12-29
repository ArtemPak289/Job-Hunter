import pytest

from src.contacts import contacts, recipient_link
from src.presentation import description
from src.sources.hh_poller import HHPoller
from tests.test_review import vacancy


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            "Присылайте резюме на jobs+java@example.org или @Anna_HR.",
            ["jobs+java@example.org", "@Anna_HR"],
        ),
        (
            "Murojaat uchun:\nhttps://t.me/tech_hiring\nKanalimiz @ourchannel",
            ["@tech_hiring"],
        ),
        ("Bog‘lanish: +998 (90) 123-45-67", ["+998901234567"]),
        ("Алоқа: @java_jobs, @java_jobs. Резюме юборинг", ["@java_jobs"]),
        ("Send CV to team@example.org\nSubscribe @some_channel", ["team@example.org"]),
        ("HR: @alice_hr · t.me/Alice_HR\nПо рекламе: @sell_ads", ["@alice_hr"]),
        ("📩@Hiring_team", ["@Hiring_team"]),
        ("@project_hr", ["@project_hr"]),
        ("careers@corp.example", ["careers@corp.example"]),
        (
            "Java разработчик\nЗарплата 10 000 000 сум\nПодписывайтесь на @devnews\nhttps://t.me/post/123",
            [],
        ),
        (
            "Telegram: @devjobs\nКонтакт: https://t.me/devjobs/25\nОтклик: https://t.me/share",
            [],
        ),
        (
            "CV: https://example.org/?contact=@fake_dev https://t.me.evil.example/wrong",
            [],
        ),
        ("HR: https://t.me/c/998123456789/12", []),
    ],
)
def test_contacts_are_not_arbitrary_mentions(body, expected):
    raw = vacancy(source="tg", url="https://t.me/devjobs/42", raw_text=body)
    assert contacts(raw) == expected


def test_structured_hh_contacts_are_separate_from_description():
    v = HHPoller.normalize(
        "43",
        {
            "id": "43",
            "name": "Java Engineer",
            "description": "<p>Java</p>",
            "contacts": {
                "email": "jobs@example.org",
                "phones": [
                    {"country": "998", "city": "90", "number": "123-45-67"},
                    None,
                ],
            },
        },
    )
    assert contacts(v) == ["jobs@example.org", "+998901234567"]
    assert v.raw_text == "Java"
    text = description(v, [v.url])
    assert "https://hh.ru/vacancy/43" in text and "jobs@example.org" in text
    assert text.endswith("\n\nJava")


def test_no_link_or_contact_means_no_invented_destination():
    v = vacancy(url=None, raw_text="Junior Java Developer")
    assert (
        description(v, ["https://example.org/?to=https://t.me/other/8"]) == v.raw_text
    )
    assert recipient_link("Резюме", "mailto:apply@example.org") == "apply@example.org"
    assert not recipient_link("Подпишись на канал", "https://t.me/some_channel")
    assert not recipient_link("Apply", "https://example.com/?next=https://t.me/hr_team")
    assert not recipient_link("Send CV", "https://t.me/hr_team/24")
    assert not recipient_link("Apply", "mailto:@somebody")


@pytest.mark.parametrize(
    "title", ["Junior Java Developer ", "Младший разработчик Java ", "𐐀" * 69]
)
async def test_letter_budget_long_profile_facts_and_titles(pipe, tmp_path, title):
    fact = "Java " * 150
    path = tmp_path / "profile.md"
    path.write_text(f"## Skills\nJava\n- {fact}\n<!-- letter|Java|{fact}|{fact} -->")
    pipe.gen.profile_path = path
    v = vacancy(title=(title * 8)[:70], company="𐐂" * 70)
    for refreshed in (False, True):
        text, *_ = await pipe.gen.compose(
            v, {"matched": ["Java"]}, pipe.db, pipe.c, refreshed
        )
        assert 0 < len(text.encode("utf-16-le")) <= 512
        assert text.endswith((".", "?"))
        assert fact not in text


def test_hh_link_label_must_identify_an_application():
    v = HHPoller.normalize(
        "42",
        {
            "id": "42",
            "name": "Java",
            "description": '<a href="mailto:dev@example.org">Отправить резюме</a> <a href="https://t.me/ads_team">Реклама</a>',
            "contacts": {"email": "@not_email", "phones": [{"number": "123456789012"}]},
        },
    )
    assert contacts(v) == ["dev@example.org"]
    assert "dev@example.org" not in v.raw_text


def test_ignore_unsafe_or_embedded_contact_fields():
    v = vacancy(
        contacts=[
            '@name"><i>Bad</i>',
            "https://t.me/hr_team?start=link",
            "mailto:hr@example.org?cc=test@example.org",
            "https://t.me/share/url",
            "user@example.org\nTEXT",
            "123",
        ]
    )
    assert contacts(v) == []
