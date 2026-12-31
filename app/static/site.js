"use strict";
{
  const $ = (id) => document.getElementById(id);
  const DAY = 864e5, PIX_FEE = 35, STARS = { week: 90, month: 180 };
  const money = (c) => "R$ " + (c / 100).toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const cents = (el) => { const n = Math.round(parseFloat(el.value.replace(/\./g, "").replace(",", ".")) * 100); return n > 0 ? n : 0; };
  const day = (d) => d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" });
  const fixed = +$("bars").dataset.fixed, bp = +$("bars").dataset.bp;
  const ours = (c) => Math.min(c, Math.round(c * bp / 1e4) + fixed);
  const group = () => $("d-group").value.trim() || "Seu grupo";

  // Cria elementos sem innerHTML: o nome do grupo é digitado pelo visitante.
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  let s;

  const add = (node) => { $("talk").append(node); $("talk").scrollTop = $("talk").scrollHeight; return node; };
  const say = (text, cls = "") => add(el("div", "msg " + cls, text));
  const log = (text) => { const li = el("li"); li.append(el("time", "", day(s.now)), el("span", "", text)); $("log").prepend(li); };
  const keys = (list, to) => {
    const box = el("div", "keys");
    for (const [text, run] of list) {
      const b = el("button", "", text); b.type = "button";
      b.onclick = () => { box.querySelectorAll("button").forEach((x) => { x.disabled = true; }); run(); };
      box.append(b);
    }
    if (to) to.append(box); else add(box);
  };
  const paint = () => {
    $("k-net").textContent = money(s.net); $("k-star").textContent = "⭐ " + s.stars; $("k-act").textContent = s.inside ? 1 : 0;
    $("t-friend").disabled = !s.paid || s.friend; $("t-27").disabled = !s.inside || s.left() <= 3; $("t-end").disabled = !s.inside;
  };
  const head = (a, b) => { $("p-title").textContent = a; $("p-sub").textContent = b; };
  const asBot = () => head("Bot " + group(), "bot");

  const plansStars = (renew) => keys([
    ["7 dias por ⭐ " + STARS.week, () => invoice(7, STARS.week, renew)],
    ["30 dias por ⭐ " + STARS.month, () => invoice(30, STARS.month, renew)]]);
  const invoice = (days, stars, renew) => {
    say(`${group()}, ${days} dias\nValor: ⭐ ${stars}`);
    keys([["Pagar ⭐ " + stars, () => {
      s.stars += stars; log(`${renew ? "Renovação" : "Venda"} em Stars confirmada: ⭐ ${stars}`); grant(days, renew);
    }]]);
  };
  const grant = (days, renew) => {
    const base = s.until > s.now ? s.until : s.now;
    s.until = new Date(+base + days * DAY); s.paid = true;
    say(`✅ Pagamento confirmado!\nPlano: ${days} dias`);
    say(`🔓 Seu acesso está liberado até: ${day(s.until)}` + (s.inside ? "\n\nOs dias novos foram somados aos que restavam." : "\n\nO convite é pessoal: só a sua conta do Telegram será aprovada."));
    if (s.inside) log("Acesso estendido até " + day(s.until));
    else keys([["Entrar em " + group(), () => { s.inside = true; say(`Pedido aprovado. Você entrou em ${group()}.`, "sys"); log("Entrada aprovada: Ana Souza"); paint(); }]]);
    paint();
  };

  const web = () => {
    $("talk").replaceChildren(); head("Página de pagamento", "aberta pelo link da sua bio");
    const c = cents($("d-price")), p = el("div", "page");
    p.append(el("b", "", group()), el("div", "", "30 dias de acesso"), el("strong", "", money(c)), el("small", "", "Pagamento único. Não há cobrança automática no vencimento."));
    add(p);
    keys([["Pagar com Pix", () => {
      const q = el("div", "page"); q.append(el("b", "", `Pague ${money(c)} com Pix`), code(), el("small", "", "QR Code ilustrativo. Esta página avisa sozinha quando o pagamento cair."));
      $("talk").replaceChildren(q);
      keys([["Simular o pagamento", () => {
        const fee = ours(c), net = Math.max(0, c - fee - PIX_FEE);
        s.net += net; log(`Pix de ${money(c)} confirmado. Taxas ${money(fee + PIX_FEE)}, líquido ${money(net)}`); paint();
        const ok = el("div", "page"); ok.append(el("b", "", "Pagamento confirmado"), el("div", "", "Agora receba seu convite no Telegram."));
        $("talk").replaceChildren(ok);
        keys([["Abrir o Telegram e entrar", () => { $("talk").replaceChildren(); asBot(); say("Iniciar", "me"); grant(30); }]], ok);
      }]], q);
    }]], p);
  };
  const code = () => {
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"); let d = "", r = 7;
    const mark = (x, y) => { d += `M${x} ${y}h7v7h-7zM${x + 1} ${y + 1}v5h5v-5zM${x + 2} ${y + 2}h3v3h-3z`; };
    mark(0, 0); mark(18, 0); mark(0, 18);
    for (let y = 0; y < 25; y++) for (let x = 0; x < 25; x++) {
      r = (r * 73 + 41) % 997;
      if (!((x < 8 && y < 8) || (x > 16 && y < 8) || (x < 8 && y > 16)) && r % 2) d += `M${x} ${y}h1v1h-1z`;
    }
    const path = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 25 25"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "QR Code ilustrativo");
    path.setAttribute("d", d); path.setAttribute("fill", "#08233f"); path.setAttribute("fill-rule", "evenodd"); svg.append(path);
    return svg;
  };

  const reset = (via) => {
    const now = new Date(); now.setHours(12, 0, 0, 0);
    s = { via, now, until: 0, net: 0, stars: 0, inside: false, paid: false, friend: false, left: () => Math.round((s.until - s.now) / DAY) };
    $("talk").replaceChildren(); $("log").replaceChildren();
    document.querySelectorAll("[data-via]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.via === via)));
    $("d-price-box").hidden = via !== "web"; // no Telegram o preço é em Stars
    log("Bot no ar, esperando a primeira venda");
    if (via === "web") web();
    else { asBot(); say("Iniciar", "me"); say("Olá, Ana! 👋\n\nEscolha um plano para ter acesso:"); plansStars(); }
    paint();
  };
  const stale = () => { $("talk").querySelectorAll(".keys button").forEach((b) => { b.disabled = true; }); };
  // Quem comprou por Pix renova em Stars pelo bot: dentro do Telegram o bot só vende em Stars.
  $("t-friend").onclick = () => { s.friend = true; say("Outra pessoa abriu o convite da Ana e foi recusada.", "sys"); log("Entrada recusada: conta diferente da que comprou"); paint(); };
  $("t-27").onclick = () => {
    s.now = new Date(+s.until - 3 * DAY); stale();
    say(`⏰ Ana, seu acesso a ${group()} vence em ${day(s.until)}.\n\nRenove agora: o novo período é somado ao que ainda resta.`);
    log("Lembrete de renovação enviado"); plansStars(true); paint();
  };
  $("t-end").onclick = () => {
    s.now = new Date(+s.until); s.inside = false; s.paid = false; stale();
    say(`Ana saiu de ${group()}: o acesso venceu.`, "sys"); say(`Seu acesso a ${group()} venceu. Quando quiser voltar, é só escolher um plano.`);
    log("Acesso vencido: membro removido"); plansStars(true); paint();
  };
  $("t-reset").onclick = () => reset(s.via);
  document.querySelectorAll("[data-via]").forEach((b) => { b.onclick = () => reset(b.dataset.via); });
  for (const id of ["d-group", "d-price"]) $(id).oninput = () => reset(s.via);

  const calc = () => {
    const c = cents($("c-price")), n = Math.min(parseInt($("c-qty").value.replace(/\D/g, ""), 10) || 0, 999999);
    const rows = [["PixBot Pro + Pix", ours(c) + PIX_FEE], ["5% por venda + Pix", Math.round(c * .05) + PIX_FEE], ["R$ 1,00 + 8%, Pix incluído", 100 + Math.round(c * .08)]].map(([t, f]) => [t, Math.min(c, f) * n]);
    const top = Math.max(1, ...rows.map((r) => r[1]));
    $("bars").replaceChildren(...rows.map(([t, f]) => {
      const row = el("div", "row"), p = el("p"), bar = el("i");
      p.append(el("span", "", t), el("b", "", money(f))); bar.style.width = f / top * 100 + "%"; row.append(p, bar); return row;
    }));
    $("c-net").textContent = money(c * n - rows[0][1]);
  };
  for (const id of ["c-price", "c-qty"]) $(id).oninput = calc;
  try { const t = localStorage.getItem("theme"); if (t && !document.documentElement.dataset.theme) document.documentElement.dataset.theme = t; } catch { /* sem armazenamento */ }
  reset("tg"); calc();
}
