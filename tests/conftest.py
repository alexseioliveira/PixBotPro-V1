"""Os testes usam um PostgreSQL real. Telegram e PushinPay são substituídos na camada HTTP."""
import itertools
import json
import os
import re

import httpx
import pytest
from cryptography.fernet import Fernet

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://pixbot:pixbot@localhost/pixbot_test")
os.environ["PUBLIC_URL"] = "http://testserver"
os.environ["ENCRYPTION_KEYS"] = Fernet.generate_key().decode()
os.environ["SIGNUP_ENABLED"] = "true"
os.environ["SIGNUP_FEE_FIXED_CENTS"] = "0"  # as vendas são testadas sem taxa, salvo onde o teste define uma

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select, text, update  # noqa: E402

from app import worker  # noqa: E402
from app.db import Base, engine, new_session  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Account, Bot, Chat, Customer, Job, Membership, Order, Plan, User, utcnow  # noqa: E402
from app.services import telegram  # noqa: E402
from app.services.gateways import pushinpay  # noqa: E402

assert "test" in os.environ["DATABASE_URL"], "Os testes apagam o banco: use um banco com 'test' no nome."
PASSWORD = "uma-senha-bem-longa"
_ids = itertools.count(1000)


@pytest.fixture(scope="session", autouse=True)
def schema():
    Base.metadata.drop_all(engine())
    Base.metadata.create_all(engine())


@pytest.fixture(autouse=True)
def clean(schema):
    yield
    with engine().begin() as c:
        c.execute(text("TRUNCATE " + ",".join(t.name for t in Base.metadata.sorted_tables) + " RESTART IDENTITY CASCADE"))


class FakeTelegram:
    def __init__(self):
        self.calls, self.inside, self.errors = [], set(), {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        token, method = re.match(r"/bot([^/]+)/(\w+)", request.url.path).groups()
        p = json.loads(request.content or b"{}")
        self.calls.append((method, p))
        if method in self.errors:
            code, desc, extra = self.errors[method]
            return httpx.Response(code, json={"ok": False, "error_code": code, "description": desc, "parameters": extra})
        bot_id = int(token.split(":")[0])
        result = True
        if method == "getMe":
            result = {"id": bot_id, "username": f"bot{bot_id}", "first_name": "Bot VIP"}
        elif method == "createChatInviteLink":
            result = {"invite_link": "https://t.me/+convite"}
        elif method == "getChatMember":
            result = {"status": "member" if (p["chat_id"], p["user_id"]) in self.inside else "left"}
        elif method == "banChatMember":
            self.inside.discard((p["chat_id"], p["user_id"]))
        return httpx.Response(200, json={"ok": True, "result": result})

    def of(self, method):
        return [p for m, p in self.calls if m == method]

    def texts(self):
        return [p.get("text") or p.get("caption") for m, p in self.calls if m in ("sendMessage", "sendPhoto")]


class FakePushinPay:
    def __init__(self):
        self.charges, self.queries, self.refunds, self.fail = {}, 0, [], False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer token-pp"
        path = request.url.path
        if self.fail:
            return httpx.Response(500, json={"message": "erro"})
        if path == "/api/balance":
            return httpx.Response(200, json={"amount": 1})
        if path == "/api/pix/cashIn":
            body = json.loads(request.content)
            ref = f"9c29870c-0000-4bb6-90d3-{len(self.charges):012d}"
            self.charges[ref] = {"id": ref, "status": "created", "value": body["value"], "fee": None, "body": body}
            return httpx.Response(200, json={**self.charges[ref], "qr_code": "000201PIX", "qr_code_base64": "x"})
        ref = path.split("/")[3]
        if path.endswith("/refund"):
            self.refunds.append(ref)
            return httpx.Response(200, json={})
        self.queries += 1
        c = self.charges[ref]
        return httpx.Response(200, json={**c, "id": ref.upper(), "value": str(c["value"])})


@pytest.fixture
def tg(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setattr(telegram, "_client", httpx.Client(transport=httpx.MockTransport(fake)))
    return fake


@pytest.fixture
def pp(monkeypatch):
    fake = FakePushinPay()
    monkeypatch.setattr(pushinpay, "_client", httpx.Client(transport=httpx.MockTransport(fake)))
    return fake


@pytest.fixture
def db():
    with new_session() as s:
        yield s


def browser() -> TestClient:
    return TestClient(app, headers={"Origin": "http://testserver"}, follow_redirects=False)


class Seller:
    """Um cliente do SaaS configurado de ponta a ponta pelas telas e webhooks reais."""

    def __init__(self, tg, bot_id: int, email: str):
        self.tg, self.bot_id, self.web = tg, bot_id, browser()
        self.updates = itertools.count(1)
        r = self.web.post("/criar-conta", data={"name": "Loja", "email": email, "password": PASSWORD, "terms": "1"})
        assert r.headers["location"] == "/painel"
        self.post("/painel/bots", token=f"{bot_id}:{'A' * 35}")
        with new_session() as s:
            bot = s.scalars(select(Bot).where(Bot.telegram_id == bot_id)).one()
            self.bot_pk, self.account_id, self.key, self.owner_code = bot.id, bot.account_id, bot.webhook_key, bot.owner_link_code
        self.post(f"/painel/bots/{self.bot_pk}/estado", active="1")
        self.secret = tg.of("setWebhook")[-1]["secret_token"]
        self.chat_tid = -100000 - bot_id
        self.add_chat(self.chat_tid)

    def post(self, url, **data):
        r = self.web.post(url, data=data)
        assert r.status_code == 303, (url, r.status_code, r.text[:300])
        return r

    def update(self, secret=None, update_id=None, **body):
        return self.web.post(f"/webhooks/telegram/{self.key}", json={"update_id": update_id or next(self.updates), **body},
                             headers={"X-Telegram-Bot-Api-Secret-Token": self.secret if secret is None else secret})

    def add_chat(self, tid, **rights):
        member = {"status": "administrator", "can_invite_users": True, "can_restrict_members": True, **rights}
        self.update(my_chat_member={"chat": {"id": tid, "type": "supergroup", "title": f"Grupo {tid}"}, "new_chat_member": member})
        with new_session() as s:
            chat = s.scalars(select(Chat).where(Chat.telegram_chat_id == tid)).first()
            self.chat_pk = chat.id if chat else None

    def plan(self, **over) -> int:
        self.post("/painel/planos", **{"bot_id": self.bot_pk, "name": "VIP 30", "unit": "days", "amount": 30, "price": "19,99", "stars": "250",
                                      "chat_ids": self.chat_pk, **over})
        with new_session() as s:
            return s.scalars(select(Plan.id).where(Plan.account_id == self.account_id).order_by(Plan.id.desc())).first()

    def say(self, user, text):
        return self.update(message={"chat": {"id": user, "type": "private"}, "from": {"id": user, "first_name": f"U{user}"}, "text": text})

    def tap(self, user, data):
        return self.update(callback_query={"id": "1", "from": {"id": user, "first_name": f"U{user}"}, "data": data})

    def connect_pix(self, **over):
        return self.post("/painel/integracoes/pushinpay", **{"token": "token-pp", "fee": "0,35", "active": "1", **over})

    def checkout(self, plan_id) -> Order:
        with new_session() as s:
            slug = s.get(Plan, plan_id).slug
        buyer = browser()
        nonce = re.search(r'name="nonce" value="([^"]+)"', buyer.get(f"/c/{slug}").text).group(1)
        r = buyer.post(f"/c/{slug}", data={"nonce": nonce, "terms": "1"})
        assert r.headers["location"].startswith("/p/"), r.headers
        with new_session() as s:
            return s.scalars(select(Order).where(Order.public_token == r.headers["location"][3:])).one()

    def pix_webhook(self, order, status="paid"):
        from app.models import Gateway
        with new_session() as s:
            key = s.scalars(select(Gateway.webhook_key).where(Gateway.account_id == self.account_id)).one()
        return self.web.post(f"/webhooks/pushinpay/{key}", data={"id": order.provider_ref.upper(), "status": status, "value": order.amount})

    def buy_stars(self, user, plan_id):
        self.tap(user, f"buy:{plan_id}")
        inv = self.tg.of("sendInvoice")[-1]
        pay = {"currency": "XTR", "total_amount": inv["prices"][0]["amount"], "invoice_payload": inv["payload"]}
        self.update(pre_checkout_query={"id": "q", "from": {"id": user}, **pay})
        pay["telegram_payment_charge_id"] = f"charge-{next(_ids)}"
        return self.update(message={"chat": {"id": user, "type": "private"}, "from": {"id": user, "first_name": f"U{user}"}, "successful_payment": pay}), pay


@pytest.fixture
def seller(tg):
    return Seller(tg, 111111, "a@teste.com")


def drain():
    """Roda o worker até esvaziar as tarefas vencidas."""
    with new_session() as s:
        worker.schedule(s)
        for _ in range(200):
            if not worker.run_one(s):
                return
    raise AssertionError("fila não esvaziou")


def member(user: int) -> Membership | None:
    with new_session() as s:
        m = s.scalars(select(Membership).join(Customer).where(Customer.telegram_user_id == user)).first()
        return m


def set_expiry(user: int, when) -> None:
    with new_session() as s:
        m = s.scalars(select(Membership).join(Customer).where(Customer.telegram_user_id == user)).one()
        m.expires_at = when
        s.commit()


def allow_recheck() -> None:
    """Finge que passou o intervalo mínimo entre consultas."""
    with new_session() as s:
        s.execute(update(Order).values(last_checked_at=None))
        s.execute(update(Job).where(Job.status == "queued", Job.kind == "check_pix", Job.payload["expect"].as_string().is_not(None)).values(run_at=utcnow()))
        s.commit()


def make_superadmin(email: str) -> None:
    with new_session() as s:
        s.execute(update(User).where(User.email == email).values(is_superadmin=True))
        s.commit()


__all__ = ["Account"]
