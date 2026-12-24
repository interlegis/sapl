# Anubis no download de documentos públicos (piloto)

O nginx do SAPL pergunta ao Anubis, um sidecar no mesmo pod, se o cliente já
passou no desafio antes de entregar documentos (PDF, Office, ODF) de
`/media/sapl/public/`. Imagens, `/api/`, páginas e arquivos restritos não são
verificados. Sem a variável `ANUBIS_URL`, nada muda. Se o Anubis cair, os
documentos continuam sendo entregues.

Requer uma imagem do SAPL com `docker/config/nginx/anubis/`: atualize a imagem
antes, em um passo separado, e só depois aplique o piloto.

    NS=<namespace>
    DOMINIO=<endereço público, sem https://>

    kubectl create secret generic anubis-key -n $NS \
      --from-literal=ED25519_PRIVATE_KEY_HEX=$(openssl rand -hex 32)
    kubectl create configmap anubis-policy -n $NS --from-file=botPolicy.yaml
    sed "s/DOMINIO/$DOMINIO/" deployment-patch.yaml > /tmp/anubis-patch.yaml
    kubectl patch deployment $NS-sapl -n $NS --type strategic \
      --patch-file /tmp/anubis-patch.yaml

- Libere integrações conhecidas, por IP, em `botPolicy.yaml`.
- Um redeploy pelo Helm/Rancher pode desfazer o patch.
- Com mais de uma réplica, troque o `store` para `valkey`.
- Desligar: `kubectl set env deployment/$NS-sapl -n $NS -c sapl ANUBIS_URL-`
- Teste local: `docker/scripts/test_nginx_anubis.sh`
