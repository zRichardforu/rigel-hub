import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.telegram.bot import BotAPI, TelegramBot, chunks, config_from_env, validate_setting
from backend.telegram.store import TelegramStore
from backend.inference.lifecycle import build_llama_server_env


def test_store_persists_and_owns_conversations(tmp_path):
    path = tmp_path / "telegram.sqlite3"
    store = TelegramStore(path)
    cid = store.new(42, "gemma")
    store.add(42, cid, "user", "Hello")
    store.add(42, cid, "assistant", "World")
    store.set_setting(42, cid, "temperature", 0.3)
    assert store.get(7, cid) is None
    assert store.messages(7, cid) == []
    store.close()
    store = TelegramStore(path)
    assert [x["content"] for x in store.messages(42, cid)] == ["Hello", "World"]
    assert store.settings(42, cid)["temperature"] == 0.3
    store.delete(42, cid)
    assert store.messages(42, cid) == []
    store.close()


def test_splitting_and_settings():
    value = "line\n" * 2000
    assert "".join(chunks(value)) == value
    assert all(len(x) <= 3900 for x in chunks(value))
    assert validate_setting("top_k", "12") == 12
    with pytest.raises(ValueError):
        validate_setting("temperature", "9")
    with pytest.raises(ValueError):
        validate_setting("gpu_layers", "99")


def test_config_denies_empty_allowlist(monkeypatch):
    monkeypatch.setenv("RIGEL_TELEGRAM_BOT_TOKEN", "test")
    monkeypatch.delenv("RIGEL_TELEGRAM_ALLOWED_IDS", raising=False)
    with pytest.raises(ValueError):
        config_from_env()


def test_token_not_forwarded_to_inference(monkeypatch):
    monkeypatch.setenv("RIGEL_TELEGRAM_BOT_TOKEN", "test-secret")
    entry = SimpleNamespace(effective_profile={})
    cfg = SimpleNamespace(inference=SimpleNamespace(host="127.0.0.1"), server=SimpleNamespace(host="127.0.0.1"))
    assert "RIGEL_TELEGRAM_BOT_TOKEN" not in build_llama_server_env(entry, cfg)


@pytest.mark.asyncio
async def test_bot_api_rate_limit():
    class Response:
        status_code = 429
        def __init__(self, value): self.value = value
        def json(self): return self.value
    class Client:
        def __init__(self): self.calls = 0
        async def post(self, url, json):
            self.calls += 1
            return Response({"ok": False, "parameters": {"retry_after": 0.001}} if self.calls == 1 else {"ok": True, "result": 1})
    client = Client()
    api = BotAPI("secret", client)
    assert await api.call("sendMessage") == 1
    assert client.calls == 2


@pytest.mark.asyncio
async def test_authorization_and_commands(tmp_path):
    sent = []
    class API:
        async def call(self, method, data=None):
            sent.append((method, data))
            return {"message_id": 1}
    class Inference:
        active_model = None
        def get_status(self): return {"state": "UNLOADED"}
    state = SimpleNamespace(paths={"data_dir": tmp_path}, catalog=SimpleNamespace(entries=[], get=lambda _: None), inference=Inference())
    bot = TelegramBot(state, "token", {42}, api=API())
    authorized = {"message": {"from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/start"}}
    await bot.handle({"message": {"from": {"id": 7}, "chat": {"id": 7, "type": "private"}, "text": "/start"}})
    await bot.handle({"message": {"from": {"id": 42}, "chat": {"id": -1, "type": "group"}, "text": "/start"}})
    assert not sent
    await bot.handle(authorized)
    assert any(method == "sendMessage" for method, _ in sent)
    bot.store.close()
    bot._lock_file.close()


@pytest.mark.asyncio
async def test_generation_streams_long_reply_and_persists(tmp_path):
    sent = []
    class API:
        async def call(self, method, data=None):
            sent.append((method, data))
            return {"message_id": 1}
    class Client:
        async def count_chat_tokens(self, messages): return 12
        async def stream_chat(self, payload, cancel_event=None):
            yield SimpleNamespace(content="x" * 8000, reasoning="secret reasoning", usage={"completion_tokens": 9})
    class Inference:
        client = Client()
        external_base_url = None
        active_model = None
        def get_status(self): return {"state": "READY"}
    class Resource:
        active_lease = None
        async def acquire_lease(self, *args, **kwargs): return SimpleNamespace(lease_id="1")
        async def release_lease(self, lease_id): pass
    entry = SimpleNamespace(id="model", effective_profile={"context": 4096}, vision_supported=False)
    state = SimpleNamespace(paths={"data_dir": tmp_path}, inference=Inference(), resource_manager=Resource(), cfg=SimpleNamespace(inference=SimpleNamespace(default_context=4096, default_max_tokens=1000)))
    bot = TelegramBot(state, "token", {42}, api=API())
    cid = bot.store.new(42, "model")
    bot.store.add(42, cid, "user", "prompt")
    await bot.generate(42, cid, entry, asyncio.Event())
    assert bot.store.messages(42, cid)[-1]["content"] == "x" * 8000
    assert all(len(data["text"]) <= 3900 for method, data in sent if method in ("sendMessage", "editMessageText"))
    assert all(data.get("reply_markup") is not None for method, data in sent if "reply_markup" in data)
    assert not any("secret reasoning" in data["text"] for _, data in sent)
    bot.store.close()
    bot._lock_file.close()


def test_duplicate_polling_rejected(tmp_path):
    state = SimpleNamespace(paths={"data_dir": tmp_path})
    first = TelegramBot(state, "token", {42}, api=object())
    with pytest.raises(RuntimeError, match="Another Telegram"):
        TelegramBot(state, "token", {42}, api=object())
    first.store.close()
    first._lock_file.close()
