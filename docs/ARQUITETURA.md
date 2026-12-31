# Arquitetura

```
Comprador ─ navegador ──► Caddy (HTTPS) ──► app (FastAPI: painel, checkout, webhooks)
Telegram / PushinPay ─ webhooks ─┘                    │
                                                 PostgreSQL ◄── worker (fila, vencimentos, avisos)
```

## Mudanças em relação à sugestão inicial

| Sugerido | Adotado | Motivo |
|---|---|---|
| Next.js | Páginas geradas pelo próprio FastAPI | Um só código e uma só linguagem; menos memória e menos para atualizar. A API pública da fase 5 permite outro frontend depois |
| Redis | Fila no PostgreSQL | A tarefa "liberar acesso" é gravada na mesma transação do pagamento: ou os dois existem, ou nenhum. Também é um serviço a menos no backup |
| Nginx + Certbot | Caddy | Emite e renova o certificado HTTPS sozinho |

Quando rever: se a fila passar a acumular com um worker, basta subir mais (`docker compose up -d --scale worker=2`); o Redis só se justifica com volume muito maior.

## Organização do código

| Pasta | Função |
|---|---|
| `app/models.py` | Tabelas |
| `app/security.py` | Criptografia, senhas, 2FA, limite de tentativas |
| `app/services/gateways/` | Provedores de pagamento; um novo provedor implementa `base.py` |
| `app/services/payments.py` | Pedidos, confirmação, estorno |
| `app/services/access.py` | Prazos, liberação, remoção |
| `app/services/botflow.py` | Conversa do bot |
| `app/worker.py` | Fila e agendamentos |
| `app/routes/` | Páginas e webhooks |

## Banco de dados

```mermaid
erDiagram
  accounts ||--o{ users : "acessa"
  accounts ||--o{ bots : "tem"
  accounts ||--o{ gateways : "tem"
  bots ||--o{ chats : "administra"
  bots ||--o{ plans : "vende"
  bots ||--o{ customers : "atende"
  plans }o--o{ chats : "libera"
  plans ||--o{ orders : "gera"
  customers ||--o{ orders : "compra"
  customers ||--o{ memberships : "possui"
  chats ||--o{ memberships : "controla"
  orders ||--o{ order_grants : "acrescenta prazo"
  memberships ||--o{ order_grants : "recebe"
```

Apoio: `jobs` (fila), `access_events` (entradas e saídas), `audit_logs`, `webhook_events`, `login_sessions`, `rate_limits`, `processed_updates`, `worker_heartbeat`.

- O acesso é **por pessoa e grupo**, não por plano. Por isso trocar de 30 para 90 dias soma prazo em vez de criar uma segunda assinatura.
- O pedido guarda cópia do nome, prazo e preço do plano. Editar o plano não altera vendas antigas.
- Reais em centavos, Stars em unidades. As duas moedas nunca são somadas.

## Garantias e onde estão testadas

| Garantia | Como | Teste |
|---|---|---|
| Aviso falso de pagamento não libera | O webhook só agenda; a confirmação vem da consulta à API, com ID e valor conferidos | `test_webhook_falso_nao_libera`, `test_valor_divergente_nao_libera` |
| Confirmação repetida não soma prazo | Pedido travado no banco | `test_confirmacoes_simultaneas_somam_um_prazo` |
| Clique duplo não gera dois Pix | Chave única por formulário | `test_envio_duplo_do_checkout_gera_uma_cobranca` |
| Convite vazado não funciona | Aprovação pelo ID do Telegram | `test_convite_vazado_e_recusado` |
| Um cliente não vê dados de outro | Todo registro passa por `owned()` ou filtro de conta | `test_um_cliente_nao_alcanca_dados_de_outro` |
| Bot não oferece Pix | Só planos com preço em Stars | `test_bot_nunca_oferece_pix` |
| Queda do servidor não perde tarefas | Fila e vencimentos ficam no banco | tarefa reservada por 5 min e devolvida à fila |

## Limites conhecidos

- A criptografia cobre os tokens, não o disco inteiro. Os [termos do Telegram (4.4)](https://telegram.org/tos/bot-developers) pedem dados de usuários criptografados em repouso: ative criptografia de disco ou de coluna antes de abrir a terceiros.
- A separação entre clientes é feita na aplicação. Row-Level Security do PostgreSQL é um reforço planejado para a fase 4.
- Não há recuperação de senha por e-mail; use `python -m app.cli trocar-senha`.
- Mensagens podem, em caso raro de queda no meio do envio, chegar duas vezes. Prazos e cobranças não.
