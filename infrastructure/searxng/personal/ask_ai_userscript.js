// Optional Tampermonkey / Violentmonkey userscript for SearXNG Personal UI
// Adds an "Ask AI about this" action next to each search result linking directly to Rigel AI Hub.
// ==UserScript==
// @name         Rigel Search -> Ask AI Hub
// @match        http://10.77.0.1:8081/*
// @match        http://127.0.0.1:8081/*
// @grant        none
// ==/UserScript==
(function () {
  "use strict";
  const hubBase = `${window.location.protocol}//${window.location.hostname}:8000/`;
  const articles = document.querySelectorAll("article.result");
  for (const art of articles) {
    const link = art.querySelector("h3 a, h4 a");
    if (!link) continue;
    const title = (link.textContent || "").trim();
    const url = link.href;
    const btn = document.createElement("a");
    btn.textContent = "Ask AI about this";
    btn.href = `${hubBase}?ask=${encodeURIComponent("Summarize and analyze this result: " + title)}&url=${encodeURIComponent(url)}`;
    btn.target = "_blank";
    btn.rel = "noopener noreferrer";
    btn.style.cssText = "display:inline-block;margin-left:10px;font-size:0.85em;padding:2px 8px;border:1px solid #4c9aff;border-radius:6px;";
    const header = art.querySelector("h3, h4");
    if (header) header.appendChild(btn);
  }
})();
