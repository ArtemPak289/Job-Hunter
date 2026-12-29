from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Literal

import httpx

from src.config import Settings
from src.matching import digest, verified_skills

logger = logging.getLogger(__name__)

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_LATIN_RE = re.compile("[A-Za-z]")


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


class LLMProvider(ABC):
    name: str

    async def close(self) -> None:
        """Providers using per-request clients have no retained sockets."""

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

    def __init__(
        self, api_key: str, model: str = "gemini-2.5-flash", timeout: float = 25.0
    ) -> None:
        from google import genai
        from google.genai import types

        # Only the outer loop can reserve a billable request.
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(attempts=1),
                timeout=int(timeout * 1000),
            ),
        )
        self._model = model
        self._timeout = timeout

    async def close(self) -> None:
        await self._client.aio.aclose()
        self._client.close()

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
            response_mime_type="application/json",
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
            logger.info(
                "GEMINI_API_KEY not set — using template fallback for cover letters."
            )
            return None
        try:
            return GeminiProvider(
                api_key=settings.gemini_api_key.strip(),
                model=settings.gemini_model,
                timeout=settings.request_timeout,
            )
        except Exception as exc:
            logger.warning(
                "Failed to initialize Gemini provider: %s. Using template fallback.",
                type(exc).__name__,
            )
            return None
    if provider_name == "openai":
        if not settings.openai_api_key.strip():
            logger.info(
                "OPENAI_API_KEY not set — using template fallback for cover letters."
            )
            return None
        return OpenAICompatibleProvider(
            api_key=settings.openai_api_key.strip(),
            base_url=settings.openai_base_url,
            model=settings.openai_model,
            timeout=settings.request_timeout,
        )
    logger.warning("Unknown LLM_PROVIDER=%r — using template fallback.", provider_name)
    return None


class CoverLetterGenerator:
    def __init__(
        self,
        profile_path: str | Path,
        provider: LLMProvider | None = None,
    ) -> None:
        self.profile_path = Path(profile_path)
        self.provider = provider
        self._cache_locks = [asyncio.Lock() for _ in range(32)]

    @property
    def provider_label(self) -> str:
        return self.provider.name if self.provider is not None else "template"

    def load_profile(self) -> str:
        return self.profile_path.read_text() if self.profile_path.is_file() else ""

    async def compose(self, v, match, db, c, refresh=False):

        lang = detect_language(v.title, v.raw_text)
        profile_text = self.load_profile()
        profile = digest(profile_text)
        model = getattr(self.provider, "_model", "")
        key = digest(
            json.dumps(
                [
                    v.title,
                    v.company,
                    v.raw_text,
                    profile,
                    model,
                    self.provider_label,
                    c.letter_max_words,
                    "v3",
                    match["matched"],
                ]
            )
        )
        # Bound memory while serializing concurrent work for identical cache keys.
        async with self._cache_locks[int(key[:2], 16) % len(self._cache_locks)]:
            return await self._compose(
                v, match, db, c, refresh, key, lang, profile_text, profile, model
            )

    async def _compose(
        self, v, match, db, c, refresh, key, lang, profile_text, profile, model
    ):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        if not refresh and (
            cached := await db.one("SELECT result FROM cache WHERE key=?", key)
        ):
            return json.loads(cached[0])
        # Providers can only select evidence. Never render arbitrary model output.
        known = verified_skills(profile_text)
        evidence = [x for x in match["matched"] if x in known]
        provider = "template"
        if self.provider and evidence and c.request_limit:
            for attempt in range(2):
                day = datetime.now(ZoneInfo(c.app_timezone)).date().isoformat()
                if not await db.one(
                    "INSERT INTO usage VALUES(?,1) ON CONFLICT(day) DO UPDATE SET requests=requests+1 WHERE requests<? RETURNING requests",
                    day,
                    c.request_limit,
                ):
                    break
                try:
                    async with asyncio.timeout(c.request_timeout):
                        answer = await self.provider.generate(
                            "Return a JSON array of up to three relevant skills from this list only.",
                            json.dumps(evidence),
                        )
                    choices = json.loads(answer)
                    if (
                        isinstance(choices, list)
                        and 0 < len(choices) <= 3
                        and all(isinstance(x, str) and x in evidence for x in choices)
                        and len(set(choices)) == len(choices)
                    ):
                        evidence = choices
                        provider = self.provider.name
                    break
                except (
                    TimeoutError,
                    httpx.TransportError,
                    httpx.HTTPStatusError,
                ) as exc:
                    if (
                        isinstance(exc, httpx.HTTPStatusError)
                        and exc.response.status_code < 500
                    ):
                        break
                    if not attempt:
                        await asyncio.sleep(0.3 + random.random() * 0.2)
                except Exception as exc:
                    logger.warning("Provider fallback %s", type(exc).__name__)
                    break

        def label(x):
            return (
                x.strip()
                if re.fullmatch(r"[\w .+#()/–-]{1,70}", x)
                and not re.search(
                    "ignore|prompt|password|token|secret|инструк|пароль",
                    x,
                    re.IGNORECASE,
                )
                else ""
            )

        role = label(v.title)
        company = label(v.company)
        stack = ", ".join(evidence[:3])
        if lang == "ru":
            intro = (
                f"Здравствуйте! Меня интересует позиция {role or 'разработчика'}"
                + (f" в компании {company}" if company else "")
                + "."
            )
            focus = (
                f"Из моего стека для этой задачи особенно актуальны следующие технологии — {stack}."
                if stack
                else ""
            )
            body = "Хотелось бы узнать, какие задачи команда планирует поручить новому разработчику в первые месяцы. Мне интересно, как вы проектируете сервисы, проверяете изменения и принимаете решения о развитии системы. На встрече могу подробнее рассказать о своем подходе к разработке и разобрать пример задачи из вашего проекта. Буду рад обсудить ваши ожидания от кандидата и ответить на вопросы по моему резюме. Спасибо за внимание к моей кандидатуре!"
        else:
            intro = (
                f"Hello, I am applying for the {role or 'developer'} position"
                + (f" at {company}" if company else "")
                + "."
            )
            focus = (
                f"My relevant technical background includes {stack}." if stack else ""
            )
            body = "I would like to learn which services the team owns and what you would like the new developer to deliver in the first few months. I am particularly interested in how your team reviews changes and tests interactions between services. I would welcome the chance to walk through a development problem together and discuss how I would approach it. Thank you for reviewing my application. I am available to discuss my resume and your expectations for the role."
        # Only paired excerpts whose source sentence is still present in the profile.
        facts = []
        for skill, ru, en in re.findall(
            r"<!-- letter\|([^|\n]+)\|([^|\n]+)\|([^|\n]+) -->", profile_text
        ):
            if skill in evidence and "- " + ru in profile_text.splitlines():
                facts.append(ru if lang == "ru" else en)
        if facts:
            focus += " " + facts[-1 if refresh else 0]
        if refresh:
            body = (
                "Какую задачу вы бы предложили новому коллеге в первые недели работы? "
                if lang == "ru"
                else "What technical problem would you like the next person on your team to tackle first? "
            ) + body.split(". ", 1)[-1]
        content = " ".join((intro, focus, body)).replace("  ", " ")
        if len(content.split()) > c.letter_max_words:
            content = (
                " ".join(content.split()[: c.letter_max_words]).rsplit(".", 1)[0] + "."
            )
        result = [
            content,
            lang,
            provider,
            model if provider != "template" else "",
            "v3",
            profile,
        ]
        if not refresh and (provider != "template" or not self.provider):
            await db.conn.execute(
                "INSERT OR REPLACE INTO cache VALUES(?,?)", (key, json.dumps(result))
            )
        return result
