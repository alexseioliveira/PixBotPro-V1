from app.models import Gateway
from app.security import decrypt
from app.services.gateways.base import Charge, GatewayError, PaymentGateway, PaymentInfo
from app.services.gateways.pushinpay import PushinPay

# Para adicionar um provedor: implemente PaymentGateway e registre aqui.
PROVIDERS: dict[str, type[PaymentGateway]] = {"pushinpay": PushinPay}


def client_for(gateway: Gateway) -> PaymentGateway:
    return PROVIDERS[gateway.provider](decrypt(gateway.token_enc), gateway.sandbox)


__all__ = ["PROVIDERS", "Charge", "GatewayError", "PaymentGateway", "PaymentInfo", "client_for"]
