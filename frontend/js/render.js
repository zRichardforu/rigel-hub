// Safe Markdown + KaTeX + Syntax Highlighting + DOMPurify XSS sanitization

export function renderInferenceStats(metrics) {
  if (!metrics?.inference_steps?.length) return null;
  const panel = document.createElement("details");
  panel.className = "turn-metrics-details";
  const title = document.createElement("summary");
  title.textContent = "Inference statistics";
  panel.append(title);
  const total = document.createElement("div");
  total.className = "turn-metrics-body";
  total.textContent = `Whole turn: ${metrics.step_count} inference steps, ${metrics.prompt_tokens ?? "?"} prompt tokens, ${metrics.completion_tokens ?? "?"} emitted tokens. Inference wall time: ${metrics.inference_wall_ms?.toFixed(0) ?? "?"} ms. Physical SSD reads: unavailable.`;
  panel.append(total);
  const totals = metrics.mtp_turn_totals;
  if (totals) {
    const reads = document.createElement("div");
    reads.textContent = `Generation logical read bytes: target ${totals.generation_logical_read_bytes?.target ?? "?"}, MTP ${totals.generation_logical_read_bytes?.mtp ?? "?"}; per post-prefill emission ${totals.generation_logical_read_bytes_per_emitted?.toFixed(1) ?? "?"}.`;
    panel.append(reads);
  }
  for (const step of metrics.inference_steps) {
    const row = document.createElement("div");
    row.className = "turn-metrics-body";
    const mtp = step.rigel_mtp;
    let text = `Step ${step.step_index} (${step.label}): prefill ${step.prompt_tps ?? "?"} tok/s, generation ${step.gen_tps ?? "?"} tok/s; proposed ${step.draft_n ?? "?"}, accepted ${step.draft_n_accepted ?? "?"}, acceptance ${step.draft_acceptance == null ? "?" : (step.draft_acceptance * 100).toFixed(1) + "%"}, verification passes ${step.draft_verification_passes ?? "?"}.`;
    if (mtp) {
      text += ` Draft maximum ${mtp.configured_max ?? "?"}, selected ${mtp.selected_length ?? "?"}, effective ${mtp.effective_length ?? "?"}. Decision: ${mtp.decision_reason ?? "?"}. Generation logical bytes/emission: ${mtp.generation_read_bytes_per_emitted ?? "?"}. GPU hits/misses ${mtp.generation_gpu_hits ?? "?"}/${mtp.generation_gpu_misses ?? "?"}; uploads ${mtp.generation_upload_bytes ?? "?"} bytes. Managed headroom: host ${mtp.host_managed_available ?? "?"}, device ${mtp.device_managed_available ?? "?"} bytes.`;
      for (const name of ["target", "mtp"]) {
        const group = mtp.groups?.[name] || {};
        text += ` ${name} generation reads ${group.generation_read_bytes ?? "?"} bytes, host hits/misses ${group.generation_host_hits ?? "?"}/${group.generation_host_misses ?? "?"}.`;
      }
    }
    row.textContent = text;
    panel.append(row);
  }
  return panel;
}

function extractCodeBlocks(src) {
  const blocks = [];
  const out = src.replace(/```[\s\S]*?```|`[^`\n]+`/g, (m) => {
    const idx = blocks.length;
    blocks.push(m);
    return `@@RIGELCODE_${idx}@@`;
  });
  return { out, blocks };
}

function restoreCodeBlocks(src, blocks) {
  return src.replace(/@@RIGELCODE_(\d+)@@/g, (_, idx) => blocks[Number(idx)] ?? "");
}

function extractMath(src) {
  const maths = [];
  const push = (tex, display) => {
    const id = maths.length;
    maths.push({ tex, display });
    return `@@RIGELMATH_${id}@@`;
  };

  let s = src.replace(/\$\$([\s\S]+?)\$\$/g, (_, tex) => push(tex, true));
  s = s.replace(/\\\[([\s\S]+?)\\\]/g, (_, tex) => push(tex, true));
  s = s.replace(/\\\((.+?)\\\)/g, (_, tex) => push(tex, false));
  s = s.replace(/(?<!\\)\$(?!\s)([^$\n]+?)(?<!\s)\$/g, (full, tex) => {
    if (/^\d+([.,]\d+)?$/.test(tex.trim())) return full;
    return push(tex, false);
  });
  return { s, maths };
}

function closeOpenCodeFence(text) {
  const fences = (text.match(/```/g) || []).length;
  return fences % 2 === 1 ? text + "\n```" : text;
}

export function renderMarkdownAndMath(rawText) {
  const safeInput = closeOpenCodeFence(String(rawText || ""));
  const { out: noCode, blocks } = extractCodeBlocks(safeInput);
  const { s: noMath, maths } = extractMath(noCode);
  const preMarkdown = restoreCodeBlocks(noMath, blocks);

  let html = "";
  if (window.marked) {
    html = window.marked.parse(preMarkdown, { gfm: true, breaks: true });
  } else {
    const div = document.createElement("div");
    div.textContent = safeInput;
    html = div.innerHTML;
  }

  let clean = window.DOMPurify
    ? window.DOMPurify.sanitize(html, {
        FORBID_TAGS: ["script", "style", "iframe", "object", "embed", "form", "input", "textarea", "svg"],
        FORBID_ATTR: ["style", "onerror", "onload", "onclick", "onmouseover"],
      })
    : html;

  clean = clean.replace(/@@RIGELMATH_(\d+)@@/g, (_, idx) => {
    const item = maths[Number(idx)];
    if (!item) return "";
    if (window.katex) {
      try {
        return window.katex.renderToString(item.tex, {
          displayMode: item.display,
          throwOnError: false,
          strict: false,
          trust: false,
        });
      } catch {}
    }
    const span = document.createElement("span");
    span.textContent = item.display ? `$$${item.tex}$$` : `$${item.tex}$`;
    return span.outerHTML;
  });

  const container = document.createElement("div");
  container.innerHTML = clean;

  for (const a of container.querySelectorAll("a[href]")) {
    try {
      const u = new URL(a.getAttribute("href"), window.location.origin);
      if (!["http:", "https:"].includes(u.protocol)) {
        a.removeAttribute("href");
      } else {
        a.setAttribute("target", "_blank");
        a.setAttribute("rel", "noopener noreferrer");
      }
    } catch {
      a.removeAttribute("href");
    }
  }

  for (const img of container.querySelectorAll("img[src]")) {
    const rawSrc = (img.getAttribute("src") || "").trim();
    const safeLocal = rawSrc.startsWith("/api/artifacts/") || rawSrc.startsWith("/api/attachments/") || rawSrc.startsWith("data:image/");
    if (!safeLocal) {
      img.remove();
      continue;
    }
    img.style.maxWidth = "100%";
    img.style.borderRadius = "10px";
    img.addEventListener("error", () => img.remove(), { once: true });
  }

  for (const tbl of container.querySelectorAll("table")) {
    if (tbl.parentElement?.classList?.contains("table-wrap")) continue;
    const wrap = document.createElement("div");
    wrap.className = "table-wrap";
    tbl.parentNode.insertBefore(wrap, tbl);
    wrap.appendChild(tbl);
  }

  for (const pre of container.querySelectorAll("pre")) {
    const code = pre.querySelector("code");
    if (code && window.hljs) {
      try {
        window.hljs.highlightElement(code);
      } catch {}
    }
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "copy-code-btn";
    btn.textContent = "Copy";
    btn.onclick = async () => {
      const txt = code ? code.textContent : pre.textContent;
      try {
        await navigator.clipboard.writeText(txt);
        btn.textContent = "Copied";
        setTimeout(() => { btn.textContent = "Copy"; }, 1200);
      } catch {
        btn.textContent = "Failed";
      }
    };
    pre.appendChild(btn);
  }

  return container;
}
