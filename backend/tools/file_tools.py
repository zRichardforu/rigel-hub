"""Lightweight file tools: validate and register actual bytes before returning success."""
from __future__ import annotations

import json
from pathlib import Path

from backend.files.formats import available_formats, generate_file
from backend.files.service import export_bytes, register_file
from .registry import ToolContext, ToolDefinition, ToolExecutionResult, ToolRegistry


def register_file_tools(registry: ToolRegistry, root: Path):
    def admit(ctx, size):
        if len(ctx.pending_artifacts) >= 32 or sum(a["byte_size"] for a in ctx.pending_artifacts) + size > 16_000_000:
            raise ValueError("Message artifact limit reached")

    async def create(args, ctx: ToolContext):
        raw, _ = generate_file(args["filename"], args["content"])
        admit(ctx, len(raw))
        art = register_file(ctx.db, root, ctx.conversation_id, ctx.message_id, args["filename"], raw)
        ctx.pending_artifacts.append(art)
        return ToolExecutionResult(tool_name="create_file", output=json.dumps({"verified": True, "artifact": art}), artifacts=[art])

    async def create_batch(args, ctx: ToolContext):
        files = args.get("files")
        if not isinstance(files, list) or not files:
            raise ValueError("files must be a non-empty array of {filename, content} objects")
        if len(files) > 16:
            raise ValueError("At most 16 files per create_files batch")
        created: list[dict] = []
        for item in files:
            if not isinstance(item, dict) or "filename" not in item or "content" not in item:
                raise ValueError("Each item in files must include filename and content")
            fname = str(item["filename"])
            content = str(item["content"])
            raw, _ = generate_file(fname, content)
            admit(ctx, len(raw))
            art = register_file(ctx.db, root, ctx.conversation_id, ctx.message_id, fname, raw)
            ctx.pending_artifacts.append(art)
            created.append(art)
        return ToolExecutionResult(
            tool_name="create_files",
            output=json.dumps({"verified": True, "count": len(created), "artifacts": created}),
            artifacts=created,
        )

    async def export(args, ctx: ToolContext):
        ids = args["artifact_ids"]
        if not all(isinstance(a, int) and not isinstance(a, bool) for a in ids):
            raise ValueError("artifact_ids must contain integers")
        name = args.get("filename") or "files.zip"
        raw = export_bytes(ctx.db, root, ctx.conversation_id, ids, name)
        admit(ctx, len(raw))
        art = register_file(ctx.db, root, ctx.conversation_id, ctx.message_id, name, raw)
        ctx.pending_artifacts.append(art)
        return ToolExecutionResult(tool_name="export_files", output=json.dumps({"verified": True, "artifact": art}), artifacts=[art])

    formats = available_formats()
    docs = [ext for ext, info in formats["documents"].items() if info["available"]]
    registry.register(ToolDefinition(name="create_file", category="python",
        description="Create a verified downloadable file without executing code. Text/source UTF-8 formats: " + ", ".join(formats["text"]) + ", Makefile, Dockerfile. Available documents: " + (", ".join(docs) or "none; document libraries unavailable") + ". XLSX/ODS content is a JSON array of rows (or CSV); PPTX accepts JSON slides or '---' separated markdown sections; DOCX/ODT/PDF accept plain text.",
        short_description="Create a verified text, source, or document file (XLSX, DOCX, PDF, PPTX, ODT, ODS).",
        parameters={"type": "object", "properties": {"filename": {"type": "string", "maxLength": 240},
                     "content": {"type": "string", "maxLength": 512000}}, "required": ["filename", "content"]}, handler=create))
    registry.register(ToolDefinition(name="create_files", category="python",
        description="Create multiple verified downloadable text, source, or document files in one call without executing code.",
        short_description="Create multiple verified downloadable files at once.",
        parameters={
            "type": "object",
            "properties": {
                "files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "filename": {"type": "string", "maxLength": 240},
                            "content": {"type": "string", "maxLength": 512000},
                        },
                        "required": ["filename", "content"],
                    },
                }
            },
            "required": ["files"],
        },
        handler=create_batch))
    registry.register(ToolDefinition(name="export_files", category="python", description="Export verified artifact IDs from this conversation to a ZIP or TAR.GZ. No host paths.",
        parameters={"type": "object", "properties": {"artifact_ids": {"type": "array"}, "filename": {"type": "string", "maxLength": 240}},
                    "required": ["artifact_ids"]}, handler=export))
