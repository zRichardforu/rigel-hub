"""Unified non-destructive host acceptance and live GPU/tool validation runner for Rigel AI Platform."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HUB_ROOT = Path(__file__).resolve().parents[1]
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from backend.config.loader import load_config
from backend.config.schema import ToolsConfig
from backend.files.formats import available_formats, generate_file
from backend.inference.capabilities import probe_backend_capabilities
from backend.inference.rigel import RigelCppBackend
from backend.models.catalog import ModelCatalog
from backend.models.memory import probe_system_memory
from backend.security.network_status import inspect_gateway_and_adguard
from backend.tools.sandbox import SandboxExecutor
from scripts.render_adguard_config import render_adguard_runtime


def _read_vram_used_mib(card: str = "card1") -> float | None:
    p = Path(f"/sys/class/drm/{card}/device/mem_info_vram_used")
    if not p.is_file():
        return None
    try:
        return round(int(p.read_text().strip()) / (1024 * 1024), 1)
    except Exception:
        return None


def _read_swap_used_mib() -> float:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("SwapTotal:"):
                total = int(line.split()[1]) / 1024.0
            elif line.startswith("SwapFree:"):
                free = int(line.split()[1]) / 1024.0
        return round(max(0.0, total - free), 1)
    except Exception:
        return 0.0


def _read_vmhwm_mib(pid: int) -> float | None:
    p = Path(f"/proc/{pid}/status")
    if not p.is_file():
        return None
    try:
        for line in p.read_text().splitlines():
            if line.startswith("VmHWM:"):
                return round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        return None
    return None


def _check_static_and_sandbox() -> dict[str, Any]:
    cfg, _ = load_config(base_dir=HUB_ROOT)
    rigel = RigelCppBackend(cfg)
    prov = rigel.provenance()
    caps = rigel.capabilities(refresh=True)
    mem = probe_system_memory(rigel.inspect_binary)
    cat = ModelCatalog(cfg)
    entries = cat.scan()
    labels = [e.label for e in entries]
    ids = [e.id for e in entries]

    fmts = available_formats()
    doc_results: dict[str, bool] = {}
    samples = {
        "a.xlsx": '[["k","v"],["x",1]]',
        "a.docx": "Doc check",
        "a.pdf": "PDF check",
        "a.pptx": '[{"title":"Slide","bullets":["ok"]}]',
        "a.odt": "# ODT\nok",
        "a.ods": '[["k","v"],["x",2]]',
    }
    for fname, body in samples.items():
        ext = "." + fname.rsplit(".", 1)[1]
        try:
            raw, _ = generate_file(fname, body)
            doc_results[ext] = len(raw) > 50
        except Exception:
            doc_results[ext] = False

    async def _bwrap_probe() -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            sb = SandboxExecutor(ToolsConfig(), artifacts_dir=tp / "arts", sessions_dir=tp / "sess")
            backend = sb.detect_backend()
            if backend != "bwrap":
                return {"backend": backend, "ok": False}
            res = await sb.execute("import matplotlib.pyplot as plt\nprint(169**2)\nplt.plot([0,1],[0,1])\nplt.savefig('/tmp/rigel_plots/p.png')\nplt.show()", conversation_id=1)
            return {
                "backend": backend,
                "ok": res.ok and "28561" in res.stdout and len(res.artifacts) == 1,
                "artifact_count": len(res.artifacts),
            }

    bwrap_res = asyncio.run(_bwrap_probe())
    return {
        "provenance_ok": prov.get("status") == "verified" and prov.get("ldd_ok") is True,
        "provenance": {k: prov.get(k) for k in ("status", "ldd_ok", "commit", "binary_version", "missing_shared_libs")},
        "discrete_vulkan_device": caps.discrete_vulkan_device,
        "system_memory": mem,
        "catalog_count": len(entries),
        "unique_labels": len(labels) == len(set(labels)),
        "unique_ids": len(ids) == len(set(ids)),
        "documents_ok": all(doc_results.values()),
        "document_adapters": doc_results,
        "bwrap": bwrap_res,
        "networking_status": inspect_gateway_and_adguard(cfg),
    }


def _run_opt_in_network_checks() -> dict[str, Any]:
    out: dict[str, Any] = {"dns_unchanged": True, "adguard_ok": False, "searxng_reachable": False}
    before = Path("/etc/resolv.conf").read_bytes()
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        shutil.copytree(HUB_ROOT / "infrastructure", tp / "infrastructure")
        shutil.copy(HUB_ROOT / "config.example.toml", tp / "config.toml")
        yaml_p = render_adguard_runtime(base_dir=tp)
        out["adguard_config_rendered"] = yaml_p.is_file()
        if shutil.which("podman"):
            chk = subprocess.run(
                [
                    "podman",
                    "run",
                    "--rm",
                    "-v",
                    f"{tp / 'data' / 'adguard' / 'conf'}:/opt/adguardhome/conf:Z",
                    "-v",
                    f"{tp / 'data' / 'adguard' / 'work'}:/opt/adguardhome/work:Z",
                    "docker.io/adguard/adguardhome@sha256:53ab56791bd418ba6675f8a57ff48e4c24333cfe01dd522af9373d33527ce54d",
                    "--check-config",
                    "--no-check-update",
                    "-c",
                    "/opt/adguardhome/conf/AdGuardHome.yaml",
                    "-w",
                    "/opt/adguardhome/work",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            out["adguard_ok"] = chk.returncode == 0
    out["dns_unchanged"] = Path("/etc/resolv.conf").read_bytes() == before
    return out


def _run_live_inference_suite(models_filter: list[str] | None = None) -> dict[str, Any]:
    from fastapi.testclient import TestClient
    from PIL import Image
    from backend.main import create_app

    cfg_orig, _ = load_config(base_dir=HUB_ROOT)
    results: dict[str, Any] = {"benchmarks": [], "e2e_prompts": []}

    with tempfile.TemporaryDirectory() as td:
        tp = Path(td)
        # Copy real config.toml pointing to real model directories, isolated DB/artifacts/logs in tmp
        cfg_txt = (HUB_ROOT / "config.toml").read_text(encoding="utf-8") if (HUB_ROOT / "config.toml").is_file() else ""
        (tp / "config.toml").write_text(cfg_txt or (HUB_ROOT / "config.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
        app = create_app(config_path=tp / "config.toml", base_dir=tp)
        with TestClient(app) as client:
            setup_res = client.post("/api/auth/setup", json={"username": "rigel", "password": "rigeltestpass123"})
            csrf = setup_res.json()["csrf_token"]
            headers = {"X-CSRF-Token": csrf}
            state = app.state.hub

            matrix_keys = [
                "llama3.2-1b-uncensored.gguf",
                "qwen3-4b-abliterated-q4_k_m.gguf",
                "qwen3.5-Q4_K_M.gguf",
                "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf",
                "Meta-Llama-3.1-8B-Instruct-abliterated.Q4_K_M.gguf",
                "Qwen3-14B-abliterated.i1-IQ1_S.gguf",
                "gemma4-e4b-Q4_K_M.gguf",
                "gemma-4-26B-A4B-it-abliterated.i1-IQ1_S.gguf",
                "Huihui-Qwen3.8-27B-abliterated-UD-IQ2_S-MTP.gguf",
                "Qwen_Qwen3.6-35B-A3B-Q4_K_M.gguf",
            ]
            if models_filter:
                matrix_keys = [m for m in matrix_keys if m in models_filter or any(f.lower() in m.lower() for f in models_filter)]

            async def _bench_one(mid: str) -> dict[str, Any]:
                entry = state.catalog.get(mid)
                if not entry or not entry.available:
                    return {"model": mid, "skipped": True, "reason": getattr(entry, "availability_note", "missing")}
                await state.inference.unload()
                await asyncio.sleep(0.4)
                swap_before = _read_swap_used_mib()
                vram_before = _read_vram_used_mib("card1") or 0.0
                t0 = time.perf_counter()
                try:
                    await state.inference.ensure_loaded(entry)
                    load_s = round(time.perf_counter() - t0, 2)
                    pid = state.inference._proc.pid if state.inference._proc else None
                    rss_mib = _read_vmhwm_mib(pid) if pid else None
                    vram_after = _read_vram_used_mib("card1") or 0.0

                    req_payload = {
                        "messages": [{"role": "user", "content": "What is 7*8? Answer briefly in one sentence."}],
                        "temperature": 0.2,
                        "max_tokens": 160,
                    }
                    t1 = time.perf_counter()
                    ttft_ms = None
                    gen_text = ""
                    timings: dict[str, Any] = {}
                    async for chunk in state.inference.client.stream_chat(req_payload):
                        if chunk.timings:
                            timings.update(chunk.timings)
                            if ttft_ms is None and chunk.timings.get("_ttft_ms") is not None:
                                ttft_ms = round(float(chunk.timings["_ttft_ms"]), 1)
                        if chunk.content or chunk.reasoning:
                            if ttft_ms is None:
                                ttft_ms = round((time.perf_counter() - t1) * 1000.0, 1)
                            if chunk.content:
                                gen_text += chunk.content
                    rss_post = _read_vmhwm_mib(pid) if pid else rss_mib
                    vram_peak = _read_vram_used_mib("card1") or vram_after
                    swap_after = _read_swap_used_mib()
                    return {
                        "model": entry.id,
                        "label": entry.label,
                        "profile_key": entry.profile_key,
                        "ok": bool(gen_text.strip() or timings),
                        "load_s": load_s,
                        "ttft_ms": ttft_ms,
                        "prompt_tps": round(float(timings.get("prompt_per_second") or 0.0), 2) if timings.get("prompt_per_second") else None,
                        "gen_tps": round(float(timings.get("predicted_per_second") or 0.0), 2) if timings.get("predicted_per_second") else None,
                        "rss_mib": rss_post,
                        "vram_delta_mib": round(max(0.0, vram_peak - vram_before), 1),
                        "swap_delta_mib": round(swap_after - swap_before, 1),
                        "sample": gen_text.strip()[:120],
                    }
                except Exception as exc:
                    return {"model": entry.id, "label": entry.label, "ok": False, "error": str(exc)}
                finally:
                    await state.inference.unload()

            for mid in matrix_keys:
                rec = client.portal.call(_bench_one, mid)  # type: ignore[attr-defined]
                results["benchmarks"].append(rec)
                print(json.dumps(rec, ensure_ascii=False), file=sys.stderr, flush=True)

            # Stage B: End-to-end Hub prompts (gemma4-e4b) using real GPU + real bwrap sandbox
            if not models_filter or any("gemma" in f.lower() for f in models_filter):
                cid = client.post("/api/conversations", json={"title": "LiveAcceptance"}, headers=headers).json()["conversation"]["id"]

                def _run_prompt(prompt: str, *, model_id: str = "gemma4-e4b-Q4_K_M.gguf", att_ids: list[int] | None = None) -> dict[str, Any]:
                    r = client.post(
                        "/api/chat/stream",
                        json={"conversation_id": cid, "model_id": model_id, "text": prompt, "attachment_ids": att_ids or []},
                        headers=headers,
                    )
                    evs = [json.loads(ln) for ln in r.text.splitlines() if ln.strip()]
                    done = next((e for e in evs if e.get("type") == "done"), {})
                    conv_after = client.get(f"/api/conversations/{cid}").json()
                    txt = str((conv_after.get("messages") or [{}])[-1].get("content") or "")
                    downloads_ok = True
                    for art in (done.get("artifacts") or []):
                        dl = client.get(f"/api/artifacts/{art['id']}?download=1")
                        if dl.status_code != 200 or len(dl.content) == 0:
                            downloads_ok = False
                    return {
                        "prompt": prompt,
                        "status": r.status_code,
                        "done_status": done.get("status"),
                        "tools_used": (done.get("orchestration") or {}).get("tools_used", []),
                        "artifact_names": [a.get("filename") for a in (done.get("artifacts") or [])],
                        "artifact_ids": [a.get("id") for a in (done.get("artifacts") or [])],
                        "downloads_ok": downloads_ok,
                        "text_preview": txt.strip()[:200],
                    }

                for p in (
                    "Explain how a hash table handles collisions.",
                    "Calc 169**2 using python",
                    "Create two separate plots: y = x^2 and y = x^3",
                    "Use your tool and give me visualisation. Not code",
                    "Explain how Matplotlib works.",
                    "Plot y = tan(x) from -4 to 4",
                    "Create a verified downloadable file main.cpp containing a C++ Hello World program.",
                    "Generate report.xlsx with headers Item and Qty and rows [['GPU', 1], ['RAM', 16]].",
                ):
                    pr = _run_prompt(p)
                    results["e2e_prompts"].append(pr)
                    print(json.dumps(pr, ensure_ascii=False), file=sys.stderr, flush=True)

                # Multimodal check on gemma4-e4b: image + text attachment
                img_path = tp / "red.png"
                Image.new("RGB", (64, 64), color=(220, 20, 20)).save(img_path)
                up1 = client.post(f"/api/conversations/{cid}/attachments", files={"file": ("red.png", img_path.read_bytes(), "image/png")}, headers=headers).json()["attachment"]["id"]
                up2 = client.post(f"/api/conversations/{cid}/attachments", files={"file": ("note.txt", b"SecretCode=RIGEL777\n", "text/plain")}, headers=headers).json()["attachment"]["id"]
                mm_res = _run_prompt("What color is the attached image and what is the SecretCode in note.txt?", att_ids=[up1, up2])
                results["e2e_prompts"].append(mm_res)
                print(json.dumps(mm_res, ensure_ascii=False), file=sys.stderr, flush=True)

                # Export Markdown verification + edit-message check
                md_res = client.get(f"/api/conversations/{cid}/export?format=markdown")
                conv_msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
                last_u = next(m for m in reversed(conv_msgs) if m["role"] == "user")
                edit_res = client.post(
                    f"/api/conversations/{cid}/edit-message",
                    json={"message_id": last_u["id"], "content": "What color is the attached image? Answer in 3 words."},
                    headers=headers,
                )
                edited_stream = client.post(
                    "/api/chat/stream",
                    json={
                        "conversation_id": cid,
                        "model_id": "gemma4-e4b-Q4_K_M.gguf",
                        "text": "What color is the attached image? Answer in 3 words.",
                        "skip_user_insert": True,
                    },
                    headers=headers,
                )
                after_edit_msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
                results["edit_message_ok"] = (
                    edit_res.status_code == 200
                    and edited_stream.status_code == 200
                    and after_edit_msgs[-2]["role"] == "user"
                    and after_edit_msgs[-1]["role"] == "assistant"
                )
                results["export_markdown_ok"] = (
                    md_res.status_code == 200
                    and "**Tool Executions:**" in md_res.text
                    and "/api/artifacts/" in md_res.text
                )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Non-destructive Rigel AI Hub host validation")
    parser.add_argument("--live-inference", action="store_true", help="Run real Vulkan GPU + bwrap acceptance tests")
    parser.add_argument("--models", nargs="*", help="Filter live model matrix filenames/substrings")
    parser.add_argument("--network-tests", action="store_true", help="Run opt-in non-destructive AdGuard/network config checks")
    parser.add_argument("--json", action="store_true", help="Output JSON report")
    args = parser.parse_args()

    report: dict[str, Any] = {"static_and_sandbox": _check_static_and_sandbox()}
    if args.network_tests:
        report["network_tests"] = _run_opt_in_network_checks()
    if args.live_inference:
        report["live_inference"] = _run_live_inference_suite(args.models)

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        s = report["static_and_sandbox"]
        print("=== Rigel Host Validation ===")
        print(f"Provenance:   ok={s['provenance_ok']} ({s['provenance'].get('binary_version')})")
        print(f"Vulkan GPU:   {s['discrete_vulkan_device']}")
        print(f"Sandbox:      {s['bwrap']}")
        print(f"Documents:    ok={s['documents_ok']} ({s['document_adapters']})")
        print(f"Catalog:      models={s['catalog_count']} unique_labels={s['unique_labels']} unique_ids={s['unique_ids']}")
        if "network_tests" in report:
            print(f"Network/DNS:  {report['network_tests']}")

    s = report["static_and_sandbox"]
    ok = bool(s["provenance_ok"] and s["documents_ok"] and s["bwrap"].get("ok") and s["unique_labels"] and s["unique_ids"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
