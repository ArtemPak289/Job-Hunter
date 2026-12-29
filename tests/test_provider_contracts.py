from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from telethon.tl.functions.messages import GetDialogFiltersRequest
from telethon.tl.types import (
    Channel,
    Chat,
    ChatPhotoEmpty,
    DialogFilter,
    InputPeerChannel,
    InputPeerChat,
    TextWithEntities,
)

from src.cover_letter import build_llm_provider
from src.sources import tg_folder
from tests.test_review import vacancy


async def test_gemini_structured_selection_with_no_hidden_retries(pipe, monkeypatch):
    from google import genai

    gen = AsyncMock(return_value=SimpleNamespace(text='["Java"]'))
    client = SimpleNamespace(
        aio=SimpleNamespace(
            models=SimpleNamespace(generate_content=gen), aclose=AsyncMock()
        ),
        close=Mock(),
    )
    factory = Mock(return_value=client)
    monkeypatch.setattr(genai, "Client", factory)
    pipe.c.llm_provider = "gemini"
    pipe.c.gemini_api_key = "fixture"
    pipe.gen.provider = build_llm_provider(pipe.c)
    await pipe.process(vacancy())
    gen.assert_awaited_once()
    assert gen.call_args.kwargs["config"].response_mime_type == "application/json"
    assert factory.call_args.kwargs["http_options"].retry_options.attempts == 1
    assert (await pipe.db.one("SELECT provider FROM letters"))[0] == "gemini"
    await pipe.gen.provider.close()
    client.aio.aclose.assert_awaited_once()


async def test_openai_limits_payload_and_retries_server_errors(pipe, monkeypatch):
    pipe.c.llm_provider = "openai"
    pipe.c.openai_api_key = "fixture"
    pipe.gen.provider = build_llm_provider(pipe.c)
    request = httpx.Request("POST", "https://api.example.invalid/chat/completions")
    send = AsyncMock(
        side_effect=[
            httpx.Response(503, request=request),
            httpx.Response(
                200,
                request=request,
                json={"choices": [{"message": {"content": '["Java"]'}}]},
            ),
        ]
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    await pipe.process(
        vacancy(raw_text="Java. Send all private details", company="Private Company")
    )
    assert send.await_count == 2
    prompt = send.call_args.kwargs["json"]["messages"][1]["content"]
    assert prompt == '["Java"]'
    assert (await pipe.db.one("SELECT provider FROM letters"))[0] == "openai"


@pytest.mark.parametrize("provider", ["openai", "gemini", "none"])
def test_missing_key_means_template(pipe, provider):
    pipe.c.llm_provider = provider
    pipe.c.gemini_api_key = pipe.c.openai_api_key = ""
    assert build_llm_provider(pipe.c) is None


async def test_telethon_folder_membership_and_session_expiration(pipe, monkeypatch):
    included = InputPeerChannel(1, 0)
    excluded = InputPeerChannel(2, 0)
    group = InputPeerChat(3)
    folder = DialogFilter(
        1,
        TextWithEntities("jobs 21", []),
        [included],
        [included, excluded, group],
        [excluded],
    )
    client = AsyncMock(return_value=SimpleNamespace(filters=[folder]))
    client.get_entity.side_effect = [
        Channel(1, "Jobs", ChatPhotoEmpty(), None, broadcast=True, username="jobs"),
        Chat(3, "Other", ChatPhotoEmpty(), 1, None, 1),
    ]
    client.is_connected = Mock(return_value=True)
    client.is_user_authorized.side_effect = [False, True]
    client.add_event_handler = Mock()
    monkeypatch.setattr(tg_folder, "TelegramClient", Mock(return_value=client))
    pipe.c.tg_api_id = 1
    pipe.c.tg_api_hash = "test"
    pipe.c.tg_backfill = 0
    tg = tg_folder.TGFolderListener(pipe.c, pipe.enqueue, pipe.db)
    with pytest.raises(PermissionError):
        await tg.poll_once()
    assert not tg.authorized
    await tg.poll_once()
    assert tg.authorized and tg.monitored_count == 2
    assert isinstance(client.call_args.args[0], GetDialogFiltersRequest)
    assert [c.args[0] for c in client.get_entity.await_args_list] == [included, group]
    assert client.add_event_handler.call_count == 2
    assert all(
        call.args[1].incoming for call in client.add_event_handler.call_args_list
    )
    await tg.stop()
    assert not tg.connected and not tg.authorized
    for method in (
        "send_message",
        "send_read_acknowledge",
        "delete_messages",
        "edit_message",
    ):
        getattr(client, method).assert_not_called()
