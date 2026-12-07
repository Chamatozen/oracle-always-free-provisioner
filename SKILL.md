---
name: oracle-always-free-provisioner
description: Provisiona uma VM Always Free ARM64 (VM.Standard.A1.Flex, 4 OCPU / 24 GB) na Oracle Cloud com um robô Python que tenta até abrir vaga. Use quando o usuário quiser criar uma VPS grátis da Oracle sem copiar OCIDs manualmente.
---

# Oracle Always Free Provisioner

Leia `AGENT_INSTRUCTIONS.md` neste repositório e siga o protocolo de execução passo a passo (credenciais OCI, chave SSH, autodescoberta dos IDs, ambiente Python, PM2 e verificação final).

O fluxo do usuário é: gerar a API Key no painel da Oracle (download do `.pem` + bloco `[DEFAULT]`) e colar o Prompt Mestre (em `README.md`) no terminal do agente. O agente faz todo o resto.
