# Análise: concorrentes, regras e preços

Consulta feita em 31/12/2026 nos sites oficiais. O que não estava publicado aparece como "não informado".

## 1. A regra que define o produto

O Telegram é explícito ([termos para desenvolvedores de bots, 6.2](https://telegram.org/tos/bot-developers), [Payments for Digital Goods](https://core.telegram.org/bots/payments-stars)):

- Produto ou serviço **digital** vendido por bot dentro do Telegram só pode ser pago em **Telegram Stars**.
- Usar outro meio pode gerar aviso ao dono do bot e, se não for corrigido, retirada do bot.
- O comprador precisa aceitar os termos antes de pagar, e o bot precisa responder a `/paysupport`.

Acesso a grupo VIP é serviço digital. Os concorrentes anunciam Pix no bot; isso não muda a regra. Como o projeto determina não contornar regras, o PixBot Pro ficou assim:

| Onde a venda começa | Pagamento | Observação |
|---|---|---|
| Dentro do bot | Telegram Stars | O bot não menciona Pix nem o link do site |
| Fora do Telegram (site, Instagram, anúncio) | Pix | Checkout próprio; depois de pagar, o comprador abre o bot |

**Risco restante:** o Telegram reconhece que o vendedor pode ter outros canais fora do aplicativo, mas não descreve este arranjo exato (pagar no site e receber o acesso pelo bot). Consulte um advogado antes de abrir a plataforma a terceiros, e não divulgue o link do Pix dentro do Telegram.

**Impacto financeiro das Stars:** os termos citam recompensa de cerca de US$ 0,013 por Star ao desenvolvedor. O comprador paga mais que isso por Star nas lojas de aplicativos, então o preço em Stars precisa ser calculado à parte do preço em Pix.

## 2. Concorrentes

| | BotFusion | VibX | PixBot Pro hoje |
|---|---|---|---|
| Taxa publicada | Não informada no site (você relata R$ 1,00 por venda) | R$ 1,00 + 8%, gateway incluso | Configurável por cliente |
| Venda de R$ 19,99 | R$ 1,00 + gateway | R$ 2,60 | Sua taxa + gateway (Pix da PushinPay a partir de R$ 0,35) |
| Quem recebe o dinheiro | Pix direto na conta, segundo o site | A VibX recebe e repassa diariamente | Direto na conta do vendedor |
| Chargeback e MED | Não informado | A VibX assume | Do vendedor |
| Mensagens em massa | Sim | Sim, com agendamento e mídia | Fase 3 |
| Recuperação de Pix | Não informado | Sim, com downsell e remarketing | Fase 3 |
| Cupom, order bump, upsell | Não informado | Sim | Fase 3 |
| Afiliados e indicação | Não informado | Sim; 2% vitalício por indicação | Fase 3 e 4 |
| Webhooks e rastreamento | Não informado | Meta CAPI, GA4, UTMify, webhooks assinados | Fase 5 |
| Equipe com cargos | Não informado | Sim | Fase 4 |
| Taxa detalhada por venda | Não informado | Taxa única | Sim: bruto, gateway, plataforma, líquido |

Números que eles anunciam (não verificados): BotFusion, 17 mil bots e operação desde 2019; VibX, R$ 125 milhões pagos e 10 mil criadores.

**Leitura:** a VibX é a referência em recursos e vai continuar na frente até a fase 3. O espaço está em **custo e controle**: vender com a própria conta de pagamento, taxa menor e visível em cada venda.

### Melhorias que acrescentei ao pedido

- Convite com aprovação pelo ID do Telegram: vazar o link não dá acesso.
- Estorno que retira só o prazo daquela compra.
- Alerta no painel quando a remoção de um vencido falha, com botão para repetir.
- Importação de assinantes de outro serviço, para facilitar a troca de plataforma.

### Sugestões para as próximas fases, vindas da análise

Order bump, downsell quando o Pix expira, eventos para Meta CAPI e UTMify, e acesso para equipe com cargos.

## 3. PushinPay

Fontes: [documentação](https://app.theneo.io/pushinpay/pix), [guia de integração](https://pushinpay.com.br/llms.txt), [termos](https://pushinpay.com.br/termos-de-uso).

| Ponto | Regra | Como o sistema trata |
|---|---|---|
| Consulta de status | Máximo 1 por minuto por cobrança; abaixo disso a conta pode ser bloqueada | Intervalo de 61 s garantido no banco |
| Aviso ao comprador (4.10) | Texto obrigatório antes do pagamento | Exibido no checkout |
| Split | Existe, para contas PushinPay; soma máxima de 50% | Suportado; desligado até você informar o ID da sua conta |
| Estorno | Até 30 dias | Botão em Vendas |
| Taxa | R$ 0,35 no guia e "a partir de"; outro trecho do site cita R$ 0,55 | Usa a taxa que a API devolver; sem ela, estimativa marcada como tal |
| Maioridade (4.2) | O vendedor deve confirmar 18+ quando o conteúdo exigir | **Ainda não implementado** |

**Split:** tecnicamente viável. Confirme com a PushinPay, por escrito, que cobrar a taxa da plataforma por split de contas de terceiros é permitido no seu contrato.

## 4. Preço sugerido (decisão sua)

Ponto de partida: **R$ 0,50 + 2% por venda, sem mensalidade**. Em R$ 19,99 são R$ 0,90, mais R$ 0,35 do Pix: R$ 1,25 no total, contra R$ 2,60 na VibX. É uma hipótese; não inclui impostos, suporte nem custo de disputas.
