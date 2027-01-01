import re
import time

import pyotp
from sqlalchemy import func, select

from app.db import new_session
from app.models import Account, Bot, Chat, Customer, Gateway, Job, Membership, Order, Plan, User
from app.routes.panel import parse_cents
from app.security import decrypt
from app.services.texts import money, to_html
from tests.conftest import PASSWORD, Seller, browser, drain, make_superadmin, member

PAGES = ["", "/bots", "/grupos", "/planos", "/assinantes", "/vendas", "/recuperacao", "/financeiro", "/integracoes", "/configuracoes", "/ajuda"]


def test_todas_as_telas_abrem_vazias_e_com_dados(seller, tg, pp):
    new = browser()
    new.post("/criar-conta", data={"name": "N", "email": "n@teste.com", "password": PASSWORD, "terms": "1"})
    seller.connect_pix()
    o = seller.checkout(seller.plan())
    pp.charges[o.provider_ref]["status"] = "paid"
    seller.pix_webhook(o)
    seller.buy_stars(5, seller.plan(name="Outro"))
    drain()
    for web in (new, seller.web):
        for p in PAGES:
            assert web.get("/painel" + p).status_code == 200, p
    assert "R$ 19,99" in seller.web.get("/painel").text
    assert seller.web.get(f"/painel/bots/{seller.bot_pk}/mensagens").status_code == 200
    for p in ("/entrar", "/criar-conta", "/termos", "/privacidade"):
        assert browser().get(p).status_code == 200


def test_um_cliente_nao_alcanca_dados_de_outro(seller, tg, pp):
    b = Seller(tg, 222222, "b@teste.com")
    b.connect_pix()
    plan = b.plan(name="Segredo do B")
    o = b.checkout(plan)
    b.buy_stars(5, plan)
    with new_session() as s:
        mid = s.scalars(select(Membership.id)).one()
        jid = s.scalars(select(Job.id).where(Job.account_id == b.account_id)).first()
    a = seller.web
    for url in (f"/painel/bots/{b.bot_pk}/mensagens", f"/painel/planos?editar={plan}"):
        assert a.get(url).status_code == 404, url
    fields = {"active": "0", "unit": "days", "amount": "5", "telegram_id": "9", "chat_id": str(b.chat_pk)}
    for url in (f"/painel/bots/{b.bot_pk}/estado", f"/painel/bots/{b.bot_pk}/mensagens", f"/painel/grupos/{b.chat_pk}/conferir", f"/painel/planos/{plan}/estado",
                f"/painel/assinantes/{mid}/remover", f"/painel/assinantes/{mid}/bloquear", f"/painel/assinantes/{mid}/prorrogar",
                f"/painel/vendas/{o.id}/estornar", f"/painel/tarefas/{jid}/repetir", "/painel/assinantes"):
        assert a.post(url, data=fields).status_code == 404, url
    assert a.post("/painel/assinantes/importar", data={"chat_id": b.chat_pk}, files={"file": ("a.csv", "1;x;")}).status_code == 404
    # Plano próprio apontando para grupo alheio é recusado; bot alheio não pode ser tomado.
    own = {"bot_id": seller.bot_pk, "name": "x", "unit": "days", "amount": 1, "stars": "5", "chat_ids": b.chat_pk}
    a.post("/painel/planos", data=own)
    a.post("/painel/bots", data={"token": f"222222:{'B' * 35}"})
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(Plan).where(Plan.account_id == seller.account_id)) == 0
        assert s.get(Bot, b.bot_pk).account_id == b.account_id
    for p in PAGES:
        assert "Segredo do B" not in a.get("/painel" + p).text
    assert a.get("/painel/assinantes.csv").text.count("\n") == 1
    assert member(5).status == "active"


def test_paginas_exigem_login_e_origem(seller):
    for p in [f"/painel{x}" for x in PAGES] + ["/admin", "/painel/assinantes.csv"]:
        assert browser().get(p).headers["location"] == "/entrar"
    r = seller.web.post("/painel/bots", data={"token": "x"}, headers={"Origin": "https://malicioso.com"})
    assert r.status_code == 403
    assert seller.web.post("/sair", headers={"Origin": "http://testserver", "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_segredos_criptografados_e_fora_das_telas(seller, tg, pp):
    seller.connect_pix()
    token = f"111111:{'A' * 35}"
    with new_session() as s:
        bot, gw = s.get(Bot, seller.bot_pk), s.scalars(select(Gateway)).one()
        assert token not in bot.token_enc and decrypt(bot.token_enc) == token and "token-pp" not in gw.token_enc
        user = s.scalars(select(User)).one()
        assert user.password_hash.startswith("$argon2id$")
    for p in PAGES:
        html = seller.web.get("/painel" + p).text
        assert token not in html and "token-pp" not in html


def test_2fa_e_superadmin(seller, tg):
    make_superadmin("a@teste.com")
    assert seller.web.get("/admin").headers["location"].startswith("/painel/configuracoes")
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", seller.web.get("/painel/configuracoes").text).group(1)
    totp = pyotp.TOTP(secret)
    code = totp.now()
    seller.post("/painel/configuracoes/2fa", enable="1", password=PASSWORD, code=code)
    assert seller.web.get("/admin").status_code == 200

    other = browser()
    assert other.post("/entrar", data={"email": "a@teste.com", "password": PASSWORD}).headers["location"] == "/2fa"
    assert other.get("/painel").headers["location"] == "/2fa"
    other.post("/2fa", data={"code": code})  # código já usado
    assert other.get("/painel").headers["location"] == "/2fa"
    other.post("/2fa", data={"code": totp.at(time.time() + 30)})
    assert other.get("/painel").status_code == 200

    seller.post("/admin/contas", name="Cliente", email="c@teste.com", password="provisoria-123")
    with new_session() as s:
        cid = s.scalars(select(User.account_id).where(User.email == "c@teste.com")).one()
    c = browser()
    assert c.post("/entrar", data={"email": "c@teste.com", "password": "provisoria-123"}).headers["location"] == "/painel"
    assert c.get("/admin").status_code == 404
    seller.post(f"/admin/contas/{cid}", status="suspended", fee_fixed="0,50", fee_percent="1,5", max_bots=2, max_chats=9)
    assert c.get("/painel").status_code == 403
    with new_session() as s:
        a = s.get(Account, cid)
        assert (a.fee_fixed_cents, a.fee_percent_bp, a.max_bots) == (50, 150, 2)


def test_login_bloqueia_forca_bruta(seller):
    web = browser()
    for _ in range(9):
        web.post("/entrar", data={"email": "a@teste.com", "password": "errada"})
    assert web.post("/entrar", data={"email": "a@teste.com", "password": PASSWORD}).headers["location"] == "/entrar"


def test_conta_suspensa_nao_vende(seller, tg, pp):
    seller.connect_pix()
    pid = seller.plan()
    with new_session() as s:
        s.get(Account, seller.account_id).status = "suspended"
        s.commit()
        slug = s.get(Plan, pid).slug
    assert "não está disponível" in browser().get(f"/c/{slug}").text
    seller.tap(5, f"buy:{pid}")
    assert not tg.of("sendInvoice")


def test_limites_do_plano(seller, tg):
    seller.post("/painel/bots", token=f"333333:{'C' * 35}")
    for i in range(5):
        seller.add_chat(-500 - i)
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(Bot)) == 1
        assert s.scalar(select(func.count()).select_from(Chat)) == 3


def test_gestao_manual_de_assinantes(seller, tg):
    seller.post("/painel/assinantes", telegram_id="5050", chat_id=seller.chat_pk, unit="days", amount=5)
    m = member(5050)
    seller.post(f"/painel/assinantes/{m.id}/prorrogar", unit="months", amount=1)
    assert member(5050).expires_at > m.expires_at
    seller.post(f"/painel/assinantes/{m.id}/bloquear")
    drain()
    assert member(5050).status == "removed" and tg.of("banChatMember") and not tg.of("unbanChatMember")
    seller.tap(5050, f"buy:{seller.plan()}")
    assert not tg.of("sendInvoice")


def test_importar_e_exportar(seller, tg):
    rows = "telegram_id;nome;vencimento\n61;=HYPERLINK(1);31/12/2099\n62;Bia;\n63;Velho;01/01/2020\nabc;x;\n"
    r = seller.web.post("/painel/assinantes/importar", data={"chat_id": seller.chat_pk}, files={"file": ("a.csv", rows)})
    assert r.status_code == 303
    with new_session() as s:
        assert sorted(s.scalars(select(Customer.telegram_user_id))) == [61, 62]
    assert member(62).expires_at is None
    drain()
    assert not tg.of("banChatMember")
    out = seller.web.get("/painel/assinantes.csv").text
    assert "'=HYPERLINK" in out and "vitalicio" in out


def test_mensagens_personalizadas_sao_seguras(seller, tg):
    seller.post(f"/painel/bots/{seller.bot_pk}/mensagens", welcome="Oi **{nome}** <script>", days="5, 2")
    seller.plan()
    seller.update(message={"chat": {"id": 5, "type": "private"}, "from": {"id": 5, "first_name": "<b>Zé"}, "text": "/start"})
    assert tg.texts()[-1] == "Oi <b>&lt;b&gt;Zé</b> &lt;script&gt;"
    with new_session() as s:
        assert s.get(Bot, seller.bot_pk).reminder_days == [5, 2]


def test_token_recusado(tg):
    web = browser()
    web.post("/criar-conta", data={"name": "N", "email": "n@teste.com", "password": PASSWORD, "terms": "1"})
    tg.errors["getMe"] = (401, "Unauthorized", {})
    web.post("/painel/bots", data={"token": f"444444:{'D' * 35}"})
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(Bot)) == 0


def test_pedidos_nao_somem_entre_moedas(seller, tg, pp):
    seller.buy_stars(5, seller.plan())
    with new_session() as s:
        assert s.scalars(select(Order.currency)).one() == "XTR"
    html = seller.web.get("/painel/financeiro").text
    assert "⭐ 250" in html and "R$ 2,50" not in html


def test_formatos():
    assert [parse_cents(v) for v in ("19,99", "1.234,5", "20", "R$ 0,50", "-1", "abc", "1,999")] == [1999, 123450, 2000, 50, None, None, None]
    assert money(123456) == "R$ 1.234,56" and money(-5) == "-R$ 0,05"
    assert to_html("**{nome}**", nome="**x**") == "<b>**x**</b>"


def test_saude(tg):
    assert browser().get("/saude").status_code == 503
    drain()
    assert browser().get("/saude").json() == {"banco": "ok", "worker": "ok"}


def test_site_anuncia_a_mesma_taxa_aplicada_no_cadastro(monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "signup_fee_fixed_cents", 65)
    monkeypatch.setattr(get_settings(), "signup_fee_percent_bp", 150)
    with browser() as c:
        html = c.get("/").text
        assert "R$ 0,65 + 1,5% por venda no Pix" in html and 'data-fixed="65" data-bp="150"' in html
        assert " style=" not in html and "<script>" not in html  # a política de segurança bloquearia
        for f in ("site.css", "site.js", "fonts/figtree.woff2"):
            assert c.get(f"/static/{f}").status_code == 200
        c.post("/criar-conta", data={"name": "Nova", "email": "nova@x.com", "password": PASSWORD, "terms": "1"})
    with new_session() as db:
        conta = db.scalar(select(Account).where(Account.name == "Nova"))
        assert (conta.fee_fixed_cents, conta.fee_percent_bp) == (65, 150)
