from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from sqlalchemy import func, select

from app.db import new_session
from app.models import AccessEvent, Account, Job, Membership, Order, WebhookEvent, utcnow
from app.services import payments
from tests.conftest import allow_recheck, browser, drain, member, set_expiry

DAY = timedelta(days=1)


def days_left(user):
    return (member(user).expires_at - utcnow()) / DAY


def order(oid) -> Order:
    with new_session() as s:
        return s.get(Order, oid)


# ---------- Pix pelo site ----------
def test_pix_completo_do_checkout_ao_grupo(seller, tg, pp):
    seller.connect_pix()
    seller.say(777, f"/start dono_{seller.owner_code}")
    o = seller.checkout(seller.plan())
    assert (o.amount, o.status) == (1999, "pending")
    assert browser().get(f"/p/{o.public_token}/qr.svg").status_code == 200

    # Abrir o bot antes de pagar não libera nada.
    seller.say(5, f"/start c_{o.public_token}")
    assert member(5) is None

    pp.charges[o.provider_ref]["status"] = "paid"
    assert seller.pix_webhook(o).status_code == 200
    drain()
    o = order(o.id)
    assert (o.status, o.gateway_fee, o.gateway_fee_estimated, o.net) == ("paid", 35, True, 1964)
    assert any("NOVA VENDA APROVADA" in t and "R$ 19,64" in t for t in tg.texts())
    assert "Abrir o Telegram" in browser().get(f"/p/{o.public_token}").text

    seller.say(5, f"/start c_{o.public_token}")
    drain()
    assert 29.9 < days_left(5) <= 30
    link = tg.of("createChatInviteLink")[-1]
    assert link["creates_join_request"] is True and "member_limit" not in link

    # Outra pessoa com o mesmo link de compra não ganha acesso; repetir não soma prazo.
    seller.say(6, f"/start c_{o.public_token}")
    seller.say(5, f"/start c_{o.public_token}")
    drain()
    assert member(6) is None and days_left(5) <= 30


def test_webhook_falso_nao_libera(seller, tg, pp):
    seller.connect_pix()
    o = seller.checkout(seller.plan())
    seller.pix_webhook(o)  # diz "paid", mas o provedor responde "created"
    drain()
    assert order(o.id).status == "pending"
    assert browser().post("/webhooks/pushinpay/chave-errada", json={"id": o.provider_ref, "status": "paid"}).status_code == 404


def test_valor_divergente_nao_libera(seller, tg, pp):
    seller.connect_pix()
    o = seller.checkout(seller.plan())
    pp.charges[o.provider_ref].update(status="paid", value=50)
    seller.pix_webhook(o)
    drain()
    assert order(o.id).status == "pending"
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(Job).where(Job.status == "failed")) == 1


def test_webhook_repetido_e_limite_de_consulta(seller, tg, pp):
    seller.connect_pix()
    o = seller.checkout(seller.plan())
    for _ in range(3):
        seller.pix_webhook(o)
    drain()
    seller.pix_webhook(o)
    drain()
    assert pp.queries == 1  # nunca mais de uma consulta por minuto da mesma cobrança
    pp.charges[o.provider_ref].update(status="paid", fee=35)
    allow_recheck()
    drain()
    o = order(o.id)
    assert o.status == "paid" and o.gateway_fee_estimated is False and pp.queries == 2
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(WebhookEvent)) == 4


def test_pix_pago_depois_de_expirar_e_honrado(seller, tg, pp):
    seller.connect_pix()
    o = seller.checkout(seller.plan())
    with new_session() as s:
        s.get(Order, o.id).status = "expired"
        s.commit()
    pp.charges[o.provider_ref]["status"] = "paid"
    seller.pix_webhook(o)
    drain()
    assert order(o.id).status == "paid"


def test_envio_duplo_do_checkout_gera_uma_cobranca(seller, tg, pp):
    seller.connect_pix()
    pid = seller.plan()
    o = seller.checkout(pid)
    with new_session() as s:
        from app.models import Plan
        slug = s.get(Plan, pid).slug
    r = browser().post(f"/c/{slug}", data={"nonce": o.idempotency_key, "terms": "1"})
    assert r.headers["location"] == f"/p/{o.public_token}" and len(pp.charges) == 1


def test_falha_do_gateway_nao_deixa_pedido_pendente(seller, tg, pp):
    seller.connect_pix()
    pid = seller.plan()
    pp.fail = True
    with new_session() as s:
        from app.models import Plan
        slug = s.get(Plan, pid).slug
    r = browser().post(f"/c/{slug}", data={"nonce": "n" * 32, "terms": "1"})
    assert r.headers["location"] == f"/c/{slug}"
    with new_session() as s:
        assert s.scalars(select(Order.status)).all() == ["failed"]


def test_estorno_pix_retira_so_o_prazo_da_compra(seller, tg, pp):
    seller.connect_pix()
    pid = seller.plan()
    orders = []
    for _ in range(2):
        o = seller.checkout(pid)
        pp.charges[o.provider_ref]["status"] = "paid"
        seller.pix_webhook(o)
        drain()
        seller.say(5, f"/start c_{o.public_token}")
        orders.append(o)
    drain()
    assert 59.9 < days_left(5) <= 60
    assert order(orders[1].id).is_renewal and not order(orders[0].id).is_renewal
    seller.post(f"/painel/vendas/{orders[1].id}/estornar")
    seller.post(f"/painel/vendas/{orders[1].id}/estornar")
    assert pp.refunds == [orders[1].provider_ref] and 29.9 < days_left(5) <= 30
    # Estorno feito fora do painel (MED ou painel da PushinPay) chega pelo webhook.
    pp.charges[orders[0].provider_ref]["status"] = "canceled"
    allow_recheck()
    seller.pix_webhook(orders[0], "canceled")
    drain()
    assert order(orders[0].id).status == "refunded" and member(5).status == "expired"
    assert tg.of("banChatMember")


def test_taxa_da_plataforma_e_split(seller, tg, pp, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "platform_pushinpay_account_id", "CONTA-PLATAFORMA")
    with new_session() as s:
        a = s.get(Account, seller.account_id)
        a.fee_fixed_cents, a.fee_percent_bp = 50, 200
        s.commit()
    seller.connect_pix()
    o = seller.checkout(seller.plan())
    assert o.platform_fee == 90 and o.platform_fee_split  # 0,50 + 2% de 19,99
    assert pp.charges[o.provider_ref]["body"]["split_rules"] == [{"account_id": "CONTA-PLATAFORMA", "value": 90}]
    cheap = seller.checkout(seller.plan(price="0,90"))
    assert not cheap.platform_fee_split and pp.charges[cheap.provider_ref]["body"]["split_rules"] == []


# ---------- Telegram Stars ----------
def test_stars_completo(seller, tg):
    pid = seller.plan()
    seller.say(5, "/start")
    assert "⭐ 250" in str(tg.of("sendMessage")[-1]["reply_markup"])
    seller.tap(5, f"plan:{pid}")
    assert "aceito os termos" in str(tg.of("sendMessage")[-1]["reply_markup"])
    _, pay = seller.buy_stars(5, pid)
    inv = tg.of("sendInvoice")[-1]
    assert (inv["currency"], inv["provider_token"], inv["prices"][0]["amount"]) == ("XTR", "", 250)
    assert tg.of("answerPreCheckoutQuery")[-1]["ok"] is True
    # O Telegram pode reenviar a mesma confirmação.
    seller.update(message={"chat": {"id": 5, "type": "private"}, "from": {"id": 5, "first_name": "U"}, "successful_payment": pay})
    drain()
    assert 29.9 < days_left(5) <= 30 and len(tg.of("createChatInviteLink")) == 1
    with new_session() as s:
        oid = s.scalars(select(Order.id)).one()
    seller.post(f"/painel/vendas/{oid}/estornar")
    assert tg.of("refundStarPayment")[-1]["telegram_payment_charge_id"] == pay["telegram_payment_charge_id"]
    assert member(5).status == "expired"


def test_bot_nunca_oferece_pix(seller, tg, pp):
    seller.connect_pix()
    seller.plan(stars="")
    seller.say(5, "/start")
    sent = str(tg.of("sendMessage"))
    assert "/c/" not in sent and "Pix" not in sent and "reply_markup" not in tg.of("sendMessage")[-1]


def test_pre_checkout_recusa_valor_ou_pessoa_errada(seller, tg):
    pid = seller.plan()
    seller.tap(5, f"buy:{pid}")
    payload = tg.of("sendInvoice")[-1]["payload"]
    for user, amount in ((5, 1), (6, 250)):
        seller.update(pre_checkout_query={"id": "q", "from": {"id": user}, "currency": "XTR", "total_amount": amount, "invoice_payload": payload})
        assert tg.of("answerPreCheckoutQuery")[-1]["ok"] is False


def test_teste_gratis_uma_vez(seller, tg):
    pid = seller.plan(trial="1", amount=1)
    seller.tap(5, f"buy:{pid}")
    seller.tap(5, f"buy:{pid}")
    assert days_left(5) <= 1
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(Order)) == 1


# ---------- acesso ----------
def test_convite_vazado_e_recusado(seller, tg):
    seller.buy_stars(5, seller.plan())
    drain()
    def ask(user, creator=seller.bot_id):
        seller.update(chat_join_request={"chat": {"id": seller.chat_tid}, "from": {"id": user}, "invite_link": {"creator": {"id": creator}}})
    ask(5)
    assert tg.of("approveChatJoinRequest")[-1]["user_id"] == 5
    ask(6)
    assert tg.of("declineChatJoinRequest")[-1]["user_id"] == 6
    ask(7, creator=999)  # convite criado por outro administrador: o bot não interfere
    assert len(tg.of("declineChatJoinRequest")) == 1


def test_vencimento_remove_e_avisa(seller, tg):
    seller.buy_stars(5, seller.plan())
    drain()
    set_expiry(5, utcnow() - timedelta(seconds=1))
    drain()
    assert member(5).status == "expired"
    assert len(tg.of("banChatMember")) == 1 and tg.of("unbanChatMember")
    assert any("venceu" in t for t in tg.texts())
    drain()
    assert len(tg.of("banChatMember")) == 1


def test_renovar_antes_da_remocao_mantem_no_grupo(seller, tg):
    pid = seller.plan()
    seller.buy_stars(5, pid)
    drain()
    set_expiry(5, utcnow() - timedelta(seconds=1))
    from app import worker
    with new_session() as s:
        worker.schedule(s)  # venceu e a remoção está na fila...
    seller.buy_stars(5, pid)  # ...mas renovou antes de ela rodar
    drain()
    assert member(5).status == "active" and not tg.of("banChatMember")


def test_lembretes_uma_vez_e_nao_logo_apos_compra_curta(seller, tg):
    seller.buy_stars(5, seller.plan())
    seller.buy_stars(6, seller.plan(amount=2))
    drain()
    assert not any("vence em" in t for t in tg.texts())
    with new_session() as s:
        for m in s.scalars(select(Membership)):
            m.renewed_at -= timedelta(days=60)
        s.commit()
    set_expiry(5, utcnow() + 2 * DAY)
    set_expiry(6, utcnow() + 9 * DAY)
    drain()
    drain()
    assert sum("vence em" in t for t in tg.texts()) == 1


def test_vitalicio(seller, tg):
    pid, life = seller.plan(), seller.plan(unit="lifetime", stars="900")
    seller.buy_stars(5, pid)
    _, pay = seller.buy_stars(5, life)
    assert member(5).expires_at is None
    seller.buy_stars(5, pid)
    assert member(5).expires_at is None
    with new_session() as s:
        oid = s.scalars(select(Order.id).where(Order.provider_ref == pay["telegram_payment_charge_id"])).one()
    seller.post(f"/painel/vendas/{oid}/estornar")
    assert 29 < days_left(5) <= 30  # volta ao prazo que já tinha


def test_falha_ao_remover_aparece_no_painel(seller, tg):
    seller.buy_stars(5, seller.plan())
    drain()
    set_expiry(5, utcnow())
    tg.errors["banChatMember"] = (400, "Bad Request: not enough rights", {})
    drain()
    html = seller.web.get("/painel").text
    assert "Remover assinante vencido" in html and "not enough rights" in html
    tg.errors.clear()
    with new_session() as s:
        jid = s.scalars(select(Job.id).where(Job.status == "failed")).one()
    seller.post(f"/painel/tarefas/{jid}/repetir")
    drain()
    assert len(tg.of("banChatMember")) == 2


def test_limite_do_telegram_reagenda_sem_perder(seller, tg):
    seller.buy_stars(5, seller.plan())
    tg.errors["sendMessage"] = (429, "Too Many Requests", {"retry_after": 30})
    drain()
    with new_session() as s:
        j = s.scalars(select(Job).where(Job.kind == "deliver_access")).one()
        assert j.status == "queued" and j.attempts == 0 and j.run_at > utcnow() + timedelta(seconds=25)


def test_update_repetido_e_segredo_errado(seller, tg):
    msg = {"message": {"chat": {"id": 5, "type": "private"}, "from": {"id": 5, "first_name": "U"}, "text": "/start"}}
    before = len(tg.of("sendMessage"))
    seller.update(update_id=900, **msg)
    seller.update(update_id=900, **msg)
    assert len(tg.of("sendMessage")) == before + 1
    assert seller.update(secret="errado", **msg).status_code == 404


def test_confirmacoes_simultaneas_somam_um_prazo(seller, tg):
    seller.tap(5, f"buy:{seller.plan()}")
    with new_session() as s:
        oid = s.scalars(select(Order.id)).one()

    def pay(_):
        with new_session() as s:
            done = payments.mark_paid(s, payments.lock_order(s, oid), fee=0)
            s.commit()
            return done

    with ThreadPoolExecutor(8) as ex:
        assert sum(ex.map(pay, range(8))) == 1
    assert days_left(5) <= 30
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(AccessEvent).where(AccessEvent.kind == "granted")) == 1
