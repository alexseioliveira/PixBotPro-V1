"""Contrato que todo provedor de pagamento precisa cumprir."""
from dataclasses import dataclass
from typing import Protocol


class GatewayError(Exception):
    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True)
class Charge:
    ref: str
    pix_code: str


@dataclass(frozen=True)
class PaymentInfo:
    ref: str
    status: str  # pending | paid | canceled
    amount: int
    fee: int | None


class PaymentGateway(Protocol):
    label: str
    disclaimer: str
    min_amount: int
    min_check_interval: int  # segundos entre consultas da mesma cobrança

    def __init__(self, token: str, sandbox: bool): ...
    def check_credentials(self) -> None: ...
    def create_charge(self, amount: int, webhook_url: str, split: tuple[str, int] | None) -> Charge: ...
    def get_payment(self, ref: str) -> PaymentInfo: ...
    def refund(self, ref: str) -> None: ...
