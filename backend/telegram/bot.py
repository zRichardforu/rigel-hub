"""Long-polling Telegram transport using the Hub's model and resource managers."""

import asyncio
import base64
import fcntl
import io
import logging
import os
import time
from pathlib import Path

import httpx

from backend.context.documents import extract_document_text
from backend.inference.resource_manager import ConsumerKind
from .store import TelegramStore

log = logging.getLogger(__name__)
MENU = [("💬 Новый диалог", "new"), ("🧠 Выбор модели", "models"), ("📂 История диалогов", "history"), ("⚙️ Настройки", "settings"), ("📊 Состояние системы", "status"), ("ℹ️ Помощь", "help")]
LIMIT = 3900
PARAMS = {"temperature": (float, 0, 2), "top_p": (float, 0, 1), "top_k": (int, 0, 1000), "max_tokens": (int, 16, 8192), "repeat_penalty": (float, 0.5, 3)}
EXT_MIME = {".txt": "text/plain", ".md": "text/markdown", ".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".py": "text/plain", ".cpp": "text/plain", ".h": "text/plain", ".js": "text/plain", ".json": "text/plain", ".sh": "text/plain"}


def chunks(text, limit=LIMIT):
    if not text:
        return ["…"]
    out = []
    while text:
        if len(text) <= limit:
            out.append(text)
            break
        pos = text.rfind("\n", 0, limit)
        pos = pos + 1 if pos > limit // 2 else limit
        out.append(text[:pos])
        text = text[pos:]
    return out


def validate_setting(key, raw):
    if key in PARAMS:
        typ, low, high = PARAMS[key]
        value = typ(raw)
        if not low <= value <= high:
            raise ValueError("out of range")
        return value
    if key == "system_prompt" and len(raw) <= 8000:
        return raw
    raise ValueError("invalid setting")


class BotAPI:
    def __init__(self, token, client=None):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.file_base = f"https://api.telegram.org/file/bot{token}/"
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(35, connect=10), trust_env=False)

    async def call(self, method, data=None):
        for attempt in range(3):
            response = await self.client.post(self.base + method, json=data or {})
            result = response.json()
            if result.get("ok"):
                return result["result"]
            retry = (result.get("parameters") or {}).get("retry_after")
            if retry and attempt < 2:
                await asyncio.sleep(min(float(retry), 30))
                continue
            raise RuntimeError(f"Telegram {method}: {response.status_code} {result.get('description', 'error')}")

    async def download(self, file_id, max_bytes):
        meta = await self.call("getFile", {"file_id": file_id})
        if meta.get("file_size", 0) > max_bytes:
            raise ValueError("file too large")
        path = meta.get("file_path", "")
        if not path or path.startswith("/") or ".." in Path(path).parts:
            raise ValueError("invalid file path")
        async with self.client.stream("GET", self.file_base + path) as response:
            response.raise_for_status()
            data = bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data) > max_bytes:
                    raise ValueError("file too large")
        return bytes(data)


class TelegramBot:
    def __init__(self, state, token, allowed, *, api=None):
        if not token or not allowed:
            raise ValueError("RIGEL_TELEGRAM_BOT_TOKEN and RIGEL_TELEGRAM_ALLOWED_IDS are required")
        self.state = state
        self.allowed = set(allowed)
        self.api = api or BotAPI(token)
        self.store = TelegramStore(state.paths["data_dir"] / "telegram.sqlite3")
        self.interval = max(0.5, float(os.getenv("RIGEL_TELEGRAM_UPDATE_INTERVAL", "1.5")))
        self.max_attachment = min(20_000_000, int(os.getenv("RIGEL_TELEGRAM_MAX_ATTACHMENT_BYTES", "8000000")))
        self.default_model = os.getenv("RIGEL_TELEGRAM_DEFAULT_MODEL", "")
        self.tasks = {}
        self.cancel = {}
        self.pending = {}
        self.last = {}
        self.switch_lock = asyncio.Lock()
        self.generation_lock = asyncio.Lock()
        self.started = time.monotonic()
        self._stop = asyncio.Event()
        self._lock_file = open(state.paths["data_dir"] / "telegram.lock", "w")
        try:
            fcntl.flock(self._lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._lock_file.close()
            self.store.close()
            raise RuntimeError("Another Telegram polling instance is running") from exc

    def authorized(self, obj):
        user = obj.get("from") or {}
        chat = obj.get("chat") or (obj.get("message") or {}).get("chat") or {}
        return ("*" in self.allowed or user.get("id") in self.allowed) and chat.get("type") == "private" and chat.get("id") == user.get("id")

    async def send(self, cid, text, keyboard=None, edit=None):
        parts = chunks(text)
        result = None
        for i, part in enumerate(parts):
            data = {"chat_id": cid, "text": part}
            if keyboard and i == len(parts)-1:
                data["reply_markup"] = {"inline_keyboard": keyboard}
            method = "sendMessage"
            if edit and i == 0:
                data["message_id"] = edit
                method = "editMessageText"
            try:
                result = await self.api.call(method, data)
            except RuntimeError as exc:
                if edit and ("message is not modified" in str(exc).lower()):
                    continue
                if edit and ("message to edit" in str(exc).lower() or "message can't be edited" in str(exc).lower()):
                    data.pop("message_id", None)
                    result = await self.api.call("sendMessage", data)
                else:
                    raise
        return result

    async def menu(self, uid, edit=None):
        u = self.store.user(uid)
        model = self.state.catalog.get(u["selected_model"] or self.default_model)
        active = self.store.active(uid)
        st = self.state.inference.get_status()
        text = f"Rigel Telegram\nМодель: {model.label if model else 'не выбрана'} ({'доступна' if model and model.available else 'недоступна'})\nДиалог: {active['title'] if active else 'нет'}\nСервер: {st['state']}"
        return await self.send(uid, text, [[{"text": label, "callback_data": action}] for label, action in MENU], edit)

    async def models(self, uid, edit=None):
        current = self.store.user(uid)["selected_model"]
        rows = []
        lines = ["Модели:"]
        for idx, entry in enumerate(self.state.catalog.entries):
            lines.append(f"{idx+1}. {entry.label}: {'доступна' if entry.available else 'недоступна'}, {'загружена' if self.state.inference.active_model and self.state.inference.active_model.id == entry.id else 'выгружена'}, {'изображения' if entry.vision_supported else 'текст'}, контекст {entry.effective_profile.get('context') or self.state.cfg.inference.default_context}")
            rows.append([{"text": ("✓ " if entry.id == current else "") + entry.label[:35], "callback_data": f"model:{idx}"}])
        rows.append([{"text": "Назад", "callback_data": "menu"}])
        await self.send(uid, "\n".join(lines)[:LIMIT], rows, edit)

    async def history(self, uid, page=0, edit=None):
        rows = [[{"text": r["title"][:28], "callback_data": f"chat:{r['id']}"}, {"text": "✏️", "callback_data": f"rename:{r['id']}"}, {"text": "🗑", "callback_data": f"delete:{r['id']}"}] for r in self.store.list(uid, page)]
        rows.append([{"text": "Далее", "callback_data": f"history:{page+1}"}, {"text": "Назад", "callback_data": "menu"}])
        await self.send(uid, "История диалогов", rows, edit)

    async def settings(self, uid, edit=None):
        conv = self.store.active(uid)
        if not conv:
            await self.send(uid, "Сначала создайте диалог.")
            return
        settings = self.store.settings(uid, conv["id"])
        rows = [[{"text": k + ": " + str(settings.get(k, "по умолчанию")), "callback_data": "set:" + k}] for k in PARAMS]
        rows += [[{"text": "Системный промпт", "callback_data": "set:system_prompt"}], [{"text": "Поток: " + str(settings.get("stream", True)), "callback_data": "toggle:stream"}], [{"text": "Рассуждения: " + str(settings.get("reasoning", False)), "callback_data": "toggle:reasoning"}], [{"text": "Статистика: " + str(settings.get("stats", False)), "callback_data": "toggle:stats"}], [{"text": "Сбросить", "callback_data": "reset"}], [{"text": "Назад", "callback_data": "menu"}]]
        await self.send(uid, "Настройки диалога", rows, edit)

    async def status(self, uid, edit=None):
        st = self.state.inference.get_status()
        mem = self.state.resource_manager.get_status()["memory"]
        await self.send(uid, f"Rigel Hub: доступен\nИнференс: {st['state']}\nМодель: {(st.get('active_model') or {}).get('label', 'нет')}\nКонтекст: {st.get('active_context') or 'Недоступно'}\nRAM процесса: {st.get('process_rss_mib') or 'Недоступно'} MiB\nRAM доступно: {mem.get('ram_available_mib') or 'Недоступно'} MiB\nVRAM использовано: {mem.get('vram_used_mib') or 'Недоступно'} MiB\nGPU: {self.state.inference.capabilities().discrete_vulkan_device or 'Недоступно'}\nГенерация: {'активна' if uid in self.tasks else 'нет'}\nБот работает: {int(time.monotonic()-self.started)} с", [[{"text": "Назад", "callback_data": "menu"}]], edit)

    async def callback(self, obj):
        uid = obj["from"]["id"]
        data = obj.get("data", "")
        if obj.get("id"):
            try:
                await self.api.call("answerCallbackQuery", {"callback_query_id": obj["id"]})
            except Exception:
                pass
        edit = (obj.get("message") or {}).get("message_id")
        if data == "menu": await self.menu(uid, edit)
        elif data == "new":
            self.store.new(uid, self.store.user(uid)["selected_model"] or self.default_model)
            await self.menu(uid, edit)
        elif data == "models": await self.models(uid, edit)
        elif data == "history": await self.history(uid, edit=edit)
        elif data.startswith("history:"): await self.history(uid, min(1000, int(data.split(':')[1])), edit)
        elif data == "settings": await self.settings(uid, edit)
        elif data == "status": await self.status(uid, edit)
        elif data == "help": await self.send(uid, "Команды: /start /new /models /history /settings /status /stop /help. Отправьте текст, фото или документ.", edit=edit)
        elif data == "stop":
            if uid in self.cancel: self.cancel[uid].set()
            await self.send(uid, "Остановка запрошена.")
        elif data.startswith("model:"):
            idx = int(data.split(':')[1])
            entries = self.state.catalog.entries
            if idx < 0 or idx >= len(entries) or not entries[idx].available:
                await self.send(uid, "Модель недоступна.")
                return
            entry = entries[idx]
            if self.state.inference.external_base_url and (not self.state.inference.active_model or self.state.inference.active_model.id != entry.id):
                await self.send(uid, "Внешний сервер управляется отдельно; переключение модели через Telegram недоступно.")
                return
            if uid in self.tasks:
                await self.send(uid, "Остановите текущую генерацию перед сменой модели.")
                return
            async with self.switch_lock:
                if self.generation_lock.locked():
                    await self.send(uid, "Дождитесь завершения активной генерации перед сменой модели.")
                    return
                active_lease = self.state.resource_manager.active_lease
                if active_lease and active_lease.consumer == ConsumerKind.CHAT and active_lease.owner_id != f"telegram:{uid}":
                    await self.send(uid, "Другой диалог использует модель. Повторите смену после его завершения.")
                    return
                progress = await self.send(uid, f"Загружаю {entry.label}…")
                try:
                    lease = await self.state.resource_manager.acquire_lease(ConsumerKind.CHAT, entry, owner_id=f"telegram:{uid}")
                    await self.state.resource_manager.release_lease(lease.lease_id)
                    self.store.select_model(uid, entry.id)
                    await self.send(uid, "Модель готова к работе.", edit=progress.get("message_id"))
                except Exception as exc:
                    log.error("Telegram model load failed: %s", type(exc).__name__)
                    await self.send(uid, "Не удалось загрузить модель. Проверьте локальный журнал.", edit=progress.get("message_id"))
        elif data.startswith("chat:"):
            if self.store.choose(uid, int(data.split(':')[1])): await self.menu(uid, edit)
        elif data.startswith("rename:"):
            cid = int(data.split(':')[1])
            if self.store.get(uid, cid):
                self.pending[uid] = f"rename:{cid}"
                await self.send(uid, "Отправьте новое название диалога.")
        elif data.startswith("delete:"):
            cid = int(data.split(':')[1])
            if self.store.get(uid, cid): await self.send(uid, "Удалить диалог?", [[{"text": "Удалить", "callback_data": f"confirm:{cid}"}, {"text": "Отмена", "callback_data": "history"}]], edit)
        elif data.startswith("confirm:"):
            self.store.delete(uid, int(data.split(':')[1])); await self.history(uid, edit=edit)
        elif data.startswith("set:"):
            self.pending[uid] = data.split(':', 1)[1]
            await self.send(uid, "Отправьте новое значение сообщением.")
        elif data.startswith("toggle:"):
            conv = self.store.active(uid)
            if conv:
                key = data.split(':', 1)[1]
                if key in ("stream", "reasoning", "stats"):
                    self.store.set_setting(uid, conv["id"], key, not self.store.settings(uid, conv["id"]).get(key, key == "stream"))
                await self.settings(uid, edit)
        elif data == "reset":
            conv = self.store.active(uid)
            if conv:
                self.store.db.execute("UPDATE conversations SET settings='{}' WHERE id=? AND user_id=?", (conv["id"], uid))
                await self.settings(uid, edit)

    async def message(self, obj):
        uid = obj["from"]["id"]
        text = obj.get("text", "")
        cmd = text.split()[0].split('@')[0] if text.startswith('/') else ""
        if cmd in ("/start", "/new", "/models", "/history", "/settings", "/status", "/stop", "/help"):
            await self.callback({"from": obj["from"], "message": obj, "id": "", "data": {"/start":"menu","/new":"new","/models":"models","/history":"history","/settings":"settings","/status":"status","/stop":"stop","/help":"help"}[cmd]})
            return
        if uid in self.pending:
            key = self.pending.pop(uid)
            conv = self.store.active(uid)
            try:
                if key.startswith("rename:"):
                    if not text.strip() or len(text) > 120 or not self.store.get(uid, int(key.split(':')[1])): raise ValueError("invalid title")
                    self.store.rename(uid, int(key.split(':')[1]), text.strip())
                else:
                    value = validate_setting(key, text)
                    self.store.set_setting(uid, conv["id"], key, value)
                await self.send(uid, "Сохранено.")
            except (ValueError, TypeError):
                await self.send(uid, "Неверное значение настройки.")
            return
        now = time.monotonic()
        if now - self.last.get(uid, 0) < 1:
            await self.send(uid, "Слишком часто. Подождите секунду.")
            return
        self.last[uid] = now
        if uid in self.tasks:
            await self.send(uid, "Дождитесь ответа или нажмите /stop.")
            return
        conv = self.store.active(uid)
        if not conv:
            cid = self.store.new(uid, self.store.user(uid)["selected_model"] or self.default_model)
            conv = self.store.get(uid, cid)
        entry = self.state.catalog.get(self.store.user(uid)["selected_model"] or self.default_model)
        if not entry or not entry.available:
            await self.send(uid, "Выберите доступную модель: /models")
            return
        if self.state.inference.external_base_url and (not self.state.inference.active_model or self.state.inference.active_model.id != entry.id):
            await self.send(uid, "Внешний сервер не подтверждает выбранную модель.")
            return
        image = None
        if obj.get("photo") or (obj.get("document") or {}).get("mime_type", "").startswith("image/"):
            if not entry.vision_supported:
                await self.send(uid, "Эта модель не поддерживает изображения. Выберите другую: /models")
                return
            item = obj["photo"][-1] if obj.get("photo") else obj["document"]
            if (obj.get("document") and item.get("mime_type") not in ("image/jpeg", "image/png", "image/webp")):
                await self.send(uid, "Неподдерживаемое изображение.")
                return
            try:
                raw = await self.api.download(item["file_id"], self.max_attachment)
                from PIL import Image
                with Image.open(io.BytesIO(raw)) as im:
                    im.verify()
                mime = item.get("mime_type") or "image/jpeg"
                image = "data:" + mime + ";base64," + base64.b64encode(raw).decode()
            except Exception:
                await self.send(uid, "Не удалось прочитать изображение или превышен лимит размера.")
                return
            text = obj.get("caption") or "Опишите изображение."
        elif obj.get("document"):
            doc = obj["document"]
            name = Path(doc.get("file_name", "")).name
            mime = EXT_MIME.get(Path(name).suffix.lower())
            if not mime:
                await self.send(uid, "Неподдерживаемое вложение.")
                return
            try:
                raw = await self.api.download(doc["file_id"], self.max_attachment)
                extracted, _ = await asyncio.to_thread(extract_document_text, raw, mime, filename=name, max_chars=12000)
                if not extracted.strip(): raise ValueError("empty document")
                text = (obj.get("caption") or "Проанализируйте документ.") + "\n\n<document name=" + name[:120] + ">\n" + extracted + "\n</document>"
            except Exception:
                await self.send(uid, "Не удалось извлечь текст документа или превышен лимит размера.")
                return
        if not text.strip():
            await self.send(uid, "Отправьте текст, изображение или поддерживаемый документ.")
            return
        self.store.add(uid, conv["id"], "user", text[:16000], image)
        cancel = asyncio.Event()
        self.cancel[uid] = cancel
        task = asyncio.create_task(self.generate(uid, conv["id"], entry, cancel))
        self.tasks[uid] = task
        task.add_done_callback(lambda _: (self.tasks.pop(uid, None), self.cancel.pop(uid, None)))

    async def generate(self, uid, cid, entry, cancel):
        async with self.switch_lock:
            async with self.generation_lock:
                await self._generate(uid, cid, entry, cancel)

    async def _generate(self, uid, cid, entry, cancel):
        lease = None
        answer = ""
        reasoning = ""
        try:
            await self.send(uid, "Проверяю модель…")
            active_lease = self.state.resource_manager.active_lease
            if active_lease and active_lease.consumer == ConsumerKind.CHAT and active_lease.owner_id != f"telegram:{uid}":
                await self.send(uid, "Модель занята другим диалогом. Повторите запрос позже.")
                return
            lease = await self.state.resource_manager.acquire_lease(ConsumerKind.CHAT, entry, owner_id=f"telegram:{uid}")
            settings = self.store.settings(uid, cid)
            context = int(entry.effective_profile.get("context") or self.state.cfg.inference.default_context)
            max_out = min(int(settings.get("max_tokens", entry.effective_profile.get("max_tokens") or self.state.cfg.inference.default_max_tokens)), max(16, context // 3))
            history = self.store.messages(uid, cid)
            messages = []
            if settings.get("system_prompt"):
                messages.append({"role": "system", "content": settings["system_prompt"]})
            for item in history:
                if item["image"] and not entry.vision_supported:
                    await self.send(uid, "В истории есть изображение. Выберите модель с поддержкой изображений или создайте новый диалог.")
                    return
                content = [{"type": "text", "text": item["content"]}, {"type": "image_url", "image_url": {"url": item["image"]}}] if item["image"] else item["content"]
                messages.append({"role": item["role"], "content": content})
            truncated = False
            while len(messages) > 2:
                count = await self.state.inference.client.count_chat_tokens(messages)
                if count is not None and count + max_out <= context: break
                if count is None and sum(len(str(m["content"])) for m in messages) // 3 + max_out <= context: break
                messages.pop(1 if messages[0]["role"] == "system" else 0)
                truncated = True
            if truncated: await self.send(uid, "Старые сообщения исключены из контекста модели; они сохранены в истории.")
            count = await self.state.inference.client.count_chat_tokens(messages)
            if count is not None and count + max_out > context:
                await self.send(uid, "Контекст переполнен. Уменьшите сообщение или создайте новый диалог.")
                return
            payload = {"model": entry.id, "messages": messages, "max_tokens": max_out, "temperature": settings.get("temperature", entry.effective_profile.get("temperature") or 0.7), "top_p": settings.get("top_p", entry.effective_profile.get("top_p") or 0.9)}
            for key in ("top_k", "repeat_penalty"):
                if key in settings: payload[key] = settings[key]
            pending = await self.send(uid, "Генерация…", [[{"text": "⏹ Остановить генерацию", "callback_data": "stop"}]])
            mid = pending.get("message_id") if isinstance(pending, dict) else None
            last_edit = 0
            usage = None
            async for part in self.state.inference.client.stream_chat(payload, cancel_event=cancel):
                answer += part.content
                if part.usage: usage = part.usage
                if settings.get("reasoning") and part.reasoning: reasoning += part.reasoning
                if settings.get("stream", True) and time.monotonic()-last_edit >= self.interval and answer:
                    await self.send(uid, chunks(answer)[0], [[{"text": "⏹ Остановить генерацию", "callback_data": "stop"}]], mid)
                    last_edit = time.monotonic()
            if answer:
                await self.send(uid, chunks(answer)[0], edit=mid)
                for part in chunks(answer)[1:]: await self.send(uid, part)
                self.store.add(uid, cid, "assistant", answer)
                if reasoning: await self.send(uid, "Рассуждение (отдельный канал):\n" + reasoning)
            elif cancel.is_set(): await self.send(uid, "Генерация остановлена.", edit=mid)
            else: await self.send(uid, "Модель не вернула текст.", edit=mid)
            if settings.get("stats") and usage:
                await self.send(uid, "Токенов: " + str(usage.get("completion_tokens", "Недоступно")))
        except asyncio.CancelledError:
            cancel.set()
            if answer: self.store.add(uid, cid, "assistant", answer)
            raise
        except Exception as exc:
            log.error("Telegram generation failed: %s", type(exc).__name__)
            if answer: self.store.add(uid, cid, "assistant", answer)
            await self.send(uid, "Связь с моделью прервана или сервер недоступен. Частичный ответ сохранён." if answer else "Не удалось получить ответ от модели. Проверьте сервер и локальный журнал.")
        finally:
            if lease: await self.state.resource_manager.release_lease(lease.lease_id)

    async def handle(self, update):
        obj = update.get("callback_query") or update.get("message")
        if not obj or not self.authorized(obj): return
        if "callback_query" in update: await self.callback(obj)
        else: await self.message(obj)

    async def run(self):
        offset = 0
        while not self._stop.is_set():
            try:
                updates = await self.api.call("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]})
                for update in updates:
                    offset = max(offset, update["update_id"] + 1)
                    try: await self.handle(update)
                    except Exception: log.error("Telegram update failed")
            except asyncio.CancelledError: raise
            except Exception:
                log.error("Telegram polling failed; retrying")
                await asyncio.sleep(5)

    async def stop(self):
        self._stop.set()
        for event in self.cancel.values(): event.set()
        tasks = list(self.tasks.values())
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.api.client.aclose()
        self.store.close()
        if self._lock_file: self._lock_file.close()


def config_from_env():
    token = os.getenv("RIGEL_TELEGRAM_BOT_TOKEN", "").strip()
    raw = os.getenv("RIGEL_TELEGRAM_ALLOWED_IDS", "").strip()
    if raw == "*" and token:
        return token, {"*"}
    try:
        ids = {int(x.strip()) for x in raw.split(',') if x.strip()}
    except ValueError as exc:
        raise ValueError("RIGEL_TELEGRAM_ALLOWED_IDS must contain numeric user IDs") from exc
    if not token or not ids or any(i <= 0 for i in ids):
        raise ValueError("Set RIGEL_TELEGRAM_BOT_TOKEN and RIGEL_TELEGRAM_ALLOWED_IDS")
    return token, ids
