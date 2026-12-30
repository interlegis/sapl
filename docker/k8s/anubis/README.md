# Anubis no download de documentos públicos

Um serviço central, no namespace `sapl-anubis`, atende todas as casas do cluster.
O nginx de cada SAPL pergunta a ele se o cliente já passou no desafio antes de
entregar documentos (PDF, Office, ODF) de `/media/sapl/public/` e os anexos de
uma matéria reunidos em PDF ou ZIP (`/materia/docacessorio/`). Os documentos
continuam saindo do SAPL, sem passar pelo Anubis. Imagens, `/api/`, páginas e
arquivos restritos não são verificados; os PDFs de `/relatorios/` podem ser, com
`ANUBIS_PAGINAS` (abaixo).

Quem não resolve o desafio recebe 403. **Uma casa só usa o Anubis se tiver a
variável `ANUBIS_URL`**; sem ela, nada muda.

## Instalar

    kubectl apply -f namespace.yaml
    kubectl create secret generic anubis-key -n sapl-anubis \
      --from-literal=ED25519_PRIVATE_KEY_HEX=$(openssl rand -hex 32)
    kubectl apply -k .
    kubectl rollout status deployment/anubis -n sapl-anubis

Crie a chave uma única vez: trocá-la invalida os cookies já emitidos.

Antes de ligar uma casa:

- O domínio dela precisa estar em `REDIRECT_DOMAINS` (`anubis.yaml`).
- Libere integrações conhecidas, por IP, em `botPolicy.yaml`. O contato para
  pedir a liberação fica no rodapé da página do desafio (`impressum`), comentado
  até ser preenchido.

## Ligar em uma casa

Requer uma imagem do SAPL com `docker/config/nginx/anubis/`: atualize a imagem
antes, em um passo separado.

    NS=<namespace>
    URL=http://anubis.sapl-anubis.svc.cluster.local:8923

    # Deve responder 401. Se o pod não alcança o Anubis, os documentos saem sem
    # desafio e nada acusa o problema.
    kubectl exec -n $NS deployment/$NS-sapl -c sapl -- curl -s -o /dev/null \
      -w '%{http_code}\n' -A Mozilla/5.0 -H 'X-Real-IP: 192.0.2.1' \
      $URL/.within.website/x/cmd/anubis/api/check

    kubectl set env deployment/$NS-sapl -n $NS -c sapl ANUBIS_URL=$URL

Desligar: `kubectl set env deployment/$NS-sapl -n $NS -c sapl ANUBIS_URL-`

Os dois comandos reiniciam o pod do SAPL. Guarde `ANUBIS_URL` também nos valores
do Helm/Rancher: um redeploy pode desfazê-los.

### Relatórios

Para exigir o desafio também em `/relatorios/`, defina `ANUBIS_PAGINAS=relatorios`
além de `ANUBIS_URL`. Vale também para quem está logado. Para voltar a verificar
só os documentos, remova a variável.

## Falhas

| Falha | Efeito |
|---|---|
| Anubis fora do ar | Documentos entregues sem desafio |
| Valkey fora do ar | Erro para novos visitantes por ~10 s; depois, documentos entregues sem desafio |
| Domínio fora de `REDIRECT_DOMAINS` | O visitante recebe uma página de erro |

As métricas do Prometheus ficam na porta 9090 de cada pod. Se
`rate(anubis_challenges_issued[5m])` zerar, os documentos estão saindo sem
desafio: só as sondas dos pods já o mantêm acima de zero.

## Docker Compose e teste

`docker/docker-compose.yaml` traz um Anubis para uma instalação única, com a
política de `docker/anubis/`. Para usá-lo, defina `ANUBIS_URL` (veja os
comentários no arquivo).

Teste local: `docker/scripts/test_nginx_anubis.sh`
