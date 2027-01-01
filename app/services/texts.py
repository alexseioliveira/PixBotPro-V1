"""Mensagens do bot: textos padrão, variáveis e formatação segura."""
import html
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.models import Bot

# chave: (rótulo no painel, texto padrão)
DEFAULTS: dict[str, tuple[str, str]] = {
    "welcome": ("Boas-vindas", "Olá, {nome}! 👋\n\nEscolha um plano para ter acesso:"),
    "no_plans": ("Sem planos no bot", "No momento não há planos disponíveis por aqui."),
    "approved": ("Pagamento aprovado", "✅ **Pagamento confirmado!**\nPlano: {plano}"),
    "access": ("Acesso liberado", "🔓 Seu acesso está liberado até: **{vencimento}**\n\nO convite é pessoal: só a sua conta do Telegram será aprovada."),
    "reminder": ("Lembrete de renovação", "⏰ {nome}, seu acesso a **{grupo}** vence em {vencimento}.\n\nRenove agora: o novo período é somado ao que ainda resta."),
    "recovery": ("Compra não concluída", "👋 {nome}, você começou a compra de **{plano}** e não terminou.\n\nSe ainda quiser, é só tocar abaixo."),
    "expired": ("Assinatura vencida", "Seu acesso a **{grupo}** venceu. Quando quiser voltar, é só escolher um plano."),
    "support": ("Suporte", "Precisa de ajuda? Responda por aqui descrevendo o problema ou fale com o administrador."),
    "terms": ("Termos de compra", "O acesso é pessoal, válido pelo período do plano escolhido e pode ser cancelado em caso de compartilhamento. Problemas com pagamento: /paysupport"),
}
VARIABLES = ("nome", "plano", "grupo", "vencimento")
UNITS = {
    "minutes": ("minuto", "minutos"), "hours": ("hora", "horas"), "days": ("dia", "dias"),
    "weeks": ("semana", "semanas"), "months": ("mês", "meses"), "years": ("ano", "anos"),
    "lifetime": ("Vitalício", "Vitalício"),
}


def raw(bot: Bot, key: str) -> str:
    return (bot.texts or {}).get(key) or DEFAULTS[key][1]


def to_html(text: str, **values: str) -> str:
    """Escapa tudo e só então aplica **negrito** e __itálico__: o texto do cliente nunca gera HTML inválido."""
    out = html.escape(text, quote=False)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"__(.+?)__", r"<i>\1</i>", out)
    for name in VARIABLES:
        out = out.replace("{" + name + "}", html.escape(str(values.get(name, "")), quote=False))
    return out


def render(bot: Bot, key: str, **values: str) -> str:
    return to_html(raw(bot, key), **values)


def local(dt: datetime) -> datetime:
    return dt.astimezone(ZoneInfo(get_settings().timezone))


def when(dt: datetime | None) -> str:
    return "acesso vitalício" if dt is None else local(dt).strftime("%d/%m/%Y às %H:%M")


def duration(unit: str, amount: int) -> str:
    if unit == "lifetime":
        return "Vitalício"
    return f"{amount} {UNITS[unit][0 if amount == 1 else 1]}"


def money(value: int | None, currency: str = "BRL") -> str:
    if value is None:
        return "—"
    if currency == "XTR":
        return f"⭐ {value:,}".replace(",", ".")
    sign, value = ("-" if value < 0 else ""), abs(value)
    whole = f"{value // 100:,}".replace(",", ".")
    return f"{sign}R$ {whole},{value % 100:02d}"
