"""Recuperação de compras não concluídas."""
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select, update

from app import worker
from app.db import new_session
from app.models import Account, Customer, Job, Order, Plan, utcnow
from app.services import recovery
from tests.conftest import Seller, browser, drain


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    monkeypatch.setattr(recovery, "quiet_until", lambda now: None)


def later(**delta):
    """Passa o tempo: envelhece pedidos e libera tarefas agendadas."""
    with new_session() as s:
        s.execute(update(Order).values(created_at=Order.created_at - timedelta(**delta)))
        s.execute(update(Job).where(Job.status == "queued", Job.kind == "recover_stars").values(run_at=utcnow()))
        s.commit()


def reminders(tg):
    return [p for p in tg.of("sendMessage") if "não terminou" in p["text"]]


def pix(plan_id, phone="", r=""):
    with new_session() as s:
        slug = s.get(Plan, plan_id).slug
    b = browser()
    html = b.get(f"/c/{slug}", params={"r": r}).text
    nonce = html.split('name="nonce" value="')[1].split('"')[0]
    return b.post(f"/c/{slug}", data={"nonce": nonce, "terms": "1", "whatsapp": phone, "r": r}).headers["location"]


def get(where):
    with new_session() as s:
        return s.scalars(select(Order).where(where)).one()


def test_lembrete_stars_uma_vez_e_conta_como_recuperada(seller, tg):
    plan = seller.plan()
    seller.tap(5, f"buy:{plan}")
    seller.tap(5, f"buy:{plan}")  # abriu a cobrança duas vezes: recebe um lembrete só
    drain()
    assert not reminders(tg)
    later(minutes=40)
    drain()
    drain()
    [msg] = reminders(tg)
    assert "VIP 30" in msg["text"] and "pix" not in str(msg).lower() and "/c/" not in str(msg)
    buttons = [b["callback_data"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    assert buttons == [f"plan:{plan}", "nooffers:"]
    seller.buy_stars(5, plan)
    drain()
    assert "1 venda(s)" in seller.web.get("/painel/recuperacao").text
    with new_session() as s:
        assert recovery.results(s, seller.account_id, utcnow() - timedelta(days=1)) == {"XTR": (1, 250)}


@pytest.mark.parametrize("case", ["pagou", "parou", "bloqueou", "desligou", "conta_suspensa"])
def test_lembrete_nao_vai_para_quem_nao_deve(seller, tg, case):
    plan = seller.plan()
    seller.tap(5, f"buy:{plan}")
    if case == "pagou":
        seller.buy_stars(5, plan)
    if case == "parou":
        seller.tap(5, "nooffers:")
    if case == "bloqueou":
        seller.update(my_chat_member={"chat": {"id": 5, "type": "private"}, "new_chat_member": {"status": "kicked"}})
    if case == "desligou":
        seller.post(f"/painel/bots/{seller.bot_pk}/mensagens", recovery_minutes="0")
    if case == "conta_suspensa":
        with new_session() as s:
            s.get(Account, seller.account_id).status = "suspended"
            s.commit()
    later(minutes=40)
    drain()
    assert not reminders(tg)


def test_quem_bloqueou_o_bot_fica_marcado(seller, tg):
    seller.tap(5, f"buy:{seller.plan()}")
    later(minutes=40)
    tg.errors["sendMessage"] = (403, "Forbidden: bot was blocked by the user", {})
    drain()
    with new_session() as s:
        assert s.scalars(select(Customer.reachable)).one() is False


def test_horario_de_silencio(monkeypatch):
    monkeypatch.undo()
    at = lambda h: recovery.quiet_until(datetime(2027, 1, 10, h, 30, tzinfo=UTC))  # noqa: E731
    assert at(15) is None  # 12h30 em São Paulo
    assert at(2) == datetime(2027, 1, 10, 11, tzinfo=UTC)  # 23h30 do dia 9: espera as 8h do dia 10
    assert at(9) == datetime(2027, 1, 10, 11, tzinfo=UTC)  # 6h30


@pytest.mark.parametrize("text,out", [("", ""), ("  ", ""), ("(11) 98765-4321", "5511987654321"), ("+55 11 98765-4321", "5511987654321"),
                                      ("011 3456-7890", "551134567890"), ("55 98765-4321", "5555987654321"), ("98765-4321", None), ("abc", None), ("11 88765-4321", None)])
def test_telefone(text, out):
    assert recovery.normalize_phone(text) == out


def test_pix_abandonado_vira_contato_e_venda_recuperada(seller, tg, pp):
    seller.connect_pix()
    plan = seller.plan()
    first = pix(plan, "(11) 98765-4321")[3:]
    page = seller.web.get("/painel/recuperacao").text
    assert "Nenhum Pix esperando" in page  # ainda no prazo para pagar
    later(minutes=15)
    o = get(Order.public_token == first)
    assert "98765" not in o.contact_enc
    assert "Chamar no WhatsApp" in seller.web.get("/painel/recuperacao").text

    url = urlsplit(seller.web.get(f"/painel/recuperacao/{o.id}/whatsapp").headers["location"])
    assert (url.netloc, url.path) == ("wa.me", "/5511987654321")
    message = parse_qs(url.query)["text"][0]
    assert "R$ 19,99" in message and message.endswith(f"?r={first}")

    second = get(Order.public_token == pix(plan, r=first)[3:])
    assert second.recovered_from_id == o.id
    pp.charges[second.provider_ref]["status"] = "paid"
    seller.pix_webhook(second)
    drain()
    o = get(Order.id == o.id)
    assert o.contact_enc is None and o.contact_key is None  # telefone apagado após o pagamento
    with new_session() as s:
        assert recovery.results(s, seller.account_id, utcnow() - timedelta(days=1)) == {"BRL": (1, 1999)}


def test_mesmo_telefone_nao_aparece_duas_vezes_e_expira(seller, tg, pp):
    seller.connect_pix()
    plan = seller.plan()
    pix(plan, "11987654321")
    pix(plan, "+55 (11) 98765-4321")
    later(minutes=15)
    with new_session() as s:
        assert len(recovery.waiting(s, seller.account_id)) == 1
    later(days=31)
    with new_session() as s:
        worker.cleanup(s)
        assert s.scalars(select(Order).where(Order.contact_enc.is_not(None))).all() == []


def test_pix_sem_telefone_ou_invalido(seller, tg, pp):
    seller.connect_pix()
    plan = seller.plan()
    assert pix(plan, "123").startswith("/c/")
    assert pix(plan, r="link-inventado").startswith("/p/")
    later(minutes=15)
    with new_session() as s:
        assert recovery.waiting(s, seller.account_id) == []


def test_contato_de_outra_conta_e_inacessivel(seller, tg, pp):
    seller.connect_pix()
    o = get(Order.public_token == pix(seller.plan(), "11987654321")[3:])
    later(minutes=15)
    other = Seller(tg, 222222, "b@teste.com")
    assert other.web.get(f"/painel/recuperacao/{o.id}/whatsapp").status_code == 404
    assert other.web.post(f"/painel/recuperacao/{o.id}/dispensar").status_code == 404
    assert "Nenhum Pix esperando" in other.web.get("/painel/recuperacao").text
    seller.post(f"/painel/recuperacao/{o.id}/dispensar")
    assert get(Order.id == o.id).contact_enc is None
