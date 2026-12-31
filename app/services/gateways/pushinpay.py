"""PushinPay. Contrato: https://app.theneo.io/pushinpay/pix e https://pushinpay.com.br/llms.txt"""
import httpx

from app.services.gateways.base import Charge, GatewayError, PaymentInfo

_client = httpx.Client(timeout=15)


class PushinPay:
    label = "PushinPay"
    # Aviso exigido pelo item 4.10 dos Termos de Uso da PushinPay, antes do pagamento.
    disclaimer = (
        "A PUSHIN PAY atua exclusivamente como processadora de pagamentos e não possui qualquer "
        "responsabilidade pela entrega, suporte, conteúdo, qualidade ou cumprimento das obrigações "
        "relacionadas aos produtos ou serviços oferecidos pelo vendedor."
    )
    min_amount = 50
    min_check_interval = 61  # consultar a mesma cobrança em menos de 1 minuto pode bloquear a conta

    def __init__(self, token: str, sandbox: bool):
        self._token = token
        self._base = "https://api-sandbox.pushinpay.com.br" if sandbox else "https://api.pushinpay.com.br"

    def _request(self, method: str, path: str, body: dict | None = None):
        try:
            r = _client.request(
                method, self._base + path, json=body,
                headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json", "Content-Type": "application/json"},
            )
        except httpx.HTTPError as e:
            raise GatewayError(f"PushinPay fora de alcance ({type(e).__name__})") from None
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code >= 400:
            message = data.get("message") if isinstance(data, dict) else None
            permanent = r.status_code < 500 and r.status_code not in (408, 429)
            raise GatewayError(f"PushinPay {r.status_code}: {message or 'erro'}", permanent)
        return data

    def check_credentials(self) -> None:
        self._request("GET", "/api/balance")

    def create_charge(self, amount: int, webhook_url: str, split: tuple[str, int] | None) -> Charge:
        rules = [{"account_id": split[0], "value": split[1]}] if split else []
        data = self._request("POST", "/api/pix/cashIn", {"value": amount, "webhook_url": webhook_url, "split_rules": rules})
        if not isinstance(data, dict) or not data.get("id") or not data.get("qr_code"):
            raise GatewayError("Resposta inesperada da PushinPay ao criar o Pix")
        # O mesmo ID pode vir em maiúsculas ou minúsculas conforme o endpoint.
        return Charge(ref=str(data["id"]).lower(), pix_code=data["qr_code"])

    def get_payment(self, ref: str) -> PaymentInfo:
        data = self._request("GET", f"/api/transactions/{ref}")
        if not isinstance(data, dict) or "status" not in data:
            raise GatewayError("Cobrança não encontrada na PushinPay")
        status = {"paid": "paid", "canceled": "canceled", "expired": "canceled"}.get(data["status"], "pending")
        fee = data.get("fee")
        try:
            return PaymentInfo(
                ref=str(data["id"]).lower(), status=status, amount=int(data["value"]),
                fee=int(fee) if fee not in (None, "") else None,
            )
        except (KeyError, TypeError, ValueError):
            raise GatewayError("Resposta inesperada da PushinPay na consulta") from None

    def refund(self, ref: str) -> None:
        self._request("POST", f"/api/transactions/{ref}/refund")
