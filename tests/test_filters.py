from __future__ import annotations

from pathlib import Path

import pytest

from src.filters import VacancyFilter

DEFAULT_FILTERS_PATH = Path(__file__).resolve().parent.parent / "filters.yaml"


@pytest.fixture
def vf() -> VacancyFilter:
    return VacancyFilter.from_yaml(DEFAULT_FILTERS_PATH)


@pytest.mark.parametrize(
    ("title", "raw_text"),
    [
        ("Junior Java Developer", "Spring Boot, PostgreSQL, Docker"),
        ("Java Backend разработчик (1-3 года)", "Java 17/21, Camunda, BPMN"),
        ("Intern Go Developer", "Gin, MongoDB, Docker"),
        ("Golang разработчик (Junior/Middle)", "Микросервисы, PostgreSQL"),
        ("Стажёр Backend", "Стек: Spring Boot, Redis"),
        ("Бэкенд-разработчик", "Пишем сервисы на Go и PostgreSQL"),
        ("Middle Backend Engineer", "Java 21, Spring Boot, опыт 1-3 года"),
    ],
)
def test_positive_matches(vf: VacancyFilter, title: str, raw_text: str) -> None:
    result = vf.evaluate(title=title, raw_text=raw_text)
    assert result.matched is True, f"Expected match for {title!r}, got {result.reason}"
    assert result.matched_keywords


@pytest.mark.parametrize(
    "title",
    [
        "Senior Java Developer",
        "Java Team Lead",
        "Tech Lead Backend",
        "Staff Software Engineer (Go)",
        "Principal Backend Engineer",
        "Solutions Architect (Java)",
        "Программист 1C",  # Latin C
        "Разработчик 1С:Предприятие",  # Cyrillic С
        "Frontend Developer (React)",
        "Vue.js Developer",
        "Flutter Mobile Developer",
        "iOS Developer",
        "Android Kotlin Developer",
        "PHP Backend Developer",
        "Ruby on Rails Developer",
        "QA Manual Engineer",
        "Manual QA Specialist",
        "Младший IT-рекрутер",
        "Technical Recruiter",
        "HR Specialist",
        "Системный аналитик",
        "Data Analyst",
        "Продукт-менеджер",
        "Project Manager",
        "SEO - специалист",
        "Технический писатель",
        "Technical Writer",
        "Преподаватель IT-дисциплин",
        "Учитель информатики",
        "Support teacher",
        "Стажер .NET-разработчик",
        "ASP.NET Developer",
        "C# Developer",
        "Data Engineer",
        "Middle QA Engineer",
        "QA Engineer Java",
        "Инженер-тестировщик Java",
        "Инженер по тестированию Java",
        "SDET Engineer",
        "Junior Software Development Engineer in Test",
        "Fullstack-разработчик",
        "Full-Stack Engineer",
        "Разработчик игр",
        "Game Developer",
        "Специалист по построению бизнес-процессов",
        "BPM-аналитик",
    ],
)
def test_exclude_title_keywords(vf: VacancyFilter, title: str) -> None:
    result = vf.evaluate(title=title, raw_text="Java Spring Boot Go Backend")
    assert result.matched is False
    assert result.reason.startswith("excluded_title:")


def test_exclude_keywords_in_body_do_not_reject(vf: VacancyFilter) -> None:
    result = vf.evaluate(
        title="Junior Java Developer",
        raw_text=(
            "Mentorship from a Senior engineer and Lead architect. "
            "You will collaborate with Frontend React and iOS/Android teams. "
            "Stack: Java 21, Spring Boot, Camunda."
        ),
    )
    assert result.matched is True


def test_word_boundaries_prevent_false_positives(vf: VacancyFilter) -> None:
    # "Java" must NOT match "JavaScript"
    js_res = vf.evaluate(
        title="Junior JavaScript Developer", raw_text="Node.js, Express, MongoDB"
    )
    assert js_res.matched is False

    # "Go" must NOT match substrings like MongoDB, Django, Google, Algorithm
    mongo_res = vf.evaluate(
        title="Python Developer", raw_text="Django, MongoDB, Google Cloud, Algorithms"
    )
    assert mongo_res.matched is False


def test_go_case_sensitive_in_body_only(vf: VacancyFilter) -> None:
    # Lowercase English verb "go" in body should NOT match
    verb_res = vf.evaluate(
        title="Support Specialist",
        raw_text="Ready to go fast with SQL and Excel dashboards.",
    )
    assert verb_res.matched is False

    # Capitalized "Go" in body SHOULD match
    cap_res = vf.evaluate(
        title="Software Engineer",
        raw_text="Our services are written in Go and PostgreSQL.",
    )
    assert cap_res.matched is True
    assert "Go" in cap_res.matched_keywords

    # Lowercase "go" in title still matches case-insensitively
    title_res = vf.evaluate(title="junior go developer", raw_text="docker, postgres")
    assert title_res.matched is True


def test_hh_experience_filtering(vf: VacancyFilter) -> None:
    assert (
        vf.matches("Java Developer", "Spring Boot", experience="noExperience") is True
    )
    assert (
        vf.matches("Java Developer", "Spring Boot", experience="between1And3") is True
    )
    assert (
        vf.matches("Java Developer", "Spring Boot", experience="between3And6") is False
    )
    assert vf.matches("Java Developer", "Spring Boot", experience="moreThan6") is False
    # TG vacancies have experience=None
    assert vf.matches("Java Developer", "Spring Boot", experience=None) is True


def test_max_required_years_distinguishes_company_age(vf: VacancyFilter) -> None:
    # Explicit high requirement -> rejected
    high_ru = vf.evaluate(
        title="Java Backend Developer",
        raw_text="Требования: опыт работы от 5 лет, Spring Boot, PostgreSQL.",
    )
    assert high_ru.matched is False
    assert high_ru.reason.startswith("experience_too_high:")

    high_en = vf.evaluate(
        title="Backend Engineer (Go)",
        raw_text="Requirements: 4+ years of experience with Golang and Docker.",
    )
    assert high_en.matched is False
    assert high_en.reason.startswith("experience_too_high:")

    # 1-3 years range -> accepted (lower bound = 1)
    range_ru = vf.evaluate(
        title="Java Developer",
        raw_text="Опыт работы от 1 до 3 лет. Стек: Java 17, Spring Boot.",
    )
    assert range_ru.matched is True

    # Company age "на рынке более 10 лет" -> accepted!
    company_age = vf.evaluate(
        title="Junior Java Developer",
        raw_text="Наша компания на рынке более 10 лет. Стек: Java 21, Spring Boot.",
    )
    assert company_age.matched is True


def test_custom_yaml_and_reload(tmp_path: Path) -> None:
    cfg = tmp_path / "custom_filters.yaml"
    cfg.write_text(
        "include:\n  - Rust\nexclude_title:\n  - Intern\n",
        encoding="utf-8",
    )
    custom = VacancyFilter.from_yaml(cfg)
    assert custom.matches("Junior Rust Developer", "") is True
    assert custom.matches("Java Developer", "") is False
    assert custom.matches("Intern Rust Developer", "") is False

    # Update YAML and reload without recreating instance
    cfg.write_text(
        "include:\n  - Kotlin\nexclude_title: []\n",
        encoding="utf-8",
    )
    custom.reload()
    assert custom.matches("Junior Rust Developer", "") is False
    assert custom.matches("Junior Kotlin Backend", "") is True


def test_no_false_exclusion_on_substrings(vf: VacancyFilter) -> None:
    # "миграция" must NOT trigger "игр"
    assert vf.matches("Java разработчик (миграция сервисов)", "Spring Boot") is True
    # "Chrome" / "Thread" must NOT trigger "hr"
    assert vf.matches("Java Threading Engineer", "Java 21") is True
    # "internet" must NOT trigger ".net"
    assert vf.matches("Java internet services developer", "Spring Boot") is True


def test_dev_title_indicator_required_for_bpmn_and_backend(vf: VacancyFilter) -> None:
    # BPMN / Backend in body without dev indicator in title -> rejected
    non_dev_bpmn = vf.evaluate(
        title="Стажёр Отдела проектирования",
        raw_text="Моделирование процессов в BPMN и взаимодействие с Backend командой.",
    )
    assert non_dev_bpmn.matched is False
    assert non_dev_bpmn.reason == "missing_dev_title_indicator"

    # Non-dev role with "Backend" in title is still fine if it IS a dev indicator
    assert vf.matches("Стажёр Backend", "Spring Boot, Redis") is True
    assert vf.matches("Backend-разработчик", "PostgreSQL, Docker") is True
    assert vf.matches("BPM-инженер", "BPMN 2.0, Camunda") is True
    assert vf.matches("Инженер по автоматизации процессов", "BPMN, Camunda") is True

    # Non-gated keywords (Java, Spring Boot) still match even without dev title indicator
    assert vf.matches("Специалист ИТ", "Java 21, Spring Boot, PostgreSQL") is True
