from __future__ import annotations

import asyncio
import logging
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal

import httpx

from src.config import Settings

logger = logging.getLogger(__name__)

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_REQ_HEADER_RE = re.compile(
    r"(?:требовани[яй]|ожидаем|стек|навыки|requirements|must\s+have|stack|qualifications|"
    r"what\s+you(?:'ll|\s+will)\s+(?:do|need)|задачи|обязанности)",
    re.IGNORECASE,
)

_DEFAULT_PROFILE_FALLBACK = (
    "Backend-разработчик (Java, Go), Ташкент.\n"
    "Стек: Java 17/21, Spring Boot, Camunda/BPMN, Go (Gin), PostgreSQL, MongoDB, Redis, "
    "Docker, SonarQube, Grafana, Linux.\n"
    "Опыт: стажировка Java Backend в ANORBANK (команда BNPL, июль–сентябрь 2026: обновление "
    "сервисов с Java 17 на 21, фичи в прод, генерация договоров рассрочки, поднятие покрытия "
    "юнит-тестами с 65% до 80% + интеграционные тесты, Camunda/BPMN, SonarQube, Grafana); "
    "разработка MVP на Go + MongoDB + Docker (Launch Lab / стартап); "
    "выпускник Java Backend трека School 21 (декабрь 2026)."
)

_SYSTEM_PROMPT_RU = (
    "Ты помогаешь кандидату написать короткое живое сопроводительное письмо для отклика "
    "на вакансию. Правила:\n"
    "- СТРОГО 3–5 предложений, обычный текст без Markdown, списков и кавычек вокруг письма.\n"
    "- Язык ответа: русский.\n"
    "- Никаких штампов и канцелярита: запрещены фразы вроде «меня зовут», «добрый день, меня "
    "заинтересовала ваша вакансия», «я целеустремлённый», «быстро обучаюсь», «стрессоустойчив», "
    "«буду рад стать частью вашей динамичной команды».\n"
    "- Подсвечивай ТОЛЬКО тот опыт и технологии из профиля кандидата, которые реально относятся "
    "к этой вакансии. Не выдумывай навыки, которых нет в профиле.\n"
    "- Пиши естественно и конкретно, как разработчик разработчику / техлиду."
)

_SYSTEM_PROMPT_EN = (
    "You help a candidate write a short, natural cover letter for a job application. Rules:\n"
    "- STRICTLY 3–5 sentences, plain text only, no Markdown, no bullet points, no quotes.\n"
    "- Language: English.\n"
    "- Zero clichés: avoid 'I am writing to express my interest', 'my name is', 'passionate', "
    "'fast learner', 'team player', 'dynamic environment', or 'I believe I am a great fit'.\n"
    "- Highlight ONLY experience and technologies from the candidate profile that directly match "
    "this specific vacancy. Never invent skills not present in the profile.\n"
    "- Keep it concise, grounded, and engineer-to-engineer."
)


def detect_language(title: str, raw_text: str) -> Literal["ru", "en"]:
    sample = f"{title}\n{raw_text}"
    cyr = len(_CYRILLIC_RE.findall(sample))
    lat = len(_LATIN_RE.findall(sample))
    total = cyr + lat
    if total == 0:
        return "ru"
    if cyr >= 15 or (cyr / total) >= 0.20:
        return "ru"
    return "en"


def extract_requirements_summary(raw_text: str, max_len: int = 380) -> str:
    if not raw_text:
        return ""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""

    # Try to capture lines starting from the first requirements/stack header
    selected: list[str] = []
    capturing = False
    for line in lines:
        if not capturing and _REQ_HEADER_RE.search(line):
            capturing = True
            selected.append(line)
            continue
        if capturing:
            if len(selected) >= 6:
                break
            selected.append(line)

    if not selected:
        # Fallback: take bullet points if present, else first few lines
        bullets = [ln for ln in lines if ln.startswith(("-", "•", "*", "—"))]
        selected = bullets[:5] if len(bullets) >= 2 else lines[:5]

    summary = "\n".join(selected).strip()
    if len(summary) > max_len:
        summary = summary[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    return summary


class LLMProvider(ABC):
    name: str

    @abstractmethod
    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
    ) -> str:
        """Generate plain text completion."""


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash-lite", timeout: float = 25.0) -> None:
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._timeout = timeout

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
    ) -> str:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            temperature=temperature,
            max_output_tokens=320,
        )
        response = await asyncio.wait_for(
            self._client.aio.models.generate_content(
                model=self._model,
                contents=user_prompt,
                config=config,
            ),
            timeout=self._timeout,
        )
        text = getattr(response, "text", None) or ""
        return text.strip()


class OpenAICompatibleProvider(LLMProvider):
    name = "openai"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o-mini",
        timeout: float = 25.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
    ) -> str:
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": 320,
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = response.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        content = (choices[0].get("message") or {}).get("content") or ""
        return str(content).strip()


def build_llm_provider(settings: Settings) -> LLMProvider | None:
    provider_name = settings.llm_provider
    if provider_name == "none":
        return None
    if provider_name == "gemini":
        if not settings.gemini_api_key.strip():
            logger.info("GEMINI_API_KEY not set — using template fallback for cover letters.")
            return None
        try:
            return GeminiProvider(
                api_key=settings.gemini_api_key.strip(),
                model=settings.gemini_model,
            )
        except Exception as exc:
            logger.warning("Failed to initialize Gemini provider: %s. Using template fallback.", exc)
            return None
    if provider_name == "openai":
        if not settings.openai_api_key.strip():
            logger.info("OPENAI_API_KEY not set — using template fallback for cover letters.")
            return None
        return OpenAICompatibleProvider(
            api_key=settings.openai_api_key.strip(),
            base_url=settings.openai_base_url,
            model=settings.openai_model,
        )
    logger.warning("Unknown LLM_PROVIDER=%r — using template fallback.", provider_name)
    return None


def _detect_stack_focus(text: str) -> tuple[bool, bool, bool, bool]:
    lower = text.lower()
    has_java = bool(re.search(r"\b(?:java|spring|jvm|kotlin|hibernate|maven|gradle)\b", lower))
    has_go = bool(re.search(r"\b(?:golang|gin|fiber|echo|goroutine)\b", lower)) or bool(
        re.search(r"(?<![A-Za-z])Go(?![A-Za-z])", text)
    )
    has_camunda = bool(re.search(r"\b(?:camunda|bpmn|zeebe|workflow)\b", lower))
    has_tests = bool(re.search(r"\b(?:junit|test|тест|coverage|покрыти|sonarqube|grafana)\b", lower))
    return has_java, has_go, has_camunda, has_tests


def _clean_letter(text: str) -> str:
    cleaned = text.strip().strip('"').strip("«»")
    cleaned = re.sub(r"\n{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


class CoverLetterGenerator:
    def __init__(
        self,
        profile_path: str | Path,
        provider: LLMProvider | None = None,
    ) -> None:
        self.profile_path = Path(profile_path)
        self.provider = provider
        self._profile_cache: str | None = None
        self._template_variant_counter = 0

    @property
    def provider_label(self) -> str:
        return self.provider.name if self.provider is not None else "template"

    def load_profile(self, *, refresh: bool = False) -> str:
        if self._profile_cache is not None and not refresh:
            return self._profile_cache
        if self.profile_path.exists():
            try:
                content = self.profile_path.read_text(encoding="utf-8").strip()
                if content:
                    self._profile_cache = content
                    return content
            except OSError as exc:
                logger.warning("Could not read profile at %s: %s", self.profile_path, exc)
        self._profile_cache = _DEFAULT_PROFILE_FALLBACK
        return self._profile_cache

    async def generate(
        self,
        *,
        title: str,
        company: str = "",
        raw_text: str = "",
        regenerate: bool = False,
    ) -> str:
        lang = detect_language(title, raw_text)
        profile = self.load_profile(refresh=regenerate)

        if self.provider is not None:
            system_prompt = _SYSTEM_PROMPT_RU if lang == "ru" else _SYSTEM_PROMPT_EN
            truncated_desc = raw_text[:2800].strip()
            variation = ""
            if regenerate:
                variation = (
                    "\nСделай альтернативную формулировку, отличающуюся от стандартного захода."
                    if lang == "ru"
                    else "\nWrite an alternative phrasing that feels distinct from a standard opener."
                )
            user_prompt = (
                f"Профиль кандидата:\n{profile}\n\n"
                f"Вакансия: {title}\n"
                f"Компания: {company or 'не указана'}\n"
                f"Описание:\n{truncated_desc}"
                f"{variation}"
            )
            try:
                raw_output = await self.provider.generate(
                    system_prompt,
                    user_prompt,
                    temperature=0.9 if regenerate else 0.65,
                )
                cleaned = _clean_letter(raw_output)
                if cleaned:
                    return cleaned
                logger.warning("LLM returned empty cover letter — falling back to template.")
            except Exception as exc:
                logger.warning("LLM cover letter generation failed (%s) — using template.", exc)

        return self._build_template(
            title=title,
            company=company,
            raw_text=raw_text,
            lang=lang,
            regenerate=regenerate,
        )

    def _build_template(
        self,
        *,
        title: str,
        company: str,
        raw_text: str,
        lang: Literal["ru", "en"],
        regenerate: bool,
    ) -> str:
        has_java, has_go, has_camunda, has_tests = _detect_stack_focus(f"{title}\n{raw_text}")
        if regenerate:
            self._template_variant_counter += 1
        variant = self._template_variant_counter % 2

        comp_ru = f" в {company}" if company else ""
        comp_en = f" at {company}" if company else ""

        if lang == "ru":
            if has_go and not has_java:
                if variant == 0:
                    return (
                        f"Увидел позицию {title}{comp_ru} — задачи на Go хорошо пересекаются "
                        "с моим последним опытом. Собирал MVP бэкенда на Go (Gin), MongoDB и Docker "
                        "в стартапе Launch Lab, а до этого прошёл стажировку Java Backend в ANORBANK "
                        "и заканчиваю backend-трек School 21. Привык писать тестируемый код и "
                        "доводить фичи до прода, буду рад коротко пообщаться по задачам команды."
                    )
                return (
                    f"Позиция {title}{comp_ru} близка к тому, с чем я работаю сейчас: "
                    "в Launch Lab делал MVP на Go (Gin), MongoDB и Docker, плюс есть продовый "
                    "опыт в бэкенд-команде ANORBANK (BNPL). Уверенно чувствую себя в Linux, Docker "
                    "и работе с БД, открыт к техническому созвону или тестовому заданию."
                )

            extras = []
            if has_camunda:
                extras.append("работал с Camunda/BPMN-процессами")
            if has_tests:
                extras.append("поднял покрытие юнит-тестами с 65% до 80% и писал интеграционные тесты")
            extra_clause = (
                f", а также {' и '.join(extras)}" if extras else ", работая с PostgreSQL, Redis и Docker"
            )
            if has_go:
                go_note = " Помимо Java, собирал MVP на Go (Gin) + MongoDB + Docker в Launch Lab."
            else:
                go_note = " Базовый стек — Java 17/21, Spring Boot, PostgreSQL, Docker, Grafana и SonarQube."

            if variant == 0:
                return (
                    f"Обратил внимание на вакансию {title}{comp_ru} — стек совпадает с тем, "
                    "с чем я работал на практике. Во время стажировки в ANORBANK (команда BNPL) "
                    "обновлял сервисы с Java 17 на 21, выводил в прод фичи генерации договоров "
                    f"рассрочки{extra_clause}.{go_note} Заканчиваю Java Backend трек School 21 и "
                    "буду рад обсудить задачи и пообщаться с командой."
                )
            return (
                f"По задачам на позицию {title}{comp_ru} есть релевантный практический бэкграунд. "
                "В команде BNPL ANORBANK работал с Java 17/21 и Spring Boot: мигрировал сервисы "
                f"на 21-ю версию, участвовал в генерации договоров рассрочки{extra_clause}."
                f"{go_note} Если профиль подходит, готов обсудить детали на коротком звонке."
            )

        # English templates
        if has_go and not has_java:
            if variant == 0:
                return (
                    f"The {title} role{comp_en} aligns closely with my recent backend work. "
                    "I built an MVP service with Go (Gin), MongoDB, and Docker at Launch Lab, "
                    "and previously interned on the Java Backend BNPL team at ANORBANK while "
                    "completing the School 21 backend track. Comfortable shipping production "
                    "features in Linux/Docker environments — happy to jump on a quick call to "
                    "discuss what the team is building."
                )
            return (
                f"I have hands-on experience matching the {title} opening{comp_en}: building "
                "a Go (Gin) + MongoDB + Docker MVP at Launch Lab, alongside production backend "
                "engineering during my ANORBANK internship. I focus on clean, testable services "
                "and fast iteration. Let me know if you'd like to review my projects or chat briefly."
            )

        extra_en = (
            " while working with Camunda/BPMN workflows and raising unit test coverage from 65% to 80%"
            if (has_camunda or has_tests)
            else " along with PostgreSQL, Redis, Docker, SonarQube, and Grafana"
        )
        go_en = (
            " I also built a Go (Gin) + MongoDB + Docker MVP at Launch Lab."
            if has_go
            else " Core stack: Java 17/21, Spring Boot, PostgreSQL, Docker, and Camunda/BPMN."
        )
        if variant == 0:
            return (
                f"The {title} role{comp_en} matches my recent backend experience well. "
                "During my Java Backend internship at ANORBANK (BNPL team), I upgraded services "
                f"from Java 17 to 21 and shipped contract-generation features to production{extra_en}."
                f"{go_en} Graduating from the School 21 Java Backend track in December 2026 — "
                "happy to talk through the role and team tasks."
            )
        return (
            f"Saw your {title} opening{comp_en} and wanted to share relevant backend context. "
            "At ANORBANK (BNPL), I migrated production services from Java 17 to 21, delivered "
            f"installment contract generation features{extra_en}.{go_en} "
            "Would be glad to connect for a short technical chat if the stack fits."
        )
