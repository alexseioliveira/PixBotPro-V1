from app.models import Account


def platform_fee(account: Account, amount: int, currency: str) -> int:
    """Taxa do PixBot Pro. Em Stars só vale o percentual: a parte fixa é definida em reais."""
    if account.fee_exempt or amount <= 0:
        return 0
    percent = (amount * account.fee_percent_bp + 5000) // 10000
    fixed = account.fee_fixed_cents if currency == "BRL" else 0
    return min(percent + fixed, amount)
