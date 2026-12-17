# Infra do robô do Domínio na AWS

Plano: *Plano-RPA-Dominio-AWS* (Zaidon, 17/12/2026). Tudo em CloudFormation; nada à mão no console,
exceto as senhas.

## Etapa 1: `etapa1-base.yml` (pilha `rpa-dominio-<ambiente>-base`)

| Cria | Detalhe |
|------|---------|
| Subnet privada `10.0.101.0/28` (us-east-1a) | tabela de rotas própria; internet pelo NAT que já existe (IP de saída `34.196.35.2`) |
| Security group | **nenhuma entrada**; saída 443 (AWS, API), 80 (pacotes do Ubuntu), 1199 (VPN da MDA) |
| Bucket `rpa-levdata-dev` | privado, criptografado, com versões; o robô só mexe em `rpa-dominio/`. **Fica** se a pilha for apagada |
| Role `rpa-dominio-dev-ec2` | SSM, leitura dos segredos `rpa/rpa-dominio-*` e `rpa/vpn-mda*`, a pasta do robô no bucket, logs |
| EC2 `rpa-dominio-dev` | Ubuntu 26.04, t3.medium, disco de 30 GB criptografado, IMDSv2, sem chave SSH (acesso pelo SSM) |
| Logs `/rpa/rpa-dominio/dev` | 30 dias |

Na 1ª partida a EC2 instala `freerdp3-x11 xvfb xdotool openvpn python3-venv`, cria o usuário `rpa`
e liga o serviço `openvpn-client@mda`. A configuração da VPN é montada a cada partida a partir do
Secrets Manager (serviço `rpa-vpn-config`, antes da VPN) e fica só na memória (`/run/rpa-vpn`). Só o
servidor da MDA (192.168.0.251) passa pela VPN; a rota padrão e o DNS que a MDA empurra são ignorados
(os nomes seguem pelo DNS da AWS).

O S3 sai pelo NAT (volume pequeno). O endpoint de S3 que já existe não é usado, porque ligar a ele
mexeria num recurso compartilhado da VPC.

### Antes de criar

1. OK do Zaidon ou do Felipe: a pilha cria uma role nova.
2. Com a VPN do perfil atual (o do Paulo): a EC2 conecta sozinha ao ligar. Não deixe as duas
   conexões ao mesmo tempo. O ideal é o perfil só do robô, pedido ao TI da MDA.

### Criar (primeiro só a prévia, depois aplicar)

    aws cloudformation deploy --stack-name rpa-dominio-dev-base \
      --template-file dominio/infra/etapa1-base.yml \
      --capabilities CAPABILITY_NAMED_IAM --tags Projeto=RPA-LevData \
      --profile AWSAdministratorAccess-018061303185 --region us-east-1 \
      --no-execute-changeset

O comando mostra o *change set*: conferir e então aplicar com `aws cloudformation execute-change-set`.

### Senhas (Secrets Manager, criadas por quem tem a senha; nunca no código nem no chat)

| Segredo | Formato | Usado na |
|---------|---------|----------|
| `rpa/vpn-mda-perfil` | o arquivo `.ovpn` inteiro (texto) | etapa 1 |
| `rpa/vpn-mda` | `{"usuario": "...", "senha": "..."}` | etapa 1 |
| `rpa/rpa-dominio-mda` | `{"usuario": "...", "senha": "..."}` (Windows do servidor da MDA) | etapa 2 |
| `rpa/rpa-dominio-app` | `{"usuario": "...", "senha": "..."}` (Domínio) | etapa 2 |
| `rpa/rpa-dominio-api-dev` | `{"email": "...", "senha": "..."}` (API do Lev Notas, DEV) | etapa 2 |

O perfil vai direto do arquivo, sem passar pelo histórico do terminal:

    aws secretsmanager create-secret --name rpa/vpn-mda-perfil \
      --secret-string file://"$HOME/Downloads/VPN MDAFAP.ovpn" \
      --profile AWSAdministratorAccess-018061303185 --region us-east-1

Os outros: no console do Secrets Manager, "Outro tipo de segredo", pares chave/valor.

### Teste da etapa 1

    aws ssm start-session --target <InstanceId> --profile AWSAdministratorAccess-018061303185
    sudo systemctl status openvpn-client@mda       # VPN ligada
    ip route get 192.168.0.251                      # tem de sair pelo tun0
    timeout 5 bash -c '</dev/tcp/192.168.0.251/3389' && echo "servidor da MDA ok"
    sudo -u rpa aws s3 ls s3://rpa-levdata-dev/rpa-dominio/

Sem o plugin do Session Manager na máquina local, os mesmos comandos vão por
`aws ssm send-command --document-name AWS-RunShellScript`, e a saída sai em `get-command-invocation`.

Depois do teste, desligar: `aws ec2 stop-instances --instance-ids <InstanceId>`.

### Custo (us-east-1)

EC2 t3.medium ~US$0,05 por hora ligada; disco ~US$2,40/mês; segredos ~US$0,40/mês cada;
o resto, centavos.

## Próximas etapas

2. Robô: ler as senhas do Secrets Manager, baixar do bucket as imagens das empresas aprovadas e
   guardar o histórico (índices) no bucket.
3. Acionamento: Lambda + API + Step Functions (`serverless.yml`).
