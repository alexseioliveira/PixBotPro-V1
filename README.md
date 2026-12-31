# PixBot Pro

Plataforma para vender e controlar o acesso a grupos e canais pagos no Telegram.

**Situação:** fases 1 e 2 implementadas e testadas com Telegram e PushinPay simulados. Falta o teste com contas reais ([roteiro](docs/IMPLANTACAO.md#5-teste-com-dinheiro-de-verdade)).

| Documento | Conteúdo |
|---|---|
| [docs/IMPLANTACAO.md](docs/IMPLANTACAO.md) | Instalar na VPS, configurar, testar, atualizar, backup |
| [docs/ANALISE.md](docs/ANALISE.md) | Concorrentes, regras do Telegram e da PushinPay, preços |
| [docs/ARQUITETURA.md](docs/ARQUITETURA.md) | Decisões técnicas, banco de dados, fluxos |
| [docs/ROTEIRO.md](docs/ROTEIRO.md) | O que está pronto e o que falta, por fase |

## Desenvolvimento

Precisa de Python 3.13 e PostgreSQL com um banco vazio chamado `pixbot_test`.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
export TEST_DATABASE_URL=postgresql+psycopg://USUARIO:SENHA@localhost/pixbot_test
pytest -q      # esperado: 37 passed
ruff check .
```

Mudou `app/models.py`? Gere a migração com `alembic revision --autogenerate -m "descrição"` e revise o arquivo criado.
