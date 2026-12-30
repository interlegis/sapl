# API do voto individual (tablets)

Para aplicativos de tablet (o do próprio SAPL e os de terceiros) que
registram o voto nominal do parlamentar em uma matéria. Para ler o
andamento da sessão (painel, telão), veja `docs/api-sessao-painel.md`.

## Rodada de votação

Cada vez que a Mesa abre a votação de um item da pauta (ordem do dia ou
expediente) começa uma **rodada**, identificada por um `rodada_id` (UUID).
Anulada e reaberta, a mesma matéria ganha outra rodada, com número 2, 3...

| situação     | quando                                                        |
|--------------|---------------------------------------------------------------|
| `aberta`     | recebendo votos                                               |
| `registrada` | a Mesa encerrou e gravou o resultado                          |
| `cancelada`  | a Mesa cancelou antes do resultado (votos apagados)           |
| `anulada`    | o resultado registrado foi anulado (votos e resultado apagados) |

O voto sempre informa a rodada que o tablet está mostrando. O servidor só
o aceita se for a rodada aberta: um pedido atrasado da rodada anterior é
recusado (409 `rodada_encerrada`) e não entra na rodada nova.

## Fluxo

1. Autenticar: `POST /api/auth/token` (usuário e senha da conta do
   parlamentar) e mandar `Authorization: Token <token>` nas chamadas
   seguintes. Com a sessão do navegador também funciona, com o cabeçalho
   `X-CSRFToken`.
2. `GET /api/sessao/votante/estado/`: o que mostrar e a `rodada_id`.
3. O parlamentar toca no voto: o aplicativo gera um `request_id` (UUID v4)
   e incrementa `seq`.
4. `POST /api/sessao/votante/voto/` com `{rodada_id, voto, request_id, seq}`.
5. Resposta 201 (ou 200 no reenvio): o **recibo**. Mostre o voto do recibo,
   não o voto tocado.
6. Sem resposta (rede caiu, tempo esgotado): consulte
   `GET /api/sessao/votante/voto/?rodada_id=...&request_id=...`. Se o voto
   foi gravado, o recibo volta; senão, reenvie **o mesmo** `request_id`.
7. Quando a votação mudar (aviso pelo WebSocket do painel ou nova consulta
   ao estado), leia o estado de novo. Se a `rodada_id` mudou, descarte o
   que estava na tela.

A conta precisa da permissão `parlamentares.can_vote` e de um cadastro de
Votante. O voto é sempre do parlamentar da conta: a API não aceita votar
por outro.

## Endpoints

### `GET /api/sessao/votante/estado/`

```json
{
  "versao": 1,
  "tipo": "materia",
  "parlamentar_id": 31,
  "sessao_id": 812,
  "materia": {"id": 5120, "texto": "PL 12/2026 - ...", "ementa": "..."},
  "item": {"id": 9001, "etapa": "ordemdia"},
  "rodada_id": "6f1c0e2a-8a7b-4c47-9a40-0e8f3b2d7c11",
  "rodada_numero": 2,
  "opcoes": ["Sim", "Não", "Abstenção"],
  "pode_votar": true,
  "motivo": null,
  "mensagem": "Aguardando seu voto.",
  "voto": null,
  "recibo": null
}
```

- `pode_votar` falso vem com `motivo` (sem votação aberta, não presente,
  registro bloqueado pela Mesa...).
- `voto`/`recibo`: o último voto deste parlamentar **nesta rodada**.
- `tipo` hoje é sempre `materia`. A eleição da Mesa usará o mesmo
  formato, com `tipo: "eleicao"`.

### `POST /api/sessao/votante/voto/`

```json
{"rodada_id": "6f1c0e2a-...", "voto": "Sim",
 "request_id": "1d3f6b0e-2a41-4b8e-9d7a-55e2a1c0f9b4", "seq": 7}
```

- `voto`: `Sim`, `Não` ou `Abstenção`.
- `request_id` (recomendado): um por toque, repetido nas novas tentativas
  do mesmo toque. O servidor devolve o recibo original em vez de gravar de
  novo, mesmo depois de a votação ter sido encerrada.
- `seq` (recomendado): inteiro crescente por rodada no aparelho. Um pedido
  com `seq` menor ou igual ao último aceito é recusado, para que um "Sim"
  antigo, chegando atrasado, não sobrescreva o "Não" mais novo.

Recibo (201 na gravação; 200 com `reenvio: true` no reenvio):

```json
{
  "evento_id": 48213,
  "rodada_id": "6f1c0e2a-...",
  "rodada_situacao": "aberta",
  "parlamentar_id": 31,
  "voto": "Sim",
  "tipo": "voto_aceito",
  "request_id": "1d3f6b0e-...",
  "seq": 7,
  "registrado_em": "2026-12-24T10:15:32.118-03:00",
  "reenvio": false
}
```

`tipo` é `voto_aceito` (primeiro voto) ou `voto_alterado` (troca de voto
na mesma rodada).

### `GET /api/sessao/votante/voto/?rodada_id=&request_id=`

O recibo do pedido; sem `request_id`, o do último voto do parlamentar na
rodada. 404 com `codigo: "sem_voto"` quando nada foi gravado.

## Recusas

Corpo: `{"codigo": "...", "mensagem": "..."}`. A `mensagem` pode ser
mostrada ao parlamentar; o aplicativo decide pelo `codigo`.

| status | codigo               | o que fazer                                      |
|--------|----------------------|--------------------------------------------------|
| 400    | `pedido_invalido`    | corrigir o pedido (falta `rodada_id`, UUID ou `seq` inválido) |
| 400    | `voto_invalido`      | usar uma das `opcoes`                            |
| 403    | `sem_votante`        | a conta não tem permissão ou cadastro de Votante |
| 404    | `rodada_inexistente` | ler o estado de novo                             |
| 409    | `rodada_encerrada`   | a rodada foi encerrada, cancelada, anulada ou reaberta: ler o estado de novo |
| 409    | `votacao_fechada`    | o resultado já foi registrado                    |
| 409    | `registro_bloqueado` | a Mesa bloqueou novos votos para apurar          |
| 409    | `nao_presente`       | o parlamentar não está presente                  |
| 409    | `inativo`            | o parlamentar não está ativo                     |
| 409    | `nao_nominal`        | a matéria aberta não é de votação nominal        |
| 409    | `fora_de_ordem`      | `seq` antigo: um voto mais novo já foi aceito    |
| 409    | `voto_do_parlamentar`| (só Mesa) o parlamentar já votou pelo tablet     |
| 429    | —                    | aguardar `Retry-After` segundos                  |

Toda recusa fica registrada na trilha de auditoria (evento `voto_recusado`).

## Limites e recomendações

- Por conta: 30 votos por minuto (`API_THROTTLE_VOTO`) e 120 consultas de
  estado ou confirmação por minuto (`API_THROTTLE_VOTO_ESTADO`). Acima
  disso, 429 com `Retry-After`.
- Não consulte o estado em intervalo fixo curto. Use o WebSocket público
  do painel (`/ws/painel/<sessao_id>/`) como aviso de mudança e leia o
  estado quando chegar uma mensagem; sem WebSocket, no máximo a cada 5 s.
- Reconexão do WebSocket: espera crescente de 1 s até 30 s. Os códigos de
  fechamento 4401, 4403 e 4404 são definitivos (sem login, sem permissão,
  sessão inexistente): não reconecte.
- Tempo limite do POST: 8 s; até 3 tentativas, sempre confirmando pelo
  `request_id` antes de reenviar.

## Campos do painel

No snapshot do WebSocket (`type: "data"`):

| campo                       | significado                                         |
|-----------------------------|-----------------------------------------------------|
| `item_aberto.id` / `.etapa` | o item em votação (`ordemdia` ou `expediente`)      |
| `item_aberto.rodada_id`     | a rodada aberta; mudou = votação reaberta            |
| `item_aberto.rodada_numero` | 1, 2, 3... por item                                 |
| `registro`                  | `true` depois que o resultado foi registrado        |
| `mostrar_voto`              | a Casa mostra o voto individual antes do resultado  |
| `presentes[].voto`          | o voto, `"Voto Informado"` (mascarado) ou vazio     |
| `numero_votos_*`            | totais depois do registro; na simbólica, também a contagem que a Mesa digita |

## O que cada tipo de votação mostra

| tipo      | antes do resultado                                      | depois       |
|-----------|---------------------------------------------------------|--------------|
| nominal   | `Voto Informado`; o voto só se `mostrar_voto`             | votos e totais |
| simbólica | nada individual; a contagem parcial da Mesa             | totais       |
| secreta   | nada individual                                         | totais       |
| leitura   | nada                                                    | "Matéria lida." |

O estado do votante só mostra o voto do próprio parlamentar. A trilha de
eventos (`/api/sessao/eventovotacao/`) não é pública nem acessível ao
votante. As rodadas (`/api/sessao/rodadavotacao/`) são públicas depois de
encerradas e não trazem votos.

## Auditoria

Cada abertura, voto aceito, alterado ou recusado, bloqueio e reabertura do
registro, encerramento, cancelamento e anulação vira um `EventoVotacao`
que não pode ser alterado nem apagado, com rodada, parlamentar, voto,
usuário, IP, canal (`tablet_api`, `tablet_web`, `mesa_ws`, `mesa_http`,
`api`, `sistema`, `migracao`), `request_id`, `seq`, código da recusa e
hora do servidor. Consulta: admin do Django (Sessão → Eventos de Votação)
ou a API acima, com permissão.

## Dados de ensaio

Depois de testar numa sessão real, um administrador marca as rodadas de
ensaio:

```
manage.py rodadas_votacao --sessao <id>                          # lista
manage.py rodadas_votacao --sessao <id> --marcar-ensaio <rodada_id> ...
manage.py rodadas_votacao --sessao <id> --marcar-ensaio todas
```

Sem `--confirmar`, o comando só mostra o que faria. Com ele, anula (ou
cancela) as rodadas com o motivo "Ensaio" e apaga os votos e o resultado
dos itens, como a anulação pela tela da sessão. A rodada e a trilha ficam.
Para ensaiar sem tocar na sessão real, prefira uma sessão de teste criada
só para isso.
