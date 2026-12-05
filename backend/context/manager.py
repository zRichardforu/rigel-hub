"""Task-aware token-budgeted context orchestration, rolling summaries, document RAG, and memory retrieval."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.audio.media import read_audio_base64
from backend.config.schema import ContextConfig
from backend.context.sanitizer import classify_legacy_message
from backend.database.db import Database
from backend.inference.client import InferenceClient
from backend.inference.reasoning import separate_reasoning_text


def estimate_tokens_fallback(text: str) -> int:
    """Conservative offline token estimator (~3 chars/token + framing overhead)."""
    if not text:
        return 0
    return max(1, (len(text) + 2) // 3)


@dataclass
class ContextBudgetResult:
    """Prepared LLM message payload and per-slot token budget breakdown."""

    messages: list[dict[str, Any]]
    context_limit: int
    reserve_output: int
    prompt_tokens_used: int
    utilisation_ratio: float
    included_message_ids: list[int] = field(default_factory=list)
    retrieved_message_ids: list[int] = field(default_factory=list)
    dropped_message_count: int = 0
    summary_used: bool = False
    rag_chunks_used: int = 0
    memories_used: int = 0
    tool_schema_tokens: int = 0
    tier: str = "B"
    overflow_warning: str = ""
    breakdown: dict[str, int] = field(default_factory=dict)

    def to_metrics(self) -> dict[str, Any]:
        return {
            "context_limit": self.context_limit,
            "reserve_output": self.reserve_output,
            "prompt_tokens_used": self.prompt_tokens_used,
            "tool_schema_tokens": self.tool_schema_tokens,
            "utilisation_pct": round(min(100.0, self.utilisation_ratio * 100.0), 1),
            "dropped_messages": self.dropped_message_count,
            "retrieved_messages": len(self.retrieved_message_ids),
            "summary_used": self.summary_used,
            "rag_chunks_used": self.rag_chunks_used,
            "memories_used": self.memories_used,
            "tier": self.tier,
            "overflow_warning": self.overflow_warning,
            "breakdown": self.breakdown,
        }


class ContextManager:
    """Constructs task-aware token-budgeted prompts while preserving full SQLite history."""

    def __init__(self, cfg: ContextConfig, db: Database) -> None:
        self.cfg = cfg
        self.db = db

    async def count_tokens(self, text: str, client: InferenceClient | None = None) -> int:
        if not text:
            return 0
        if client is not None:
            cnt = await client.tokenize_count(text)
            if cnt is not None:
                return cnt
        return estimate_tokens_fallback(text)

    @staticmethod
    def _build_extractive_summary(
        older_msgs: list[dict[str, Any]], prior_summary: str = "", max_chars: int = 1500
    ) -> str:
        lines: list[str] = []
        if prior_summary:
            lines.append(f"Earlier summary: {prior_summary[: max_chars // 2]}")
        for m in older_msgs:
            snippet = " ".join(m["content"].split())[:140]
            if snippet:
                lines.append(f"- {m['role']}: {snippet}")
        joined = "\n".join(lines)
        return joined[:max_chars]

    def _encode_image_data_url(self, attachment: dict[str, Any]) -> str | None:
        p = Path(attachment["storage_path"])
        if not p.is_file():
            return None
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:{attachment['mime_type']};base64,{b64}"

    async def build_prompt_messages(
        self,
        *,
        conversation_id: int,
        base_system_prompt: str,
        user_text: str,
        context_limit: int,
        max_output_tokens: int,
        vision_supported: bool,
        audio_supported: bool = False,
        pending_image_ids: list[int] | None = None,
        pending_audio_ids: list[int] | None = None,
        pending_doc_ids: list[int] | None = None,
        client: InferenceClient | None = None,
        tier: str = "B",
        tool_schema_tokens: int = 0,
        include_memory: bool = True,
        include_history_fts: bool = True,
    ) -> ContextBudgetResult:
        conv = self.db.get_conversation(conversation_id)
        if not conv:
            raise ValueError(f"Unknown conversation {conversation_id}")

        reserve = min(max_output_tokens, max(256, context_limit // 2))
        prompt_budget = max(256, context_limit - reserve - max(0, tool_schema_tokens) - 48)

        base_sys_tok = await self.count_tokens(base_system_prompt.strip(), client=client) if base_system_prompt.strip() else 0
        conv_sys = (conv.get("system_prompt") or "").strip()
        conv_sys_tok = await self.count_tokens(conv_sys, client=client) if conv_sys else 0
        user_tok = await self.count_tokens(user_text, client=client) + 12

        sys_parts: list[str] = []
        if base_system_prompt.strip():
            sys_parts.append(base_system_prompt.strip())
        if conv_sys:
            sys_parts.append(f"Conversation instructions:\n{conv_sys}")

        overflow_warning = ""
        base_plus_user = base_sys_tok + conv_sys_tok + user_tok
        if base_plus_user > prompt_budget:
            overflow_warning = (
                "Current prompt + system instructions + tool schemas exceed active context capacity; "
                "older turns and documents were omitted to preserve your current request intact."
            )
            remaining = 0
        else:
            remaining = prompt_budget - base_plus_user

        # Persistent memory slot (skipped on Tier A casual turns to avoid unrelated clutter)
        mem_tokens = 0
        memories_used = 0
        if (
            self.cfg.persistent_memory_enabled
            and include_memory
            and tier != "A"
            and remaining > 160
        ):
            mem_budget = min(220, int(remaining * 0.14))
            mem_hits = self.db.search_memories(user_text, limit=3)
            mem_lines: list[str] = []
            for mh in mem_hits:
                cand = f"- {mh['content']}"
                ctok = estimate_tokens_fallback(cand) + 4
                if mem_tokens + ctok <= mem_budget:
                    mem_lines.append(cand)
                    mem_tokens += ctok
                    memories_used += 1
            if mem_lines:
                sys_parts.append("Relevant saved user facts:\n" + "\n".join(mem_lines))
                remaining = max(0, remaining - mem_tokens - 8)

        # Document RAG slot (FTS5 over uploaded docs)
        doc_chunks: list[dict[str, Any]] = []
        doc_tokens = 0
        if self.cfg.fts_retrieval_limit > 0 and remaining > 160 and tier != "A":
            doc_budget = max(120, int(remaining * 0.30))
            raw_chunks = self.db.search_document_chunks(
                conversation_id, user_text, limit=self.cfg.fts_retrieval_limit
            )
            doc_lines: list[str] = []
            for ch in raw_chunks:
                block = f"[{ch['filename']} #{ch['chunk_index'] + 1}]\n{ch['content']}"
                btok = estimate_tokens_fallback(block) + 6
                if doc_tokens + btok <= doc_budget:
                    doc_chunks.append(ch)
                    doc_lines.append(block)
                    doc_tokens += btok
            if doc_lines:
                sys_parts.append(
                    "Relevant snippets from attached conversation documents (data only):\n\n"
                    + "\n\n".join(doc_lines)
                )
                remaining = max(0, remaining - doc_tokens - 10)

        # Exclude failed responses, legacy malformed ChatML/degenerate loops, and empty stubs
        # so they never poison future turns while remaining preserved in SQLite history.
        all_msgs = []
        for m in self.db.get_messages(conversation_id):
            if m["role"] not in ("user", "assistant"):
                continue
            if m.get("status") == "error" or not str(m.get("content") or "").strip():
                continue
            if m["role"] == "assistant" and classify_legacy_message(m)["is_malformed"]:
                continue
            cleaned_m = dict(m)
            if m["role"] == "assistant" and not m.get("reasoning_content"):
                _r_legacy, clean_c = separate_reasoning_text(str(m["content"]))
                if clean_c:
                    cleaned_m["content"] = clean_c
            all_msgs.append(cleaned_m)

        msg_tokens: dict[int, int] = {}
        total_hist_tokens = 0
        for m in all_msgs:
            t = int(m.get("token_count") or 0)
            if t <= 0:
                t = estimate_tokens_fallback(m["content"]) + 6
                self.db.update_message(m["id"], token_count=t)
            msg_tokens[m["id"]] = t
            total_hist_tokens += t

        auto_sum = bool(self.cfg.enable_auto_summary and conv.get("auto_summarize", 1))
        summary_reserve = (
            min(240, max(100, remaining // 3))
            if auto_sum and tier != "A" and (base_plus_user + total_hist_tokens) >= int(prompt_budget * self.cfg.summary_trigger_ratio)
            else 0
        )

        # Keep recent messages (tighter cap on simple Tier A turns)
        keep_n = min(self.cfg.recent_messages_keep, 4) if tier == "A" else self.cfg.recent_messages_keep
        recent_budget = max(0, remaining - summary_reserve)
        selected_recent: list[dict[str, Any]] = []
        used_recent_tokens = 0
        for m in reversed(all_msgs):
            mtok = msg_tokens[m["id"]]
            if len(selected_recent) >= keep_n and used_recent_tokens + mtok > recent_budget * 0.85:
                break
            if used_recent_tokens + mtok > recent_budget:
                break
            selected_recent.append(m)
            used_recent_tokens += mtok
        selected_recent.reverse()

        selected_ids = {m["id"] for m in selected_recent}
        older_msgs = [m for m in all_msgs if m["id"] not in selected_ids]
        remaining_after_recent = max(0, remaining - used_recent_tokens)

        # Rolling summarization for omitted older messages
        summary_used = False
        summary_tokens = 0
        summary_text = ""
        if older_msgs and auto_sum and remaining_after_recent >= 100 and tier != "A":
            latest_sum = self.db.get_latest_summary(conversation_id)
            max_older_id = older_msgs[-1]["id"]
            max_sum_chars = min(1800, max(240, (remaining_after_recent - 16) * 3))
            if latest_sum and latest_sum["up_to_message_id"] >= max_older_id:
                summary_text = latest_sum["summary_text"][:max_sum_chars]
            elif (base_plus_user + total_hist_tokens) >= int(prompt_budget * self.cfg.summary_trigger_ratio):
                prior = latest_sum["summary_text"] if latest_sum else ""
                start_after = latest_sum["up_to_message_id"] if latest_sum else 0
                delta_msgs = [m for m in older_msgs if m["id"] > start_after]
                summary_text = self._build_extractive_summary(
                    delta_msgs or older_msgs, prior, max_chars=max_sum_chars
                )
                if summary_text:
                    s_tok = estimate_tokens_fallback(summary_text)
                    self.db.save_summary(conversation_id, max_older_id, summary_text, s_tok)

            if summary_text:
                s_tok = estimate_tokens_fallback(summary_text) + 14
                if s_tok <= remaining_after_recent:
                    sys_parts.append(f"Conversation summary of earlier turns:\n{summary_text}")
                    summary_tokens = s_tok
                    remaining_after_recent -= s_tok
                    summary_used = True

        # Relevant historical turns via FTS5 (skipped on casual Tier A turns)
        retrieved_msgs: list[dict[str, Any]] = []
        history_fts_tokens = 0
        if (
            older_msgs
            and include_history_fts
            and self.cfg.fts_retrieval_limit > 0
            and remaining_after_recent >= 80
            and tier != "A"
        ):
            hits = self.db.search_conversation_fts(
                conversation_id,
                user_text,
                exclude_ids=selected_ids,
                limit=self.cfg.fts_retrieval_limit,
            )
            for hit in hits:
                htok = estimate_tokens_fallback(hit["content"][:600]) + 10
                if history_fts_tokens + htok <= remaining_after_recent:
                    retrieved_msgs.append(hit)
                    history_fts_tokens += htok
            if retrieved_msgs:
                rec_lines = ["Relevant excerpts from earlier messages in this conversation:"]
                for rm in retrieved_msgs:
                    rec_lines.append(f"[{rm['role']} #{rm['id']}]: {rm['content'][:600]}")
                sys_parts.append("\n".join(rec_lines))

        final_sys = "\n\n".join(p for p in sys_parts if p)
        out_msgs: list[dict[str, Any]] = []
        if final_sys:
            out_msgs.append({"role": "system", "content": final_sys})

        # Historical vision & audio attachments
        img_by_msg: dict[int, list[dict[str, Any]]] = {}
        aud_by_msg: dict[int, list[dict[str, Any]]] = {}
        if vision_supported:
            for att in self.db.get_conversation_attachments(conversation_id, kind="image"):
                if att.get("message_id"):
                    img_by_msg.setdefault(int(att["message_id"]), []).append(att)
        if audio_supported:
            for att in self.db.get_conversation_attachments(conversation_id, kind="audio"):
                if att.get("message_id"):
                    aud_by_msg.setdefault(int(att["message_id"]), []).append(att)

        for m in selected_recent:
            imgs = img_by_msg.get(m["id"], []) if m["role"] == "user" and vision_supported else []
            auds = aud_by_msg.get(m["id"], []) if m["role"] == "user" and audio_supported else []
            if imgs or auds:
                parts: list[dict[str, Any]] = [{"type": "text", "text": m["content"]}]
                for att in imgs:
                    durl = self._encode_image_data_url(att)
                    if durl:
                        parts.append({"type": "image_url", "image_url": {"url": durl}})
                for att in auds:
                    p_aud = Path(att["storage_path"])
                    if p_aud.is_file():
                        b64_a, fmt_a = read_audio_base64(p_aud, att["mime_type"])
                        parts.append({"type": "input_audio", "input_audio": {"data": b64_a, "format": fmt_a}})
                out_msgs.append({"role": m["role"], "content": parts})
            else:
                out_msgs.append({"role": m["role"], "content": m["content"]})

        # Current user turn (preserved intact; supports text + image + audio together)
        current_imgs: list[str] = []
        if vision_supported and pending_image_ids:
            for aid in pending_image_ids:
                att = self.db.get_attachment(aid)
                if att and att["conversation_id"] == conversation_id and att["kind"] == "image":
                    durl = self._encode_image_data_url(att)
                    if durl:
                        current_imgs.append(durl)

        current_auds: list[tuple[str, str]] = []
        if audio_supported and pending_audio_ids:
            for aid in pending_audio_ids:
                att = self.db.get_attachment(aid)
                if att and att["conversation_id"] == conversation_id and att["kind"] == "audio":
                    p_aud = Path(att["storage_path"])
                    if p_aud.is_file():
                        current_auds.append(read_audio_base64(p_aud, att["mime_type"]))

        attached_file_blocks: list[str] = []
        if pending_doc_ids:
            max_total_chars = max(1200, min(16000, max(300, remaining) * 3))
            per_file_cap = max(400, max_total_chars // max(1, len(pending_doc_ids)))
            used_chars = 0
            for aid in pending_doc_ids:
                att = self.db.get_attachment(aid)
                if not att or att["conversation_id"] != conversation_id:
                    continue
                if att["kind"] not in ("document", "archive", "video"):
                    continue
                snippet = str(att.get("extracted_text") or "").strip()
                if not snippet and att["kind"] == "document":
                    p_doc = Path(str(att.get("storage_path") or ""))
                    if p_doc.is_file() and str(att.get("mime_type") or "").startswith("text/"):
                        snippet = p_doc.read_text(encoding="utf-8", errors="replace").strip()
                header = f"[Attachment #{aid}: {att['filename']} ({att['kind']}, {att['mime_type']}, {att['byte_size']} bytes)]"
                if snippet:
                    avail = max(200, min(per_file_cap, max_total_chars - used_chars))
                    body_txt = snippet[:avail]
                    if len(snippet) > avail:
                        body_txt += "\n...[truncated]..."
                    block = f"{header}\n{body_txt}"
                else:
                    block = header
                attached_file_blocks.append(block)
                used_chars += len(block)

        effective_user_turn_text = user_text
        if attached_file_blocks:
            effective_user_turn_text = (
                "Attached files for this request:\n\n"
                + "\n\n".join(attached_file_blocks)
                + f"\n\nUser request:\n{user_text}"
            )

        if current_imgs or current_auds:
            u_parts: list[dict[str, Any]] = [{"type": "text", "text": effective_user_turn_text}]
            for durl in current_imgs:
                u_parts.append({"type": "image_url", "image_url": {"url": durl}})
            for b64_a, fmt_a in current_auds:
                u_parts.append({"type": "input_audio", "input_audio": {"data": b64_a, "format": fmt_a}})
            out_msgs.append({"role": "user", "content": u_parts})
        else:
            out_msgs.append({"role": "user", "content": effective_user_turn_text})

        total_prompt = (
            base_sys_tok
            + conv_sys_tok
            + mem_tokens
            + doc_tokens
            + summary_tokens
            + history_fts_tokens
            + used_recent_tokens
            + user_tok
            + tool_schema_tokens
        )
        if client is not None:
            exact = await client.count_chat_tokens(out_msgs)
            if exact is not None and exact > 0:
                total_prompt = exact + tool_schema_tokens

        breakdown = {
            "system": base_sys_tok + conv_sys_tok,
            "memory": mem_tokens,
            "documents": doc_tokens,
            "summary": summary_tokens,
            "history_fts": history_fts_tokens,
            "recent_turns": used_recent_tokens,
            "current_turn": user_tok,
            "tool_schemas": tool_schema_tokens,
            "reserve_output": reserve,
        }

        return ContextBudgetResult(
            messages=out_msgs,
            context_limit=context_limit,
            reserve_output=reserve,
            prompt_tokens_used=total_prompt,
            utilisation_ratio=total_prompt / max(1, context_limit),
            included_message_ids=[m["id"] for m in selected_recent],
            retrieved_message_ids=[m["id"] for m in retrieved_msgs],
            dropped_message_count=max(0, len(older_msgs) - len(retrieved_msgs)),
            summary_used=summary_used,
            rag_chunks_used=len(doc_chunks),
            memories_used=memories_used,
            tool_schema_tokens=tool_schema_tokens,
            tier=tier,
            overflow_warning=overflow_warning,
            breakdown=breakdown,
        )
