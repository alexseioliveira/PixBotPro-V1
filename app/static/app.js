"use strict";
(() => {
  const root = document.documentElement;
  try { const t = localStorage.getItem("theme"); if (t) root.dataset.theme = t; } catch { /* sem armazenamento */ }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelector("[data-theme-toggle]")?.addEventListener("click", () => {
      const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
      root.dataset.theme = dark ? "light" : "dark";
      try { localStorage.setItem("theme", root.dataset.theme); } catch { /* idem */ }
    });

    document.addEventListener("submit", (e) => {
      const ask = e.submitter?.dataset.confirm;
      if (ask && !confirm(ask)) { e.preventDefault(); return; }
      // Evita envio duplo por clique repetido.
      if (e.submitter) setTimeout(() => { e.submitter.disabled = true; setTimeout(() => { e.submitter.disabled = false; }, 8000); });
    });

    document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
      const label = b.textContent;
      try { await navigator.clipboard.writeText(b.dataset.copy); b.textContent = "Copiado"; } catch { prompt("Copie o texto:", b.dataset.copy); }
      setTimeout(() => { b.textContent = label; }, 2000);
    }));

    // No celular cada linha de tabela vira um bloco; o rótulo vem do cabeçalho.
    document.querySelectorAll(".table table").forEach((t) => {
      const names = [...t.rows[0].cells].map((c) => c.textContent.trim());
      t.querySelectorAll("tbody tr").forEach((r) => [...r.cells].forEach((c, i) => { if (c.colSpan === 1 && names[i]) c.dataset.l = names[i]; }));
    });

    document.querySelectorAll("[data-chart]").forEach((fig) => {
      const tip = fig.querySelector(".tip");
      fig.addEventListener("pointerover", (e) => {
        const text = e.target.dataset?.tip;
        tip.hidden = !text;
        if (!text) return;
        tip.textContent = text;
        const box = e.target.getBoundingClientRect(), base = fig.getBoundingClientRect();
        const x = box.left - base.left + box.width / 2, half = tip.offsetWidth / 2;
        tip.style.left = `${Math.min(Math.max(x, half), base.width - half)}px`;
      });
      fig.addEventListener("pointerleave", () => { tip.hidden = true; });
    });

    const editor = document.querySelector("[data-editor]");
    if (editor) {
      const out = editor.querySelector("[data-preview]");
      const sample = { nome: "Ana Souza", plano: "Acesso VIP 30 dias", grupo: "Grupo VIP", vencimento: "31/01/2027 às 20:00" };
      const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      const show = (el) => {
        out.innerHTML = esc(el.value).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/__(.+?)__/g, "<i>$1</i>")
          .replace(/\{(\w+)\}/g, (m, k) => (k in sample ? esc(sample[k]) : m)).replace(/\n/g, "<br>");
      };
      editor.addEventListener("focusin", (e) => { if (e.target.matches("textarea")) show(e.target); });
      editor.addEventListener("input", (e) => { if (e.target.matches("textarea")) show(e.target); });
      show(editor.querySelector("textarea"));
    }

    const order = document.querySelector("[data-order]");
    if (order && ["pending", "expired"].includes(order.dataset.order)) {
      const timer = setInterval(async () => {
        try {
          const r = await fetch(order.dataset.statusUrl);
          if (r.ok && (await r.json()).status !== order.dataset.order) { clearInterval(timer); location.reload(); }
        } catch { /* sem conexão: tenta na próxima */ }
      }, 4000);
    }
  });
})();
