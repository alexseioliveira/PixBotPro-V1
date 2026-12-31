"""Configuração lida de variáveis de ambiente (arquivo .env). Nenhum segredo fica no código."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    # Uma ou mais chaves Fernet separadas por vírgula. A primeira cifra; todas decifram (permite rotação).
    encryption_keys: str
    # Endereço público com HTTPS, sem barra no final. Ex.: https://app.seudominio.com.br
    public_url: str
    signup_enabled: bool = False
    # Taxa anunciada no site e aplicada a quem se cadastra por ele. 100 bp = 1%.
    signup_fee_fixed_cents: int = 50
    signup_fee_percent_bp: int = 0
    timezone: str = "America/Sao_Paulo"
    session_hours: int = 12
    # ID da conta PushinPay da plataforma. Vazio = a taxa é só registrada, sem split automático.
    platform_pushinpay_account_id: str = ""
    # Minutos em que uma cobrança Pix fica disponível no checkout.
    pix_window_minutes: int = 60
    privacy_contact: str = ""

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
