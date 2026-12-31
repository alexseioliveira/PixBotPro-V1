"""Cliente mínimo da Bot API oficial do Telegram."""
import httpx

API = "https://api.telegram.org"
ALLOWED_UPDATES = ["message", "callback_query", "pre_checkout_query", "my_chat_member", "chat_member", "chat_join_request"]
_client = httpx.Client(timeout=8)


class TelegramError(Exception):
    def __init__(self, description: str, code: int = 0, retry_after: int | None = None):
        super().__init__(description)
        self.code = code
        self.retry_after = retry_after

    @property
    def permanent(self) -> bool:
        """Repetir não resolve: usuário bloqueou o bot, falta de permissão, token revogado."""
        return self.code in (400, 401, 403, 404)


class Telegram:
    def __init__(self, token: str):
        self._token = token

    def call(self, method: str, **params):
        params = {k: v for k, v in params.items() if v is not None}
        try:
            r = _client.post(f"{API}/bot{self._token}/{method}", json=params)
            data = r.json()
        except (httpx.HTTPError, ValueError):
            # A mensagem original pode conter a URL com o token: não a repasse.
            raise TelegramError("Falha de comunicação com o Telegram") from None
        if not data.get("ok"):
            raise TelegramError(
                data.get("description", "Erro do Telegram"),
                data.get("error_code", 0),
                (data.get("parameters") or {}).get("retry_after"),
            )
        return data["result"]

    def send(self, chat_id: int, text: str, buttons: list[list[dict]] | None = None, photo: str | None = None):
        markup = {"inline_keyboard": buttons} if buttons else None
        if photo and len(text) <= 1024:
            try:
                return self.call("sendPhoto", chat_id=chat_id, photo=photo, caption=text, parse_mode="HTML", reply_markup=markup)
            except TelegramError as e:
                if e.code != 400:
                    raise
                # Imagem inválida não pode impedir a venda: segue só com o texto.
        return self.call(
            "sendMessage", chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=markup,
            link_preview_options={"is_disabled": True},
        )
