# Oracle Always Free Provisioner

Um robô em Python que tenta criar uma VM **Always Free** ARM64 na Oracle Cloud até abrir vaga — e te avisa quando consegue.

**A ideia é simples:** em vez de você ficar clicando no navegador e copiando 4 ou 5 OCIDs de menus diferentes, você gera uma chave de API no painel da Oracle, cola um prompt no seu agente de IA preferido (Claude Code, Antigravity, Codex CLI, Gemini CLI) e o agente configura tudo sozinho: descobre os IDs pela SDK, gera a chave SSH e coloca o robô para rodar em segundo plano com PM2.

## O que ele provisiona

| Item | Valor |
|------|-------|
| Shape | `VM.Standard.A1.Flex` (Ampere ARM64) |
| OCPU / Memória | 2 OCPU / 12 GB (captura 1 OCPU / 6 GB primeiro e escala em degraus) |
| Disco (boot volume) | 200 GB |
| Sistema | Oracle Linux 9 (ARM64) |
| Região | `us-ashburn-1` (a mais disputada — mas funciona em qualquer região) |
| Custo | R$ 0,00 — dentro do limite Always Free |

## A história real por trás do robô

O datacenter de Ashburn não tinha mais vagas. O robô ficou tentando sozinho por **9 dias (26/11–04/12/2026)**: foram **18.771 tentativas** até capturar 1 OCPU com 6 GB de RAM e, em 2 etapas seguintes, escalar sozinho para 4 OCPUs e 24 GB de RAM. Assim que a instância ficou `RUNNING`, ele salvou o recibo (`success.json`) e avisou na hora.

## Por que 2 OCPU / 12 GB (e não 4 / 24)?

Os 4 OCPUs e 24 GB foram a cota do autor — a conta dele foi criada em novembro de 2026, **antes** de a Oracle mudar o catálogo, e manteve o limite antigo. **Para quem cria a conta hoje, o Always Free é 2 OCPU / 12 GB** — e é esse o alvo padrão do robô.

> ⚠️ **Não use os parâmetros do autor.** Sob a política atual, uma instância A1 com 4 OCPU / 24 GB **não é gratuita — é pay-as-you-go e será cobrada**. Por isso o script **recusa** qualquer alvo acima de 2 OCPU / 12 GB, a menos que você passe `--allow-paid-scale-up` explicitamente (aceitando a cobrança).
>
> 💡 **Há esperança:** os limites do Always Free já mudaram antes. Se a Oracle devolver as capacidades maiores ao plano gratuito, basta rodar o script com `--ocpus 4 --memory 24 --allow-paid-scale-up` (e conferir no painel de custos se continua R$ 0,00).

## Como funciona (fluxo "zero-friction")

1. **Você (navegador, 2 minutos):** gera a API Key no painel da Oracle Cloud — baixa o arquivo `.pem` e copia o bloco `[DEFAULT]` (usuário, tenancy, fingerprint, região).
2. **Você (terminal):** copia o **Prompt Mestre** abaixo, cola na CLI do seu agente de IA e aperta `Enter`.
3. **O agente faz tudo:** clona este repositório, lê `AGENT_INSTRUCTIONS.md`, configura as credenciais, descobre os IDs (Availability Domains, sub-rede pública, imagem ARM64) via SDK da Oracle, gera sua chave SSH e inicia o robô com PM2.
4. **O robô tenta sozinho:** alterna entre os Availability Domains com intervalos aleatórios (para não tomar bloqueio da API) até a Oracle liberar capacidade. Quando consegue, salva `success.json` e te avisa.

> ⚠️ **Não compartilhe** seu arquivo `.pem`, seus OCIDs ou sua fingerprint com ninguém — são as chaves da sua conta. O robô só usa esses dados localmente, na sua máquina.

> ⚠️ **Cloud Shell não serve para rodar o robô:** o Cloud Shell da Oracle desliga após ~20 minutos de inatividade. O robô precisa rodar numa máquina ligada 24h — seu PC, um Raspberry Pi, outra VPS ou a micro-instância AMD do Always Free.

## Prompt Mestre

Copie o texto abaixo, preencha os dois campos entre colchetes com os dados que você gerou no passo 1 e cole no terminal do seu agente de IA:

```text
Quero provisionar uma VM gratuita (Always Free) ARM64 (VM.Standard.A1.Flex) na Oracle Cloud.

Instruções para o Agente:
1. Clone o repositório: https://github.com/Chamatozen/oracle-always-free-provisioner
2. Leia o arquivo AGENT_INSTRUCTIONS.md dentro do repositório para entender o protocolo.
3. Configure as credenciais OCI com os dados abaixo que acabei de gerar:

--- DADOS DA API ORACLE ---
Caminho da chave privada .pem: [COLE_O_CAMINHO_DO_ARQUIVO.pem]
Bloco do config:
[COLE_AQUI_O_BLOCO_[DEFAULT]_DA_ORACLE]
---------------------------

Execute o setup completo, faça a autodescoberta dos IDs via OCI SDK, gere minha chave SSH local e coloque o robô para rodar em segundo plano com PM2. Mostre os logs no final.
```

## Uso manual (sem agente)

Se preferir rodar na mão:

```bash
# 1. Configure as credenciais (~/.oci/config + ~/.oci/oci_api_key.pem)
# 2. Gere a chave SSH (se ainda não tiver)
ssh-keygen -t ed25519 -f ~/.ssh/oci_a1_ed25519 -N ""

# 3. Instale as dependências
python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

# 4. Rode em segundo plano com PM2
pm2 start run.sh --name oracle-provisioner
pm2 save
pm2 logs oracle-provisioner
```

Só para descobrir os recursos (sem criar nada):

```bash
./venv/bin/python provisioner.py --discover-only
```

Opções úteis:

```bash
./venv/bin/python provisioner.py --help
```

## Arquivos

| Arquivo | O quê |
|---------|-------|
| `AGENT_INSTRUCTIONS.md` | Protocolo de execução para agentes de IA (o "cérebro" do repo) |
| `SKILL.md` | Atalho para Claude Code / Cursor / Windsurf |
| `README.md` | Este documento + Prompt Mestre |
| `requirements.txt` | Dependências Python (`oci`) |
| `provisioner.py` | O robô: autodescoberta, loop de tentativas, escala e `success.json` |
| `run.sh` | Wrapper: venv + PM2 |

## Observações

- O robô grava `state.json` (progresso das tentativas) e `success.json` (recibo da conquista) no diretório onde roda. Esses arquivos contêm dados da sua conta — não os compartilhe nem os commite.
- A cota oficial do Always Free mudou: contas criadas hoje começam com 2 OCPU / 12 GB no catálogo. O robô captura 1 OCPU / 6 GB primeiro e escala até o alvo padrão de 2 OCPU / 12 GB. Para mirar acima disso é preciso passar `--allow-paid-scale-up` — e aceitar que será cobrado (veja "Por que 2 OCPU / 12 GB").
- Notificação por WhatsApp: existe um hook `notify_whatsapp()` em `provisioner.py`, marcado como TODO — conecte o seu mecanismo de envio preferido (o repositório não inclui chaves, números ou credenciais de mensageria).
