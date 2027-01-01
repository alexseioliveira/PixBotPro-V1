# Roteiro

Pronto = implementado e coberto por teste automático com serviços externos simulados.

## Fase 1: fundação
- [x] Arquitetura, banco, migrações, testes automáticos no GitHub
- [x] Contas separadas, login, 2FA, limite de tentativas, auditoria
- [x] Cadastro e ativação de bots; vínculo automático de grupos e canais

## Fase 2: operação comercial
- [x] Planos (minutos a vitalício), teste gratuito, preços separados em Pix e Stars
- [x] Pix via PushinPay no checkout web; Telegram Stars no bot; estorno nos dois
- [x] Convite individual, aprovação por ID, renovação que soma, lembretes, remoção automática
- [x] Gestão manual, bloqueio, importação e exportação CSV
- [x] Avisos de venda, renovação e estorno no Telegram
- [ ] **Teste com dinheiro real em um grupo seu** (próximo passo)
- [ ] Confirmação de maioridade no checkout

## Fase 3: gestão e marketing
- [x] Painel financeiro, taxas por venda, gráfico, conversão, previsão (adiantados)
- [ ] Descadastro de mensagens, depois campanhas em massa com segmentos e agendamento
- [x] Recuperação de vendas: lembrete em Stars no bot e contato por WhatsApp para Pix
- [ ] Upsell, downsell, order bump
- [ ] Cupons e ofertas temporárias
- [ ] Links de campanha com origem da venda; relatórios; exportação .xlsx; relatório diário no Telegram
- [ ] Vídeos e botões personalizados nas mensagens; horários de envio
- [ ] Afiliados com comissão, painel e repasses

## Fase 4: abertura ao público
- [x] Superadmin: contas, taxas, limites, suspensão, falhas (adiantado)
- [x] Cadastro pelo site (pronto e desligado: `SIGNUP_ENABLED=false`)
- [ ] Confirmação de e-mail e recuperação de senha
- [ ] Cobrança da taxa que não passou por split; planos mensais, anuais e vitalícios do SaaS
- [ ] Termos e privacidade revisados por advogado; exclusão de dados (LGPD) pelo painel
- [ ] Criptografia em repouso, Row-Level Security, teste de carga e de invasão
- [x] Página comercial com demonstração interativa e calculadora de taxas
- [ ] Suporte, equipe com cargos, programa de indicação

## Fase 5: expansão
- [ ] Mercado Pago, Asaas, Efí, Stripe
- [ ] API pública e webhooks de saída, Meta CAPI, UTMify
- [ ] IA para textos, white label
