# Implantação na VPS

Tempo aproximado: 30 minutos, mais a espera do DNS.

## 1. Antes de tudo: troque as credenciais expostas

O histórico deste repositório é público e contém tokens antigos. Apagar os arquivos **não** resolve.

1. **Telegram:** no @BotFather, envie `/revoke`, escolha cada bot antigo e gere um novo token.
2. **PushinPay:** no painel, apague o token antigo e gere outro.
3. **GitHub:** em *Settings › General › Danger Zone*, torne o repositório privado.

## 2. Domínio

O Telegram exige HTTPS, então é preciso um domínio. No serviço onde ele foi registrado, crie:

| Tipo | Nome | Valor |
|---|---|---|
| A | `app` | IP da VPS |

Confira no seu computador com `ping app.seudominio.com.br`: deve aparecer o IP da VPS.

## 3. Instalação

Entre na VPS pelo terminal:

```bash
ssh root@IP_DA_VPS
```

Baixe o projeto. Com o repositório privado, o GitHub pede usuário e um *token de acesso* (GitHub › Settings › Developer settings › Fine-grained tokens, só leitura deste repositório) no lugar da senha:

```bash
apt-get update && apt-get install -y git
git clone https://github.com/alexseioliveira/PixBotPro-V1.git /opt/pixbot
cd /opt/pixbot
bash deploy/install.sh
```

O script pergunta o domínio e o e-mail de contato. **Resultado esperado:** `Instalado. Próximos passos:`

> O script ativa o firewall liberando só SSH na porta padrão, 80 e 443. Se seu SSH usa outra porta, libere-a antes com `ufw allow PORTA/tcp`.

Copie o conteúdo do arquivo `.env` para um gerenciador de senhas:

```bash
cat /opt/pixbot/.env
```

Crie seu acesso de dono (a senha não aparece enquanto você digita):

```bash
docker compose exec app python -m app.cli criar-superadmin seu@email.com
```

**Resultado esperado:** `Pronto.`

Abra `https://app.seudominio.com.br/saude`. **Resultado esperado:** `{"banco":"ok","worker":"ok"}`

## 4. Configuração no painel

1. **Configurações:** ative a verificação em duas etapas.
2. **Meus bots:** cole o token novo, clique em **Ativar bot** e depois em **Receber avisos de venda**.
3. **Grupos e canais:** siga os passos da tela. O grupo deve aparecer como **Pronto**.
4. **Integrações:** cole o token da PushinPay. Se ela pedir IP autorizado, use o da VPS.
5. **Planos e ofertas:** crie os planos.

Se o bot ainda é usado no BotFusion, crie **outro bot** para testar: ao ativar aqui, ele para de funcionar lá.

## 5. Teste com dinheiro de verdade

Use um grupo de teste e uma segunda conta do Telegram (o bot não remove donos nem administradores). Pague a partir de uma conta bancária que não seja da mesma titularidade da conta PushinPay.

| Passo | Esperado |
|---|---|
| Crie um plano de 10 minutos por R$ 1,00 e 1 Star, só para o grupo de teste | Plano na lista |
| Copie o link do site, abra no navegador e pague o Pix | A página muda sozinha para "Pagamento confirmado" |
| Confira o aviso no Telegram e a venda no painel | Taxa e líquido iguais aos do extrato da PushinPay |
| Abra o bot pelo botão e entre no grupo | Entrada aprovada em segundos |
| Peça a outra conta para usar o mesmo convite | Entrada recusada |
| Espere 10 minutos | A pessoa é removida e recebe o aviso |
| Compre de novo, com Stars, dentro do bot | Acesso liberado |
| Em Vendas, estorne as duas | Dinheiro e Stars devolvidos, acesso encerrado |

Só migre seus grupos depois que tudo passar.

## 6. Atualizar

```bash
cd /opt/pixbot && bash deploy/update.sh
```

Faz backup, baixa a versão nova e confere. **Resultado esperado:** `Atualizado e funcionando.`

## 7. Backup fora do servidor

O backup roda às 3h17 e guarda 14 dias **na própria VPS**. Para enviar para fora:

```bash
apt-get install -y rclone
rclone config          # crie um destino chamado "gdrive", por exemplo
nano /opt/pixbot/.env  # RCLONE_REMOTE=gdrive:pixbot-backups
bash /opt/pixbot/deploy/backup.sh
```

**Resultado esperado:** `... enviado para gdrive:pixbot-backups`

Restaurar: `bash deploy/restore.sh backups/NOME_DO_ARQUIVO`. O `.env` original é necessário.

## 8. Vigilância

Crie um monitor gratuito (UptimeRobot ou similar) para `https://app.seudominio.com.br/saude`, com aviso no celular. Ele acusa tanto servidor fora do ar quanto worker parado.

| Situação | Comando, em `/opt/pixbot` |
|---|---|
| Ver se tudo está no ar | `docker compose ps` |
| Ver erros | `docker compose logs --tail 100 app worker` |
| Reiniciar | `docker compose restart app worker` |
| Esqueci a senha | `docker compose exec app python -m app.cli trocar-senha EMAIL` |
| Perdi o celular do 2FA | `docker compose exec app python -m app.cli desligar-2fa EMAIL` |
