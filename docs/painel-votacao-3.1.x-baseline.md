# Painel & Votação — 3.1.x behavioral baseline

Testing and validation guide for AI agents reviewing `feat/painel-votacao-v2`.

- **Baseline:** branch `3.1.x` @ `839f24f2` (Release 3.1.165-RC5). All `file:line` refs are against this commit.
- **Scope:** votação nominal, votação simbólica (and secreta, which shares its code), registro de votos (tablet + Mesa), painel eletrônico. Leitura is covered only where it shares state with votação.
- **Transport-agnostic:** v2 replaces polling with Channels/WebSockets + Vue. The invariants below are about *state and outcomes*, not about how the UI learns of them. A reviewer should check that every MUST-PRESERVE item still holds, regardless of transport.

## How to use this guide

Every item has an ID and a tag:

| Tag | Meaning | Reviewer action |
|-----|---------|-----------------|
| **MUST** | Real invariant (business rule, data integrity, security). | A v2 change that breaks it is a regression unless the PR explicitly justifies it. |
| **QUIRK** | Current 3.1.x behavior that is accidental, buggy or inconsistent. | v2 may change it. Flag it only if v2 changes it *silently* or makes it worse. Don't demand that v2 reproduce it. |
| **CONTRACT** | Interface other code or clients depend on (URL names, JSON keys, template context). | If v2 changes it, every caller must be updated. Grep for usages. |

Each MUST lists the anchoring test where one exists. Run those tests on v2 first: `pytest sapl/sessao/tests/test_votacao_nominal.py sapl/painel/tests/tests.py sapl/sessao/tests/test_sessao.py sapl/sessao/tests/test_sessao_view.py`.

> ⚠️ **Branch drift.** `git merge-base 3.1.x feat/painel-votacao-v2` is `ecfd65a8` (#3863). It is 19 commits behind this baseline, and most anchor tests were added after it (#3855, #3879, #3884, #3889, …). At the time of writing, `git diff --stat 3.1.x feat/painel-votacao-v2 -- sapl/sessao/tests sapl/painel/tests` shows v2 with about 700 fewer lines in `test_votacao_nominal.py`, and with `test_sessao_oculta_api.py` and the presence tests in `test_sessao_view.py` missing. Running "the anchor tests on v2" may therefore run far fewer tests than listed here. Either require v2 to merge the current 3.1.x first, or run the 3.1.x test files against the v2 code (`git checkout 3.1.x -- sapl/sessao/tests sapl/painel/tests sapl/api/tests`). Also, a v2 diff taken with three dots (`3.1.x...v2`) shows files as "deleted" relative to the merge-base. Treat those files as deleted *or rewritten* and diff against the current 3.1.x before concluding.
>
> **Update:** v2 merged 3.1.x at `dfd75874` (up to `7bbd6428`), so the merge-base drift is gone. The v2 test files still keep only the tests that apply to v2 code: the 3.1.x tests for the removed legacy nominal screen (`_registrar_url`, `dados_painel`) were not carried over, so the advice to run the 3.1.x test files against v2 still holds. §14 has the v2 diagrams.

---

## 1. Domain model and state fields

### 1.1 Entities

| Model | File | Role |
|-------|------|------|
| `SessaoPlenaria` | `sapl/sessao/models.py:181` | Session. `painel_aberto`, `iniciada`, `finalizada`, `tipo` (Solene check by `tipo.nome == "Solene"`). |
| `ExpedienteMateria` / `OrdemDia` | `models.py:435`, `:594` (both extend `AbstractOrdemDia` `:382`) | An item on the agenda (pauta). One `MateriaLegislativa` placed in one session phase. Holds the voting state. |
| `SessaoPlenariaPresenca` | `models.py:769` | Presence for the **Expediente** phase. `unique_together(sessao_plenaria, parlamentar)`. |
| `PresencaOrdemDia` | `models.py:611` | Presence for the **Ordem do Dia** phase. `unique_together(sessao_plenaria, parlamentar)`. |
| `RegistroVotacao` | `models.py:650` | The final result of a vote: counts + `tipo_resultado_votacao`. Its existence means "voted". |
| `VotoParlamentar` | `models.py:711` | One member's vote in a nominal vote. Exists *before* `RegistroVotacao` (tablet votes), linked to it at close. |
| `RegistroLeitura` | `models.py:1031` | Result of a "Leitura" item (tipo_votacao=4). |
| `TipoResultadoVotacao` | `models.py:631` | Result types (`nome`, `natureza` A/R). Configurable table. |
| `Votante` | `sapl/parlamentares/models.py:620` | Links a `User` to a `Parlamentar` for tablet voting. Permission `parlamentares.can_vote`. |
| `AppConfig.mostrar_voto`, `mostrar_brasao_painel` | `sapl/base/models.py:240-244` | Painel display settings. |
| `Painel`, `Cronometro` | `sapl/painel/models.py` | Effectively unused by the flows below. Cronômetro state lives in the Django session (see P-9). |

Session, agenda and presence. The phase decides which presence model applies (S-2):

```mermaid
classDiagram
    direction LR
    class SessaoPlenaria {
        bool painel_aberto
        bool iniciada
        bool finalizada
        TipoSessaoPlenaria tipo
        Legislatura legislatura
        date data_inicio
    }
    class AbstractOrdemDia {
        <<abstract>>
        int numero_ordem
        int tipo_votacao
        bool votacao_aberta
        bool registro_aberto
        text resultado
        text observacao
    }
    class OrdemDia {
        partial unique votacao_aberta=True
    }
    class ExpedienteMateria {
        partial unique votacao_aberta=True
    }
    class PresencaOrdemDia {
        unique sessao_plenaria + parlamentar
    }
    class SessaoPlenariaPresenca {
        unique sessao_plenaria + parlamentar
    }
    class Parlamentar {
        str nome_parlamentar
        bool ativo
    }
    class MateriaLegislativa
    class Votante
    class User

    AbstractOrdemDia <|-- OrdemDia
    AbstractOrdemDia <|-- ExpedienteMateria
    AbstractOrdemDia "*" --> "1" MateriaLegislativa : materia
    SessaoPlenaria "1" *-- "*" OrdemDia : fase Ordem do Dia
    SessaoPlenaria "1" *-- "*" ExpedienteMateria : fase Expediente
    SessaoPlenaria "1" *-- "*" PresencaOrdemDia : presença da Ordem do Dia
    SessaoPlenaria "1" *-- "*" SessaoPlenariaPresenca : presença do Expediente
    PresencaOrdemDia "*" --> "1" Parlamentar
    SessaoPlenariaPresenca "*" --> "1" Parlamentar
    Votante "*" --> "1" Parlamentar
    Votante "*" --> "1" User
```

Vote records. `PautaItem` stands for either `OrdemDia` or `ExpedienteMateria`: each record has two nullable FKs, `ordem` and `expediente`, and exactly one is set (S-3):

```mermaid
classDiagram
    direction LR
    class PautaItem {
        <<OrdemDia or ExpedienteMateria>>
        int tipo_votacao
        bool votacao_aberta
        bool registro_aberto
        text resultado
    }
    class RegistroVotacao {
        int numero_votos_sim
        int numero_votos_nao
        int numero_abstencoes
        text observacao
        User user
        str ip
        datetime data_hora auto_now
        clean() ordem XOR expediente
    }
    class VotoParlamentar {
        str voto Sim, Não, Abstenção, Não Votou
        User user
        str ip
        datetime data_hora
        unique parlamentar + ordem
        unique parlamentar + expediente
    }
    class RegistroLeitura {
        text observacao
        User user
        str ip
        clean() ordem XOR expediente
    }
    class TipoResultadoVotacao {
        str nome
        char natureza A or R
    }
    class Parlamentar
    class MateriaLegislativa

    RegistroVotacao "*" --> "1" PautaItem : ordem XOR expediente
    RegistroVotacao "*" --> "1" MateriaLegislativa : materia
    RegistroVotacao "*" --> "1" TipoResultadoVotacao
    VotoParlamentar "*" --> "1" PautaItem : ordem XOR expediente, set before close
    VotoParlamentar "*" --> "0..1" RegistroVotacao : votacao, NULL until close
    VotoParlamentar "*" --> "1" Parlamentar
    RegistroLeitura "*" --> "1" PautaItem : ordem XOR expediente
    RegistroLeitura "*" --> "1" MateriaLegislativa : materia
```

### 1.2 State fields on `ExpedienteMateria` / `OrdemDia`

| Field | Values | Meaning |
|-------|--------|---------|
| `tipo_votacao` | `1` Simbólica, `2` Nominal, `3` Secreta, `4` Leitura (`models.py:383`) | How the item is decided. Constants are duplicated as `SIMBOLICA/NOMINAL/SECRETA/LEITURA` in `sessao/views.py:79-82` and `VOTACAO_NOMINAL = 2` in `painel/views.py:31`. |
| `votacao_aberta` | bool | Item is open for voting/reading. |
| `registro_aberto` | bool | ⚠️ **Inverted name.** `True` means **new tablet votes are BLOCKED** (the Mesa is tallying). `False` means tablets may vote. See `painel/views.py:178-189` and the `nominal.html` status banner. |
| `resultado` | text | Denormalized copy of `TipoResultadoVotacao.nome` (or `"Matéria lida"`). `''` means not decided. Used by lists, bloco filters and reports. |

- **S-1 (MUST)** `registro_aberto=True` ⇒ the tablet refuses votes and shows "A Mesa encerrou o recebimento de novos votos…" (`painel/views.py:178-182`, `:296-303`). Tests: `test_votante_view_mostra_erro_explicito_quando_registro_bloqueado`, `test_post_de_voto_bloqueado_nao_persiste`. If v2 renames the field or flips its polarity, every reader must flip too: the painel, the tablet, the nominal screen, the API serializer and the migrations.
- **S-2 (MUST)** The presence model depends on the phase: **OrdemDia → `PresencaOrdemDia`**, **Expediente → `SessaoPlenariaPresenca`**. This applies everywhere: opening, tablet eligibility, nominal tally, simbólica totals and painel list. Mixing them up is a classic regression.
- **S-3 (MUST)** `RegistroVotacao` and `RegistroLeitura` each have exactly one of `ordem` or `expediente` set (`clean()` xor, `models.py:699`, `:1067`). Test: `test_registro_votacao_tem_ordem_xor_expediente`. Note that `clean()` is not called by the views' `.save()`, so the views uphold this by construction.
- **S-4 (MUST)** A pauta item counts as "voted" iff a `RegistroVotacao` exists for it **with `materia_id == item.materia_id`**. The item's matéria can be swapped after a vote, and old registros then don't count (`sessao/views.py:345-356`). The same rule applies to `RegistroLeitura` and `RetiradaPauta`.

### 1.3 Database constraints

- **D-1 (MUST)** Partial unique index `votacao_aberta=True`, **one per table, global across all sessions** (`models.py:441-449`, `:600-608`). So, at the DB level, at most one open `OrdemDia` *and* at most one open `ExpedienteMateria` can exist in the whole tenant at a time. Tests: `test_unique_constraint_impede_duas_ordens_abertas`, plus the migration tests `test_migracao_0072_*` and `test_migracao_cria_ou_aproveita_indices_unicos`.
- **D-2 (MUST)** The DB alone does **not** prevent one open OrdemDia plus one open Expediente. The app rule A-3 enforces "only one open item overall".
- **D-3 (MUST)** `VotoParlamentar` is unique on `(parlamentar, ordem)` where `ordem IS NOT NULL`, and on `(parlamentar, expediente)` where `expediente IS NOT NULL` (`models.py:749-762`). Test: `test_unique_constraint_impede_voto_duplicado`, `test_migracao_0071_*`.
- **D-4 (MUST)** Presence is unique per `(sessao, parlamentar)` for both presence models. Tests: `test_presenca_unica_por_sessao_e_parlamentar`, `test_presenca_sessao_ignora_registro_ja_existente`.
- **D-5 (MUST)** Cascades: deleting a session cascades to items, registros and votes. Tests: `test_delete_sessao_plenaria_cascade_registro_votacao_*`.

---

## 2. State machine of a pauta item

```mermaid
stateDiagram-v2
    state "Não votada<br/>votacao_aberta=F, resultado vazio" as NaoVotada
    state "Aberta" as Aberta {
        state "Recebendo votos<br/>registro_aberto=F" as Recebendo
        state "Bloqueada<br/>registro_aberto=T" as Bloqueada
        [*] --> Recebendo
        Recebendo --> Bloqueada : bloquear-registro-votacao (N-2)
        Bloqueada --> Recebendo : reabrir-votacao (N-3)
    }
    state "Votada<br/>RegistroVotacao existe, resultado=nome<br/>votacao_aberta=F, registro_aberto=F" as Votada
    state "Lida (tipo 4)<br/>RegistroLeitura, resultado='Matéria lida'" as Lida
    state "Retirada<br/>RetiradaPauta" as Retirada

    [*] --> NaoVotada
    NaoVotada --> Aberta : abrir_votacao (A-1..A-7)
    Aberta --> NaoVotada : cancelar-votacao (N-4, V-5)
    Aberta --> NaoVotada : abrir_votacao de outro item (A-3)
    Aberta --> Votada : salvar-votacao (N-5, V-3)
    NaoVotada --> Votada : votação em bloco (B-2, B-3)
    Votada --> NaoVotada : anular_votacao=1 (E-1a, V-6)
    Aberta --> Lida : registrar leitura (L-2)
    Lida --> NaoVotada : retirar_leitura (L-2)
    NaoVotada --> Retirada : RetiradaPauta (C-6)
    Aberta --> Retirada : RetiradaPauta (C-6)

    note right of Aberta
        Global rule (A-3, D-1, D-2): at most one open item
        in the whole tenant. Tablets vote only in
        Recebendo and only when tipo_votacao = 2 (T-6).
    end note
```

Transition table (OrdemDia; Expediente is symmetric unless noted):

| From | Action | Endpoint (URL name) | To |
|------|--------|---------------------|----|
| não votada | Abrir Votação | `sapl.sessao:abrir_votacao` `GET ?tipo_materia=ordem\|expediente` | aberta/recebendo |
| aberta/recebendo | Bloquear Novos Votos | `votacaonominal[exp]` POST `bloquear-registro-votacao` | aberta/bloqueada |
| aberta/bloqueada | Reabrir para Novos Votos | `votacaonominal[exp]` POST `reabrir-votacao` | aberta/recebendo |
| aberta (nominal) | Cancelar Votação | `votacaonominal[exp]` POST `cancelar-votacao` | não votada (votes deleted) |
| aberta (simb/sec) | Cancelar Votação | `votacaosimbolica[exp]` / `votacaosecreta[exp]` POST `cancelar-votacao` | não votada (`votacao_aberta=F` only) |
| aberta (nominal) | Encerrar Votação | `votacaonominal[exp]` POST `salvar-votacao` | votada |
| aberta (simb/sec) | Salvar | `votacaosimbolica[exp]` / `votacaosecreta[exp]` POST | votada |
| votada (nominal) | Anular | `votacaonominaledit` / `votacaonominalexpedit` POST `anular_votacao=1` | não votada |
| votada (simb/sec) | Anular | `votacaosimbolicaedit` / `votacaosecretaedit` / `…expedit` POST `anular_votacao=1` | não votada |
| several não votadas | Votação em bloco | `votacaoblocosimb` / `votacaobloconom` | votada (each) |
| aberta (tipo 4) | Registrar leitura | `leituraod` / `leituraexp` | lida |
| lida | Retirar leitura | `retirar_leitura` | não lida |

---

## 3. Abrir votação — `abrir_votacao` (`sessao/views.py:193`)

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador (Mesa)
    participant V as abrir_votacao
    participant DB as PostgreSQL
    Op->>V: GET /sessao/{oid}/{spk}/abrir-votacao?tipo_materia=ordem|expediente
    V->>DB: SELECT item (no lock)
    rect rgb(235, 242, 255)
        Note over V,DB: transaction.atomic()
        V->>DB: SELECT SessaoPlenaria FOR UPDATE (lock per session)
        V->>DB: item.refresh_from_db() -> ja_aberta
        V->>DB: presence rows exist for the phase? (A-1)
        alt no presence
            V-->>Op: message "Votação não pode ser aberta sem presenças"
        else has presence
            opt not ja_aberta (A-4 idempotency)
                V->>DB: every open OrdemDia/Expediente in ALL sessions<br/>save(votacao_aberta=F, registro_aberto=F) (A-3, audited)
            end
            V->>DB: session iniciada and not finalizada? (A-2)
            alt not started or finished
                Note over V,DB: QUIRK A-Q3: other items were already closed
                V-->>Op: message "Não é possível abrir matérias..."
            else ok
                V->>DB: item.votacao_aberta=T, registro_aberto=F if fresh (A-7)
                V->>DB: sessao.painel_aberto=T (A-6)
            end
        end
    end
    alt IntegrityError (partial unique index, concurrent open in another session)
        V-->>Op: redirect to list + "Outra votação foi aberta simultaneamente" (A-5)
    else opened
        V-->>Op: redirect to registration screen for tipo_votacao (A-8)<br/>+ "fechou outras" messages after commit (A-9)
    else refused
        V-->>Op: redirect to list ?page=..#id{materia}
    end
```

- **A-1 (MUST)** It is refused (with a message, no state change) when the phase has **no presence rows** (`verifica_presenca`, `:117`). Message: "Votação não pode ser aberta sem presenças", or "Leitura não pode ser feita sem presenças" for tipo 4.
- **A-2 (MUST)** It is refused when the session is `not iniciada` or is `finalizada` (`verifica_sessao_iniciada`, `:172`).
- **A-3 (MUST)** Opening item X **closes every other open item in every session** (`verifica_votacoes_abertas`, `:134`). It sets `votacao_aberta=False, registro_aberto=False` on those items via `save(update_fields=[...])`, so the AuditLog signals fire, and it tells the user which sessions were affected. Tests: `test_abrir_votacao_avisa_que_fechou_as_outras`, `test_abrir_votacao_audita_fechamento_das_outras`, `test_abrir_outra_votacao_zera_bloqueio_da_anterior`.
- **A-4 (MUST)** It is **idempotent** when X is already open: other items are not re-closed, the "already open" message is not shown, and `registro_aberto` is preserved (`:228-240`). Test: `test_abrir_votacao_ja_aberta_e_idempotente`.
- **A-5 (MUST)** Concurrency: the operation runs in `transaction.atomic()` with `select_for_update()` on the `SessaoPlenaria` row, plus `refresh_from_db()` of the item under the lock. A concurrent open in **another** session hits D-1 and becomes an `IntegrityError`, which is reported as "Outra votação foi aberta simultaneamente. Tente novamente." and is **not a 500**. Test: `test_abrir_votacao_concorrente_mostra_erro_em_vez_de_500`.
- **A-6 (MUST)** On success it sets `sessao.painel_aberto = True` (`:241-243`).
- **A-7 (MUST)** On a fresh open it resets `registro_aberto = False`, so the new item starts receiving votes.
- **A-8 (CONTRACT)** On success it redirects straight to the registration screen for the item's `tipo_votacao`: ordem → `votacaosimbolica|votacaonominal|votacaosecreta|leituraod`; expediente → `…exp` / `leituraexp`, preserving `?page=` (`:258-276`). On failure it redirects to `ordemdia_list|expedientemateria_list` with `?page=…#id<materia_id>`.
- **A-9 (MUST)** Session messages (`messages.add_message`) are emitted **after** the commit. If the transaction rolls back, the user is not told that items were closed (`:244-245`).
- **A-10 (MUST)** The API cannot open or block votes: `OrdemDiaSerializer` and `ExpedienteMateriaSerializer` declare `read_only_fields = ('votacao_aberta', 'registro_aberto')` (`sapl/api/serializers.py:380-399`). Test: `test_api_nao_permite_abrir_votacao_via_patch`. Any new v2 write path (WebSocket consumer, new REST action) must also go through the A-1…A-7 checks.

QUIRKs:
- **A-Q1** It is a state change over **GET**. CSRF does not protect it, and link prefetchers can trigger it.
- **A-Q2** `@permission_required('sessao.change_expedientemateria', 'sessao.change_ordemdia')`: the second positional argument is `login_url`, **not** a second permission. Only `change_expedientemateria` is checked. The same applies to `retirar_leitura` (`:5380`).
- **A-Q3** The order of the `and` chain means `verifica_votacoes_abertas` runs **before** `verifica_sessao_iniciada`. Opening an item in a session that is not started or is finished still **closes open items in other sessions**, then fails. Nothing rolls this back, because no exception is raised.
- **A-Q4** `model.objects.get(id=pk)` is not filtered by `spk`. Item pk and session pk are not cross-checked.

---

## 4. Registro de votos pelo tablet (Votante) — `sapl/painel/views.py`

Endpoints: `sapl.painel:voto_individual` (`/voto-individual/`, GET page + POST vote), `sapl.painel:voto_individual_status` (`/voto-individual/status`, JSON poll).

```mermaid
sequenceDiagram
    autonumber
    actor P as Parlamentar (tablet)
    participant T as votante_view / votante_status
    participant DB as PostgreSQL
    P->>T: GET /voto-individual/
    T->>DB: Votante for request.user? (else 403, T-1)
    T->>DB: sessions with an open item (all sessions)
    alt more than one open item (T-3)
        T-->>P: error_message "Existe mais de uma votação aberta..."
    else none (T-4)
        T-->>P: error_message "Não há nenhuma sessão com matéria aberta."
    else exactly one, OrdemDia before Expediente (T-5)
        T->>DB: registro_aberto? tipo_votacao? presence in phase model?
        alt blocked, not nominal, or not present (T-6, T-7)
            T-->>P: error_message (registro / tipo / presença)
        else can vote
            T->>DB: VotoParlamentar for (item, parlamentar)
            T-->>P: page with matéria + current vote<br/>"Aguardando seu voto." or "Voto registrado..." (T-8)
        end
    end
    P->>T: POST voto=Sim|Não|Abstenção
    alt invalid value (T-9)
        T-->>P: redirect + "Voto inválido."
    else valid
        rect rgb(235, 242, 255)
            Note over T,DB: transaction.atomic()
            T->>DB: SELECT item FOR UPDATE
            T->>DB: re-check presence, votacao_aberta, not registro_aberto,<br/>tipo_votacao=2, no RegistroVotacao (T-10)
            alt any check fails
                T-->>P: redirect + "A votação não está mais disponível para novos votos."
            else ok
                T->>DB: get_or_create VotoParlamentar(parlamentar, item) FOR UPDATE
                T->>DB: save voto, user, ip (T-11, T-12)
                T-->>P: redirect to /voto-individual/ (PRG, T-14)
            end
        end
    end
    loop every 5 s
        P->>T: GET /voto-individual/status
        T-->>P: {materia_id, error_message, status_message, voto_parlamentar} (T-15)
        opt any field changed
            P->>P: full page reload (T-16)
        end
    end
```

### 4.1 Access

- **T-1 (MUST)** It requires login **and** `parlamentares.can_vote` (`raise_exception=True` → 403), **and** a `Votante` row for `request.user`, else `PermissionDenied` (`:228-233`). It does **not** require painel module permission. Test: `test_votante_status_reflete_estado_e_nao_exige_permissao_do_painel`.
- **T-2 (MUST)** Both endpoints are `@never_cache`. Test: `test_votante_view_envia_headers_never_cache`.

### 4.2 Resolution of "what can I vote on" (`can_vote` → `votacao_aberta` → `sessao_votacao` → `votacao`)

The checks run in order, and the first failing one sets `error_message`:

1. **T-3 (MUST)** It looks across **all sessions** for sessions with an open item. If **more than one** session has an open item, it errors: "Existe mais de uma votações aberta…". If one session has **more than one** open item (one ordem + one expediente), it errors: "Existe mais de uma votação aberta na Sessão…". The message goes into `error_message` and **not** into `messages`, so polling does not pile up messages. Test: `test_votante_status_com_duas_votacoes_abertas_nao_acumula_mensagens`.
2. **T-4 (MUST)** No open item at all → "Não há nenhuma sessão com matéria aberta."
3. **T-5 (MUST)** The open item is chosen with **OrdemDia taking priority over Expediente** (`get_materia_aberta` / `get_materia_expediente_aberta`, `.last()`).
4. **T-6 (MUST)** `registro_aberto=True` → error 'registro' (blocked). `tipo_votacao != 2` → error 'tipo' ("Esta matéria não é votada individualmente pelos tablets…"). Tablets only vote on **nominal** items.
5. **T-7 (MUST)** The parlamentar must be in the phase's presence model (S-2), otherwise: "Você não está presente na Ordem do Dia/Expediente em votação."
6. **T-8 (MUST)** If a `VotoParlamentar` already exists for (item, parlamentar), the page shows that vote and the status "Voto registrado. Aguardando o encerramento da votação pela Mesa.". Otherwise it shows "Aguardando seu voto.". The lookup is scoped to the **current item** (ordem or expediente FK). Test: `test_propria_tela_nao_mostra_voto_de_outra_materia`.

### 4.3 POST a vote (`votante_view`, `:266-332`)

- **T-9 (MUST)** Only the values `Sim`, `Não` and `Abstenção` are accepted. Anything else → "Voto inválido.", nothing is persisted. Test: `test_post_rejeita_valor_de_voto_invalido`. (`Não Votou` is **not** a valid tablet vote.)
- **T-10 (MUST)** Inside `transaction.atomic()` with `select_for_update()` on the item row, all of the following are **re-checked under the lock**: presence, `votacao_aberta`, `not registro_aberto`, `tipo_votacao == NOMINAL`, and **no `RegistroVotacao` yet**. If any fails → "A votação não está mais disponível para novos votos." and nothing is written.
- **T-11 (MUST)** The member **may change their vote** while the item is open and receiving. This is an upsert (`get_or_create` + update `voto`, `ip`, `user`). There is only one row per member per item (D-3).
- **T-12 (MUST)** `voto.ip = get_client_ip(request)` and `voto.user = request.user` are recorded for audit.
- **T-13 (MUST)** An `IntegrityError` becomes the message "Não foi possível registrar o voto. Tente novamente.", not a 500.
- **T-14 (CONTRACT)** The response is always PRG: a redirect to `sapl.painel:voto_individual`.

### 4.4 Status poll JSON (`votante_status`, `:244-260`)

- **T-15 (CONTRACT)** `{"materia_id": <MateriaLegislativa.id | null>, "error_message": str|null, "status_message": str|null, "voto_parlamentar": "Sim"|"Não"|"Abstenção"|null}`. ⚠️ `materia_id` is the **MateriaLegislativa** id, not the OrdemDia/Expediente id. The client reloads when any of the four fields changes (`voto_individual.html:204-251`, poll every 5 s, and it reloads on non-JSON/redirect/non-2xx).
- **T-16 (MUST)** The tablet must recover on its own when the state changes: when an item is opened, closed, blocked or unblocked, and when the session expires. In 3.1.x this works by polling + reload. In v2 it must happen via push or an equivalent mechanism.

QUIRKs:
- **T-Q1** The tablet presence check does **not** filter `parlamentar.ativo`. An inactive but present member can vote, and the vote is silently discarded at close (N-5f).
- **T-Q2** `Votante.objects.get(user=…)` raises `MultipleObjectsReturned` → 500 if a user has two `Votante` rows. There is no uniqueness constraint.
- **T-Q3** Keyboard shortcuts S/N/A submit votes, and V targets a non-existent `#voltar` button.

---

## 5. Votação nominal — Mesa screen (`VotacaoNominalAbstract`, `sessao/views.py:3052`)

URLs: `votacaonominal` (`/sessao/<pk>/matordemdia/votnom/<oid>/<mid>`) and `votacaonominalexp` (`/sessao/<pk>/matexp/votnom/<oid>/<mid>`). Template `sessao/votacao/nominal.html`. Access: `SessaoPermissionMixin` = module perms on `sessao`.

The sequence below runs the Mesa screen against a tablet voting at the same moment (K-3, K-4):

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador (Mesa)
    participant N as VotacaoNominalAbstract
    participant DB as PostgreSQL
    actor P as Parlamentar (tablet)
    participant T as votante_view
    Op->>N: GET votacaonominal (no side effects, N-1)
    N-->>Op: present+ativo members, selects disabled where a vote exists
    loop every 3 s
        Op->>N: GET ?status=1
        N-->>Op: {votacao_aberta, registro_aberto, ja_registrada, votos} unmasked (N-1c)
    end
    P->>T: POST voto=Sim (member shown as "Não" in an unlocked select)
    T->>DB: lock item, re-check, save VotoParlamentar=Sim
    opt Mesa blocks first
        Op->>N: POST bloquear-registro-votacao
        N->>DB: lock item, registro_aberto=T (N-2)
    end
    Op->>N: POST salvar-votacao (resultado + voto_parlamentar list)
    N->>N: validate resultado and "voto:parlamentar_id" format (N-5a, N-5b)
    rect rgb(235, 242, 255)
        Note over N,DB: transaction.atomic()
        N->>DB: SELECT item FOR UPDATE
        N->>DB: still votacao_aberta and no RegistroVotacao? (N-5c)
        alt already closed by another request
            N-->>Op: "A votação já foi encerrada por outra operação."
        else ok
            loop each submitted vote except "Não Votou" (N-5d)
                N->>DB: get_or_create VotoParlamentar FOR UPDATE
                alt existing value differs (tablet wins, N-5e)
                    N->>N: keep stored value, collect name for warning
                else created
                    N->>DB: save with operator user/ip
                end
            end
            N->>DB: count Sim/Não/Abstenção over present+ativo only (N-5f)
            alt total is 0 (N-5g)
                N-->>Op: "Não é possível finalizar a votação sem nenhum voto"
            else
                N->>DB: create RegistroVotacao with server counts (N-5h)
                N->>DB: link votes, create "Não Votou" for silent members (N-5i, per-row save, N-5j)
                N->>DB: item.resultado=nome, votacao_aberta=F, registro_aberto=F (N-5k)
                N->>DB: delete votes with votacao IS NULL (N-5l)
            end
        end
    end
    N-->>Op: redirect to list + warning "voto(s) de X já haviam sido registrados"
    P->>T: late POST voto
    T->>DB: lock item, re-check sees RegistroVotacao
    T-->>P: "A votação não está mais disponível para novos votos." (K-4)
```

### 5.1 GET

- **N-1 (MUST)** GET has **no side effects**: it doesn't touch `registro_aberto` or any other state (`_get_materia_votacao` docstring, `:3060`). Test: `test_get_registrar_votacao_nao_bloqueia_novos_votos`. (Before #3855, GET used to block votes. Don't let v2 reintroduce that.)
- **N-1a (MUST)** If a `RegistroVotacao` exists → message "Esta matéria já foi votada!" + redirect to the list. If `votacao_aberta=False` → message "A votação para esta matéria encontra-se fechada!" + redirect to the list.
- **N-1b (MUST)** The rows shown are present members (phase presence model, S-2) **with `parlamentar.ativo=True`**. `total` is the count of those. Members who already voted have their `<select>` **disabled** and pre-selected, with the badge "Já votado (tablet)". When `total == 0` → "Não existe nenhum parlamentar presente…" and no form.
- **N-1c (CONTRACT)** `?status=1` returns JSON `{"votacao_aberta": bool, "registro_aberto": bool, "ja_registrada": bool, "votos": {"<parlamentar_id>": "<voto>"}}` (`_status_json`, `:3169`). It is **not masked by `mostrar_voto`**, because this is the Mesa's own screen. It has no messages and no redirect, even after closing. The client polls every 3 s, and on each poll it updates and disables each select that has a vote. Tests: `test_status_da_votacao_reflete_troca_de_voto_do_parlamentar`, `test_status_da_votacao_nao_depende_de_mostrar_voto`, `test_status_da_votacao_nao_redireciona_apos_encerrar_votacao`.
- **N-1d (MUST)** The live tally on screen (Sim / Não / Abstenções / "Ainda não votaram") reflects the current selects, including tablet votes that arrive later.

### 5.2 POST actions (dispatched by the submit button name)

All actions first go through `_get_materia_votacao`: if the item is already voted or closed, they redirect without acting.

- **N-2 `bloquear-registro-votacao` (MUST)** Under the row lock, it sets `registro_aberto=True` (`update_fields`) and redirects to the same screen. Existing votes are untouched. Test: `test_bloquear_e_reabrir_votacao_nao_mexe_em_votos_existentes`.
- **N-3 `reabrir-votacao` (MUST)** Under the row lock, it sets `registro_aberto=False` and redirects to the same screen. Existing votes are untouched (same test).
- **N-4 `cancelar-votacao` (MUST)** Under the row lock, it calls `fechar_votacao_materia` (`:3036`): it **deletes all `RegistroVotacao` and all `VotoParlamentar`** for the item, clears `resultado`, and sets `votacao_aberta=False, registro_aberto=False`. Then it redirects to the list. The item returns to "não votada" with a clean slate.
- **N-5 `salvar-votacao` = Encerrar Votação (MUST)**
  - a. `resultado_votacao` (`VotacaoNominalForm`, a ModelChoice of `TipoResultadoVotacao`) is required. Without it → "Não é possível finalizar a votação sem nenhum resultado da votação".
  - b. Each `voto_parlamentar` value must parse as `"<voto>:<parlamentar_id>"` with voto ∈ {`Sim`, `Não`, `Abstenção`, `Não Votou`}. Otherwise → "Formato de voto inválido." / "Voto inválido." and nothing is written.
  - c. Under the row lock, it **re-checks** `votacao_aberta` and that no `RegistroVotacao` exists. If a check fails → "A votação já foi encerrada por outra operação." and it redirects to the list (protects against double close).
  - d. **`Não Votou` from the form is not persisted** before the tally (`:3274-3285`). Test: `test_salvar_votacao_sem_votos_nao_trava_selects_para_nova_tentativa`.
  - e. **The tablet vote wins.** For an existing `VotoParlamentar` whose value differs from the form's value, the stored value is **kept** and the member's name is collected into a WARNING: "O(s) voto(s) de X já haviam sido registrados e não foram sobrescritos." New votes from the form are created with the operator's `user`/`ip`. Tests: `test_salvar_votacao_nao_sobrescreve_voto_ja_registrado`, `test_salvar_votacao_avisa_quando_voto_do_tablet_diverge_do_formulario`, `test_voto_do_vereador_prevalece_sobre_lote_do_operador`.
  - f. **Counts are computed server-side** from the stored `VotoParlamentar` rows, restricted to the **present + ativo** members (`votos_atuais`, `:3300-3305`). They are never taken from the client. Votes from members who are inactive or no longer present are excluded. Tests: `test_salvar_votacao_ignora_parlamentar_inativo_presente`, `test_salvar_votacao_ignora_voto_de_quem_teve_presenca_removida`.
  - g. If Sim + Não + Abstenção == 0 → "Não é possível finalizar a votação sem nenhum voto". Nothing is persisted, and the selects remain editable.
  - h. It creates `RegistroVotacao(numero_votos_sim, numero_votos_nao, numero_abstencoes, observacao, user, ip, materia_id=item.materia_id, tipo_resultado_votacao, ordem|expediente)`.
  - i. It links every counted vote with `voto.votacao = registro` and creates a `VotoParlamentar(voto='Não Votou', votacao=registro)` for **every present + ativo member without a vote**. Test: `test_salvar_votacao_registra_nao_votou_para_presentes_sem_voto`.
  - j. **Audit:** it uses per-row `save()`/`create()` and not `update()`/`bulk_create()`, so the AuditLog signals fire for every vote. Test: `test_salvar_votacao_registra_votos_no_auditlog`.
  - k. It sets `item.resultado = tipo.nome`, `votacao_aberta=False` and `registro_aberto=False`.
  - l. It deletes the remaining `VotoParlamentar` rows of the item with `votacao IS NULL` (orphans from members whose presence was removed or who are inactive).
  - m. Steps c–l run in a single transaction.
- **N-6 (MUST)** A POST with no recognized action redirects back to the registration screen (GET). Test: `test_post_sem_acao_reconhecida_redireciona_para_registro`.
- **N-7 (CONTRACT)** The "Registrar Votação" button in the list is a GET form to the registration URL. Test: `test_botao_registrar_votacao_nominal_usa_get`.

### 5.3 Edit / anular (`VotacaoNominalEditAbstract`, `:3434`)

URLs: `votacaonominaledit` and `votacaonominalexpedit`. Template `nominal_edit.html`.

- **E-1 (MUST)** GET → 404 if there is no `RegistroVotacao`. It shows every `VotoParlamentar` linked to the registro, plus a recount of Sim / Não / Abstenção / Não Votou from those rows, the result and the observação (read-only).
- **E-1a (MUST)** POST with `anular_votacao=1` → `fechar_votacao_materia`: it deletes the registro and all votes, and the item returns to "não votada" (closed, not reopened). POST with `anular_votacao=0` → no-op redirect.
- **E-Q1 (QUIRK)** The observação textarea is disabled by JS, so it cannot actually be edited. "Salvar" without anular does nothing.
- **E-Q2 (QUIRK)** The template checks for `v.voto == '-1'` ("Voto não registrado"), a legacy value that is no longer written.

---

## 6. Votação simbólica / secreta (single item)

Views: `VotacaoView` (ordem, `:2886`) and `VotacaoExpedienteView` (expediente, `:3715`). Template `votacao.html`. The title is chosen by substring `"votsimb"` / `"votsec"` in the URL (QUIRK). Secreta shares the code completely: only counts are recorded and **no `VotoParlamentar` is created**.

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador (Mesa)
    participant S as VotacaoView / VotacaoExpedienteView
    participant DB as PostgreSQL
    Op->>S: GET votacaosimbolica / votacaosecreta
    S->>DB: presence rows of the phase, count ativo
    S-->>Op: form with Total presentes and Total votantes
    alt POST cancelar-votacao
        Op->>S: POST cancelar-votacao
        S->>DB: item.votacao_aberta=F only (V-5)
        S-->>Op: redirect to list
    else POST salvar
        Op->>S: POST votos_sim, votos_nao, abstencoes, voto_presidente, resultado_votacao
        Note over S,DB: QUIRK V-Q1: no transaction, no lock,<br/>no votacao_aberta or existing-registro check
        S->>S: votantes = present ativo, minus 1 if voto_presidente=0 (V-2)
        alt sim + não + abstenções != votantes
            S-->>Op: "O total de votos não corresponde com a quantidade de votantes!"
        else totals match
            S->>DB: create RegistroVotacao(counts, materia=mid, item=oid, user, ip) (V-3)
            S->>DB: item.resultado=nome, votacao_aberta=F
            S-->>Op: redirect to list ..#id{mid}
        end
    end
```

- **V-1 (MUST)** Inputs: `votos_sim`, `votos_nao`, `abstencoes` (integers, required), `voto_presidente` (0/1: "A totalização inclui o voto do Presidente?", default **Não**), `resultado_votacao` (TipoResultadoVotacao id) and `observacao`.
- **V-2 (MUST)** Totals rule: `total_votantes` = count of present (phase model, S-2) members with `ativo=True`. If `voto_presidente == 0`, then `total_votantes -= 1`. It **requires** `sim + não + abstenções == total_votantes`, otherwise → "O total de votos não corresponde com a quantidade de votantes!" and nothing is persisted. The screen shows both "Total presentes" (all presence rows) and "Total votantes" (ativo only), each "(com presidente)".
- **V-3 (MUST)** On success it creates `RegistroVotacao(counts, observacao, materia_id=<mid from URL>, ordem|expediente=<oid>, tipo_resultado_votacao, user, ip)`, then sets `item.resultado = tipo.nome` and `votacao_aberta=False`. It redirects to the list `#id<mid>`.
- **V-4 (MUST)** Tablets never take part in simbólica/secreta (T-6). The painel shows totals but no per-member votes (P-6).
- **V-5 `cancelar-votacao` (MUST)** It sets `votacao_aberta=False` and nothing else.
- **V-6 Edit / anular** (`VotacaoEditView` `:2814`, `VotacaoExpedienteEditView` `:3867`; URLs `votacaosimbolicaedit`, `votacaosecretaedit`, `votacaosimbolicaexpedit`, `votacaosecretaexpedit`): GET shows the result and observação (read-only). POST with `anular_votacao=1` deletes **all** `RegistroVotacao` of the item (filtered by `ordem_id`/`expediente_id` only), clears `resultado` and sets `votacao_aberta=False`.

QUIRKs (v2 may fix these; a fix should come with tests):
- **V-Q1** There is no `transaction.atomic`, no row lock, no check that the item is still `votacao_aberta`, and no check that a `RegistroVotacao` doesn't already exist. A double submit or two operators can create **duplicate `RegistroVotacao`** rows. Readers use `.last()`.
- **V-Q2** `votacao.html` does not post the hidden `total_presentes`/`total_votantes`, so `VotacaoForm.clean()` (`forms.py:482`) skips its total check. Only the view's own check (V-2) runs.
- **V-Q3** Cancel and anular don't reset `registro_aberto` (harmless for simbólica, but inconsistent with nominal).
- **V-Q4** `materia_id` comes from the URL `mid` and is not cross-checked against `item.materia_id`.
- **V-Q5** A broad `except Exception` around `save()` turns errors into `form_invalid`.
- **V-Q6** The edit GET crashes (500) if there is no `RegistroVotacao` (`votacao.observacao` on `None`).

---

## 7. Votação em bloco

List screens: `votacao_bloco_ordemdia` and `votacao_bloco_expediente` (`VotacaoEmBlocoExpediente` `:4726`, template `votacao_bloco.html`). Action screens: `votacaoblocosimb` (`:4764`) and `votacaobloconom` (`:4996`).

- **B-1 (MUST)** The candidates are items of the session with `resultado=''` and no `RetiradaPauta`. Only tipo 1 (simbólica) and tipo 2 (nominal) are listed. A radio button toggles between them, and the matching checkboxes are named `marcadas_1` / `marcadas_2`. The list requires the session to be iniciada and not finalizada (A-2).
- **B-2 Simbólica em bloco (MUST)** The same totals rule as V-2 is applied once to the whole batch (here via `VotacaoForm.clean()` with hidden `total_presentes`/`total_votantes`). It creates **one `RegistroVotacao` per selected item**, all with the same counts, result and observação, then sets `resultado` and `votacao_aberta=False` on each. Cancel sets `votacao_aberta=False` on each.
- **B-3 Nominal em bloco (MUST)** Members are listed with votes pre-filled from the **first** selected item's `VotoParlamentar`. On save, for each item, it deletes any existing `RegistroVotacao`, creates a new one, and upserts a `VotoParlamentar` for every submitted `voto:parlamentar_id` pair, including `Não Votou`. Then it sets `resultado` and `votacao_aberta=False`. Cancel → `fechar_votacao_materia` on each.

QUIRKs (bloco is much weaker than the single-item flows):
- **B-Q1** Items don't need to be open (`votacao_aberta`). The POST doesn't re-check that the session is iniciada. There is no transaction and no lock.
- **B-Q2** Nominal-bloco counts come from **client-side hidden fields** computed by JS (`votos_sim`, `votos_nao`, `abstencoes`, `nao_votou`) and are not recomputed on the server. The only server check is "not all `Não Votou`".
- **B-Q3** Nominal bloco **overwrites** existing tablet votes. This is the opposite of N-5e.
- **B-Q4** The orphan cleanup (`votacao__isnull=True`) sits **after** the loop and uses only the **last** `ordem_id`/`expediente_id` (`:5116-5118`, `:5162-5164`).
- **B-Q5** Presence counting doesn't filter `ativo` in nominal bloco, but does in simbólica bloco.
- **B-Q6** The `if not 'context' in locals()` pattern is a no-op.

---

## 8. Leitura (tipo 4) — only where it interacts

- **L-1 (MUST)** Opening a leitura item uses the same `abrir_votacao` (A-1…A-9), with leitura-specific messages.
- **L-2 (MUST)** Registering it (`AbstractLeituraView.form_valid`, `:5332`) sets `resultado="Matéria lida"` and `votacao_aberta=False`, and saves a `RegistroLeitura`. `retirar_leitura` deletes the `RegistroLeitura`, clears `resultado` and sets `votacao_aberta=False`.
- **L-3 (MUST)** The painel treats leitura differently (P-5, P-7).
- **L-Q1 (QUIRK, security)** `AbstractLeituraView` (`ExpedienteLeituraView` / `OrdemDiaLeituraView`) is a plain `FormView` with **no permission mixin or decorator**, and `urls.py:216-219` doesn't wrap it. In 3.1.x, any user, possibly an anonymous one, can POST a leitura. That POST writes `RegistroLeitura`, `resultado` and `votacao_aberta=False` on any item. v2 should close this gap rather than copy it.

---

## 9. Painel eletrônico (telão)

Views: `painel_view` (`sapl.painel:painel_principal`, `/painel-principal/<pk>`) renders `painel/index.html`. `get_dados_painel` (`sapl.painel:dados_painel`, `/painel/<pk>/dados`) is the JSON source, polled every 500 ms (2 s on localhost). The operator console is `PainelView` (`sapl.sessao:painel`, `/sessao/<pk>/painel`, template `sessao/painel.html`). The controls are `switch_painel` (POST) and `verifica_painel` (GET).

```mermaid
sequenceDiagram
    autonumber
    participant Tel as Telão (painel/index.html)
    participant D as get_dados_painel
    participant DB as PostgreSQL
    loop every 500 ms, next poll scheduled after completion (P-11)
        Tel->>D: GET /painel/{pk}/dados
        D->>DB: session, CasaLegislativa, AppConfig
        alt open OrdemDia in session
            D->>D: item = open OrdemDia (P-2.1)
        else open Expediente in session
            D->>D: item = open Expediente (P-2.2)
        else any RegistroVotacao or RegistroLeitura
            D->>D: item = latest data_hora of the four sources (P-2.3)
        else nothing
            D-->>Tel: base keys + "Nenhuma matéria disponivel para votação." (P-2.4)
        end
        D->>DB: presence of item phase, keep ativo with mandato in legislatura (P-3)
        alt no RegistroVotacao yet
            alt nominal
                D->>DB: VotoParlamentar by item FK
                D->>D: voto = real value if mostrar_voto else "Voto Informado" (P-5, P-6b)
            else leitura
                D->>D: registro=true, "Matéria lida." (P-5)
            end
        else RegistroVotacao exists
            D->>D: counts and result from registro (P-6)
            opt nominal
                D->>DB: VotoParlamentar by votacao FK, always unmasked
            end
        end
        D-->>Tel: JSON contract (§9.5)
        Tel->>Tel: render: closed banner, solene, finalizada,<br/>"Não votou" only if registro (P-7, P-8)
    end
```

### 9.1 Access

- **P-1 (MUST)** Every painel endpoint requires `has_module_perms('painel')` (`check_permission`, `painel/views.py:39`). A Votante-only account doesn't pass. Whether anonymous users pass depends on the deployment's rules and backend setup: `group_painel` lists the painel models with `__perms_publicas__`, and `PainelView.get` has an explicit `is_anonymous` branch that renders the telão. This guide doesn't settle the question. Assume the telão **may be public**, which makes P-6a/P-6b security-relevant. `dados_painel` and `painel_principal` are `@never_cache`. Test: `test_get_dados_painel_nao_usa_etag_incompleto` (no stale ETag/304).

### 9.2 Which matéria the painel shows (`get_dados_painel`, `:569`)

- **P-2 (MUST)** Priority order:
  1. the open **OrdemDia** of the session;
  2. else the open **Expediente** of the session;
  3. else the item with the most recent `data_hora` across the four sources `RegistroVotacao(ordem)`, `RegistroVotacao(expediente)`, `RegistroLeitura(ordem)`, `RegistroLeitura(expediente)` of this session;
  4. else "Nenhuma matéria disponivel para votação." with no matéria keys.

  Note that `RegistroVotacao.data_hora` is `auto_now`, so editing a registro bumps it.

### 9.3 Presence list on the painel (`get_presentes`, `:382`)

- **P-3 (MUST)** Members are taken from the phase presence model of the displayed item (S-2). With no item, `SessaoPlenariaPresenca` is used. A member is listed only if `parlamentar.ativo` **and** has a `Mandato` in `sessao.legislatura`. Others are excluded **and decrement `num_presentes`**. The list is sorted by `nome`. `partido` comes from `filiacao_data` at the session date, else `'Sem Registro'`.
- **P-4 (MUST)** Oradores come from `OradorExpediente` of the session, ordered by `numero_ordem`.

### 9.4 Votes on the painel (`get_votos`, `:469`)

- **P-5 (MUST)** Before any registro exists (open item):
  - counts are 0;
  - `registro: null`;
  - `tipo_resultado: "Ainda não foi votada."`.
  - For **nominal only**, each present member gets `voto`:
    - the real value if `AppConfig.mostrar_voto` is on;
    - else the literal `"Voto Informado"`;
    - `''` if not voted yet.
  - Leitura → `registro: true`, `tipo_resultado: "Matéria lida."`, counts 0, no per-member votes. Test: `test_dados_painel_leitura_nao_tem_voto_individual`.
- **P-6 (MUST)** After a `RegistroVotacao` exists:
  - counts come from the registro, and `total_votos = sim + não + abstenções`;
  - `tipo_resultado = registro.tipo_resultado_votacao.nome`;
  - `registro: true`.
  - For nominal, the per-member votes are taken from `VotoParlamentar(votacao=registro)` and are **always unmasked** (`mostrar_voto` no longer applies). Present members without a vote row get `null`, and the client renders that as "Não votou". Test: `test_painel_exibe_nao_votou_para_parlamentar_sem_voto`.
  - Simbólica/secreta show totals only.
- **P-6a (MUST, secrecy)** For **secreta**, no per-member vote is ever exposed, because none is stored. Any new v2 channel must not leak tablet or nominal data for non-nominal items.
- **P-6b (MUST, secrecy)** While a nominal vote is open and `mostrar_voto=False`, the public painel must not reveal any member's choice. Only "has voted" (`"Voto Informado"`, shown yellow) is revealed. Any v2 push payload to the telão must apply the same mask **server-side**, not hide it in the client.
- **P-7 (MUST)** "Não votou" is shown only when the item is nominal **and registered**. While the item is open, an empty vote means "ainda não votou" and is shown blank (`index.html:513-519`, `show_voto(parlamentar, !!data['registro'])`). Non-nominal items show no per-member column at all, and neither does the no-matéria case, where the `tipo_votacao` key is absent. Test: `test_dados_painel_sem_materia_nao_envia_tipo_votacao`.

### 9.5 `dados_painel` JSON contract (CONTRACT)

Always present:
`sessao_plenaria` (str), `sessao_plenaria_data` (`dd/mm/YYYY`), `sessao_plenaria_hora_inicio`, `sessao_solene` (bool, `tipo.nome == "Solene"`), `sessao_finalizada`, `tema_solene`, `cronometro_aparte|discurso|ordem|consideracoes` (`'start'|'stop'|'reset'|''`), `status_painel` (= `sessao.painel_aberto`), `brasao` (logo URL or null, only if `mostrar_brasao_painel` and the logo exists), `mostrar_voto`, `presentes` (list of `{id, parlamentar_id, nome, partido, voto}`), `num_presentes`, `oradores` (list of `{nome, numero}`), `msg_painel`.

When there is a matéria (open or last voted), it also includes:
`tipo_resultado`, `observacao_materia` (HTML-unescaped), `tipo_votacao` (`'Simbólica'|'Nominal'|'Secreta'|'Leitura'`), `materia_legislativa_texto`, `materia_legislativa_ementa`, `numero_votos_sim`, `numero_votos_nao`, `numero_abstencoes`, `registro` (null/true), `total_votos`.

When there is no matéria: `tipo_votacao` and the matéria keys are **absent**, and `msg_painel = "Nenhuma matéria disponivel para votação."`.

### 9.6 Display rules (client, `painel/index.html`)

- **P-8 (MUST)**
  - `status_painel == false` → banner "PAINEL ENCONTRA-SE FECHADO", and the member list, oradores, votação and matéria are all replaced by "…só aparecerá quando o painel estiver aberto" placeholders.
  - Sessão solene → the result and matéria boxes are hidden and the "Tema da Sessão Solene" box is shown.
  - Sessão finalizada → the matéria and result boxes are hidden.
  - The heading reads "Matéria em Votação" / "Matéria Votada" / "Matéria em Leitura" / "Matéria Lida". The result is colored green if the result name contains "APROV", red if it contains "REJEIT". Per-member colors: Sim green, Não red.
  - Observação is truncated to 145 chars + "(...)" when it is longer than 151.
- **P-9 Cronômetros (MUST)**
  - Four countdowns: discurso, aparte, ordem (questão de ordem) and considerações finais. Their durations come from `AppConfig.cronometro_*`, and `PainelView` shows an error if any is unset.
  - The operator's start/stop/reset is propagated to the telão. Opening the operator console resets all four to `stop`.
  - An alert sounds at 00:00:30 and at the end.
- **P-10 Clock (MUST)** The telão clock is driven by the server epoch (`server_epoch_ms` + `utc_offset` minutes, computed in `painel_view`) plus `performance.now()` elapsed time. It is not driven by the client's `Date()`. Commits `d070724b` and `7079ca52`.
- **P-11 (MUST)** Polls must not overlap: the next poll is scheduled in `complete`, after the previous one finishes (commit `7079ca52`). In v2, push/reconnect must not cause unbounded reconnect storms or duplicate subscriptions.

### 9.7 Painel open/close

- **P-12 (MUST)** `painel_aberto` is set True by `abrir_votacao` (A-6) and by `switch_painel(aberto=true)`. It is set False **only** by `switch_painel(aberto=false)` in the UI. Closing a vote does not close the painel. (`SessaoPlenaria` has no custom serializer, so `painel_aberto` is probably writable through the API by users with `change_sessaoplenaria`. Check this before relying on it.)

QUIRKs:
- **P-Q1** Cronômetro state is stored in the **operator's Django session** (`request.session[tipo]`, `cronometro_painel` `:360`), and `dados_painel` reads the *caller's* session. So the telão only follows the operator's timers when it runs in the same browser session as the operator console. `cronometro_painel` is a GET that writes arbitrary `request.GET['tipo']` keys into the session.
- **P-Q2** `index.html` builds rows by string-concatenating `parlamentar.nome` / `partido` / `orador.nome` into HTML (DOM XSS sink if names contain markup). v2 must render through escaping (Vue `{{ }}`, not `v-html`).
- **P-Q3** `switch_painel` / `verifica_painel` use `SessaoPlenaria.objects.get` with no 404 handling (500 on a bad pk), and `switch_painel` accepts any POST without a method check.
- **P-Q4** `get_dados_painel` calls `AppConfig.objects.first()` without a None check (`app_config.mostrar_voto`).
- **P-Q5** Painel presence (ativo + mandato in legislatura), nominal registro presence (ativo only) and tablet presence (no filter) are three different definitions of "present member". v2 may unify them. If it does, check N-5f and V-2 against the new definition.

---

## 10. Consumers of voting data (must keep working)

- **C-1 (MUST)** Pauta lists (`customize_link_materia`, `sessao/views.py:289`), per item:
  - no result & not withdrawn & not open → "Matéria não votada" + "Abrir Votação" (operators), or "Não há resultado" (others);
  - open → a "Registrar Votação" / "Registrar Leitura" GET form;
  - withdrawn → a RetiradaPauta link;
  - voted → result + observação. For operators this links to the **edit** URL. For the public it links to `votacao_nominal_transparencia` / `votacao_simbolica_transparencia` with `?&materia=ordem|expediente`. Secreta and leitura get no public link.
- **C-2 (CONTRACT)** URL names used via `reverse()` across the code and templates: `abrir_votacao`, `votacaonominal`, `votacaonominalexp`, `votacaonominaledit`, `votacaonominalexpedit`, `votacaonominalexpdetail`, `votacaosimbolica`, `votacaosimbolicaexp`, `votacaosimbolicaedit`, `votacaosimbolicaexpedit`, `votacaosecreta`, `votacaosecretaexp`, `votacaosecretaedit`, `votacaosecretaexpedit`, `votacaosimbolicabloco`, `votacao_bloco_ordemdia`, `votacao_bloco_expediente`, `votacaoblocosimb`, `votacaobloconom`, `votacao_nominal_transparencia`, `votacao_simbolica_transparencia`, `leituraod`, `leituraexp`, `retirar_leitura`, `painel`, `presenca`, `presencaordemdia`, `sapl.painel:painel_principal`, `dados_painel`, `switch_painel`, `verifica_painel`, `cronometro_painel`, `voto_individual`, `voto_individual_status`. Also check the menus (`sapl/templates/sessao/subnav.yaml`, `layouts.yaml`) and the help pages (`templates/ajuda/sessao_plenaria_votacao.html`). **Check:** `grep -rn "<name>" sapl/` for any name that v2 removes or renames.
- **C-3 (MUST)** Public transparência views (`:3588`, `:3676`) show the registered result. The nominal one lists `VotoParlamentar(votacao=registro)` ordered by name.
- **C-4 (MUST)** Resumo/ata (`get_materias_expediente`, `get_materias_ordem_do_dia`) and the nominal-vote blocks (`get_votos_nominais`, `:2408`) read `VotoParlamentar`, `RegistroVotacao.numero_*` and `item.resultado`. v2 must keep writing these fields with the same semantics (the `resultado` denormalization, `'Não Votou'` rows for present members without a vote, and `votacao` FK linkage).
- **C-5 (MUST)** Relatórios (`RelatorioVotacoesNominais`, the `relatorios/blocos_sessao_plenaria/votos_nominais_*` templates) and the API (`/api/sessao/registrovotacao/`, `/api/sessao/votoparlamentar/`) expose the same rows. `user`/`ip` are audit fields that must be filled (`sapl/api/tests/test_api_campos_auditoria.py`).
- **C-6 (MUST)** `RetiradaPautaForm` refuses to withdraw an item that already has a `RegistroVotacao` (`forms.py:224-229`). Withdrawing sets `votacao_aberta=False`.

QUIRKs:
- **C-Q1** Resumo/ata group votes by the `ordem`/`expediente` FK (`agrupa_votos_por_materia`, `:2080`), not by `votacao`. They can therefore list **in-progress tablet votes** of an open nominal item, which leaks votes before the close when `mostrar_voto=False`. `get_votos_nominais` correctly groups by `votacao`. If v2 touches either one, it should not widen the leak.
- **C-Q2** `VotacaoNominalTransparenciaDetailView`, `VotacaoSimbolicaTransparenciaDetailView` and `VotacaoNominalExpedienteDetailView` return a 500 when no `RegistroVotacao` exists. They don't apply `restringe_sessoes_visiveis`.
- **C-Q3** `MateriaOrdemDiaCrud` / `ExpedienteMateriaCrud` UpdateView allow changing `tipo_votacao` (and the matéria) while the item is open or already voted. Changing nominal → simbólica mid-vote leaves `VotoParlamentar` rows behind, and the tablet switches to error 'tipo'.

---

## 11. Permission matrix (3.1.x)

| Action | Requirement |
|--------|-------------|
| Abrir votação / retirar leitura | `sessao.change_expedientemateria` only (A-Q2) |
| Nominal / simbólica / secreta registration, edit, bloco | `has_module_perms('sessao')` (`SessaoPermissionMixin`, `PermissionRequiredForAppCrudMixin`). Group "Operador de Sessão Plenária". |
| Presença (save) | `sessao.add_sessaoplenariapresenca` / `sessao.add_presencaordemdia` |
| Painel telão, dados, switch, cronômetro, operator console | `has_module_perms('painel')`. Group "Operador de Painel Eletrônico". |
| Tablet vote / status | login + `parlamentares.can_vote` + own `Votante` row. Group "Votante". No painel perms needed. |
| Transparência views, `VotacaoNominalExpedienteDetailView` | public (read-only) |
| Leitura registration (`leituraod` / `leituraexp`) | **none** (L-Q1) |
| API write on `votacao_aberta` / `registro_aberto` | never (read-only) |

- **X-1 (MUST)** A Votante can only vote **as their own `Votante.parlamentar`**. No request parameter can select another parlamentar. v2 WebSocket consumers must derive the parlamentar from the authenticated user, never from the message payload.
- **X-2 (MUST)** Every state-changing operation records `user` and `ip` (`get_client_ip`) on `RegistroVotacao` and `VotoParlamentar`.
- **X-3 (MUST)** Every voting, presence and painel POST is CSRF-protected. The only `@csrf_exempt` in these modules is `mudar_ordem_materia_sessao` (`sessao/views.py:4489`), which reorders the pauta and is not a voting endpoint. New WebSocket write paths need an equivalent protection: an origin check plus an authenticated session.

---

## 12. Concurrency scenarios (write these as tests against v2)

| # | Scenario | Expected (3.1.x) | Anchor |
|---|----------|------------------|--------|
| K-1 | Double-click "Abrir Votação" on the same item | One open item; second call idempotent, no "fechou outras" message | A-4, `test_abrir_votacao_ja_aberta_e_idempotente` |
| K-2 | Open item A in session 1 and item B in session 2 simultaneously | Exactly one wins; loser sees "Outra votação foi aberta simultaneamente", no 500 | A-5, `test_abrir_votacao_concorrente_mostra_erro_em_vez_de_500` |
| K-3 | Tablet votes "Sim" after the Mesa screen loaded with that member on "Não" (unlocked select), then Mesa clicks Encerrar | Stored "Sim" kept; warning names the member; tally counts "Sim" | N-5e |
| K-4 | Tablet POST arrives while Mesa's Encerrar holds the row lock | Tablet re-checks under lock → sees `RegistroVotacao` → "não está mais disponível"; no orphan vote | T-10, N-5c |
| K-5 | Two operators click Encerrar simultaneously | Exactly one `RegistroVotacao`; second gets "já foi encerrada por outra operação" | N-5c |
| K-6 | Mesa blocks (`registro_aberto=True`) while a tablet POST is in flight | Tablet re-check under lock rejects | T-10, N-2 |
| K-7 | Member's presence removed after voting, then Encerrar | Vote excluded from counts and deleted (orphan cleanup) | N-5f/l |
| K-8 | Member changes vote several times while open | One row, last value wins; Mesa screen reflects each change | T-11, N-1c |
| K-9 | Encerrar with zero real votes | Nothing persisted; selects still editable; can retry | N-5g |
| K-10 | Painel reload/poll during transition open → registered | Never shows "Não votou" before the registro exists; never unmasks before the registro when `mostrar_voto=False` | P-6b, P-7 |
| K-11 | Simbólica double submit | 3.1.x: **two** RegistroVotacao (V-Q1). v2 fixing it is welcome; making nominal behave this way is a regression | V-Q1 |

---

## 13. Reviewer checklist for `feat/painel-votacao-v2`

1. Run the anchor tests listed above. Any deleted or rewritten test must be justified one-for-one in the PR.
2. For every write path v2 adds (WebSocket consumer, REST action, Vue-driven POST), verify that it enforces: the state preconditions (A-1/A-2, T-6/T-7/T-10, N-5c), the row lock and transaction, the global single-open rule (A-3, D-1/D-2), user/ip audit (X-2), auth derived from the session (X-1), and CSRF or an equivalent (X-3).
3. Diff every JSON or push payload against §9.5, T-15 and N-1c. Check masking (P-6b) and secrecy (P-6a) on the **server** side.
4. Grep every URL name in C-2. Deleted or rewritten templates (`painel/index.html`, `voto_individual.html`, `nominal.html`, etc.) must not leave dangling `reverse()` calls, `subnav.yaml` entries or `TemplateDoesNotExist` errors.
5. Confirm that `registro_aberto` polarity (S-1) and phase-to-presence mapping (S-2) are unchanged, or changed consistently everywhere.
6. Confirm that the tally is still computed server-side from stored votes for single nominal (N-5f). Bloco (B-Q2) may be improved.
7. Confirm that GET endpoints have no side effects (N-1).
8. Confirm audit: per-row `save()`, no `update()`/`bulk_create()` on `VotoParlamentar`/`RegistroVotacao`/state changes (N-5j, A-3).
9. Check migrations: no change may drop the partial unique indexes (D-1, D-3), and any new constraint needs a data-fixing migration like `0071`/`0072`.
10. Check multi-tenant behavior: Channels group names and Redis keys must be namespaced per tenant (`POD_NAMESPACE`, like the cache prefix). Otherwise a painel in one Casa could receive another Casa's votes.
11. Check that the tablet and telão recover on their own after a server restart, a network drop or session expiry (T-16, P-11).
12. For every QUIRK v2 changes, require a test that pins the new behavior.

---

## 14. `feat/painel-votacao-v2`: the same flows after the migration

Sections 1–12 describe 3.1.x. This section draws the v2 counterparts of the same diagrams so the two can be compared side by side. References are to function names in v2 (merge `dfd75874`, which brought in 3.1.x up to `7bbd6428`), not to line numbers. ⚠️ marks a place where v2 currently departs from a MUST above. Those are findings to resolve, not accepted behavior.

### 14.1 Data model changes

v2 adds one column and two read-only Postgres views. The entities of §1.1 and the state fields of §1.2 are unchanged: `registro_aberto` keeps its inverted polarity (S-1) and the phase-to-presence mapping (S-2) is the same.

```mermaid
classDiagram
    direction LR
    class VotoParlamentar {
        str voto Sim, Não, Abstenção, Não Votou
        User user
        str ip
        datetime data_hora
        bool votado_pelo_parlamentar NEW
        unique parlamentar + ordem
        unique parlamentar + expediente
    }
    class SessaoPresencasView {
        <<unmanaged, sessao_presencas_view>>
        int sessao_plenaria_id
        str etapa_sessao expediente or ordemdia
        int parlamentar_id
        text nome_parlamentar
        text filiacao
        bool ativo
    }
    class SessaoMateriasVotacoesView {
        <<unmanaged, sessao_materias_votacoes_view>>
        int sessao_plenaria_id
        str etapa_sessao
        int materia_id
        int tipo_votacao
        text resultado
        json numero_votos
        json votos_parlamentares
        bool votacao_aberta
    }
    class PresencaOrdemDia
    class SessaoPlenariaPresenca
    class PautaItem {
        <<OrdemDia or ExpedienteMateria>>
    }
    class RegistroVotacao
    class CronometroCache {
        <<Django cache, key cronometro:tipo>>
        str action start, stop, reset
        float start_ts
        int duration
        float remaining_at_start
        float remaining_at_stop
    }

    SessaoPresencasView ..> PresencaOrdemDia : reads, etapa ordemdia
    SessaoPresencasView ..> SessaoPlenariaPresenca : reads, etapa expediente
    SessaoMateriasVotacoesView ..> PautaItem : reads
    SessaoMateriasVotacoesView ..> RegistroVotacao : reads
    SessaoMateriasVotacoesView ..> VotoParlamentar : aggregates into JSON
```

- `votado_pelo_parlamentar` is set to `True` only by the tablet path (`_save_voto_individual`) and to `False` by the Mesa path (`_cast_vote`). It turns N-5e ("the tablet vote wins") into a stored fact instead of a comparison against a stale form value.
- `get_presentes` and `get_votos` read the two views instead of querying per member, which removes the N+1. The views are `managed = False`, so `pk` is not unique across phases. Always filter by `etapa_sessao` too.
- The cronômetro moves from the operator's Django session (P-Q1) to the shared cache, so every connected client sees the same timer.

### 14.2 Runtime components

```mermaid
classDiagram
    direction TB
    class PainelConsumer {
        <<AsyncJsonWebsocketConsumer, ws/painel/sessao_id>>
        group sessao_id
        bool is_operator
        bool can_cast_vote
        connect() close 4401, 4403, 4404
        receive_json() ping, vote, registro_toggle
        painel_refresh() rebuild own snapshot
    }
    class broadcast_dados_painel {
        <<function>>
        group_send painel.refresh
        best effort, errors only logged
    }
    class build_dados_painel {
        <<function>>
        build_dados_painel(request, pk, force_mostrar_voto)
    }
    class PainelHttpViews {
        <<sapl/painel/views.py>>
        painel_view() painel_v2.html
        votante_view() tablet page and POST
        votante_status() personal JSON
        cronometro_painel()
        switch_painel()
        close_voting()
        cancel_voting()
        vote_controller() HTTP fallback
        votos_status()
    }
    class SessaoWriteViews {
        <<sapl/sessao/views.py>>
        abrir_votacao()
        VotacaoView simbólica and secreta POST
        leitura_v2_action()
        PresencaView, Orador cruds
        votação em bloco
    }
    class VueApps {
        <<frontend/src/__apps>>
        painel telão
        votacao nominal Mesa
        voto-individual tablet
        votacao-simbolica
        leitura-materia
    }
    class painelStore {
        <<Pinia>>
        applyData(payload)
        totalVotos
        canRender
    }
    class normalizePainelData {
        <<function>>
        DEFAULT_STATE
    }

    VueApps --> PainelConsumer : WebSocket, one per page
    VueApps --> PainelHttpViews : HTTP POST and fetch
    VueApps --> SessaoWriteViews : HTTP POST
    VueApps --> painelStore : applyData on each data message
    painelStore ..> normalizePainelData
    PainelConsumer ..> build_dados_painel : per connection
    PainelConsumer ..> PainelHttpViews : _cast_vote, _toggle_registro
    PainelHttpViews ..> broadcast_dados_painel : after each write
    SessaoWriteViews ..> broadcast_dados_painel : after each write
    broadcast_dados_painel ..> PainelConsumer : painel.refresh via Redis
```

### 14.3 Push instead of polling (replaces the loops in §4, §5 and §9)

The group message carries no data, only "something changed". Each connection rebuilds its own snapshot, so the unmasked vote never travels to a connection that isn't allowed to see it (P-6b is enforced server-side).

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (Vue app)
    participant WS as PainelConsumer
    participant B as build_dados_painel
    participant R as Redis channel layer
    participant W as Any write view
    participant DB as PostgreSQL
    C->>WS: open ws/painel/{sessao_id}/ (session cookie)
    WS->>WS: AllowedHostsOriginValidator + AuthMiddlewareStack (X-3)
    alt anonymous
        WS-->>C: close 4401
    else no painel, can_vote or sessao permission
        WS-->>C: close 4403
    else unknown sessão
        WS-->>C: close 4404
    else accepted
        WS->>WS: is_operator = painel or sessao module perms<br/>can_cast_vote = check_permission (painel)
        WS->>R: group_add sessao_{id}
        WS->>B: build(force_mostrar_voto=is_operator)
        B->>DB: SessaoPresencasView, SessaoMateriasVotacoesView, cache
        WS-->>C: {type: data, payload} (initial snapshot)
    end
    W->>DB: commit a change (vote, open, close, presença, orador, cronômetro)
    W->>R: group_send sessao_{id} {type: painel.refresh}
    R-->>WS: painel.refresh (to every connection in the group)
    WS->>B: build(force_mostrar_voto=is_operator)
    WS-->>C: {type: data, payload}
    C->>C: painelStore.applyData(normalizePainelData(payload))
    opt socket drops (P-11, T-16)
        C->>C: banner + reconnect, backoff 1 s to 30 s with jitter
        C->>WS: reconnect, gets a fresh snapshot on connect
    end
```

- There is no polling fallback. If Redis is down, `broadcast_dados_painel` logs and returns, so writes still succeed but clients stay stale until they reconnect.
- ⚠️ Group names are `sessao_<id>` with no tenant prefix. Check item 10 of §13 before running more than one Casa on a shared Redis.

### 14.4 Votação nominal: Mesa screen and tablet (v2 counterpart of §4 and §5)

The Mesa screen is `votacaonominal_v2` (`/sessao/<pk>/v2/votacao`, no `oid`/`mid`, Vue app `votacao`). The open item is resolved on the server from the session (`get_materia_aberta`, then `get_materia_expediente_aberta`). `abrir_votacao` (§3) is unchanged apart from a `broadcast_dados_painel` after the commit and the redirect for NOMINAL to `votacaonominal_v2`.

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador (Mesa)
    participant M as Vue votacao
    participant WS as PainelConsumer
    participant H as close_voting / cancel_voting
    participant DB as PostgreSQL
    actor P as Parlamentar (tablet)
    participant T as Vue voto-individual
    participant V as votante_view / votante_status
    Op->>M: GET votacaonominal_v2 (tipos_resultado in context)
    M->>WS: connect, gets unmasked snapshot (is_operator)
    P->>T: GET /painel/voto-individual
    T->>WS: connect, gets masked snapshot
    T->>V: fetch voto-individual/status (personal state)
    P->>T: choose Sim
    T->>V: form POST voto=Sim (CSRF)
    rect rgb(235, 242, 255)
        Note over V,DB: _save_voto_individual, transaction.atomic()
        V->>DB: _trava_materia_para_voto: SELECT item FOR UPDATE<br/>present, aberta, not registro_aberto, nominal, no RegistroVotacao (T-10)
        V->>DB: get_or_create VotoParlamentar FOR UPDATE<br/>voto, user, ip, votado_pelo_parlamentar=True
    end
    V-->>T: redirect (PRG, T-14)
    V->>WS: broadcast painel.refresh
    WS-->>M: snapshot with the real vote
    WS-->>T: snapshot, masked if mostrar_voto=False
    T->>V: fetch status again after each data message
    Op->>M: set another member to Não
    M->>WS: {type: vote, parlamentar_id, voto: Não}
    WS->>WS: requires can_cast_vote
    rect rgb(235, 242, 255)
        Note over WS,DB: _cast_vote, transaction.atomic()
        WS->>DB: _trava_materia_para_voto (same checks)
        alt stored vote has votado_pelo_parlamentar=True
            WS-->>M: vote_error "já foi registrado pelo próprio parlamentar" (N-5e)
        else voto is Não Votou
            WS->>DB: delete the Mesa's own row, if any (N-5d)
        else
            WS->>DB: save voto, user, ip, votado_pelo_parlamentar=False
        end
    end
    WS-->>M: vote_ack, then group painel.refresh
    opt block or reopen new votes
        Op->>M: toggle
        M->>WS: {type: registro_toggle, aberto}
        WS->>DB: UPDATE item SET registro_aberto (N-2, N-3)
        WS-->>M: registro_toggle_ack, then group painel.refresh
    end
    Op->>M: Encerrar (resultado_id, observacoes)
    M->>H: POST controller/{sessao_id}/close (JSON, CSRF header)
    rect rgb(235, 242, 255)
        Note over H,DB: transaction.atomic()
        H->>DB: SELECT item FOR UPDATE
        H->>DB: still votacao_aberta and no RegistroVotacao? (N-5c)
        alt already closed
            H-->>M: 409 "A votação já foi encerrada por outra operação."
        else ok
            H->>DB: count Sim/Não/Abstenção over present members (N-5f)
            alt total is 0
                H-->>M: 400 "sem nenhum voto" (N-5g)
            else
                H->>DB: create RegistroVotacao (N-5h)
                H->>DB: votos.update(votacao=registro)<br/>bulk_create Não Votou for silent members (N-5i)
                H->>DB: item.resultado, votacao_aberta=F, registro_aberto=F (N-5k)
                H->>DB: delete votes with votacao IS NULL (N-5l)
            end
        end
    end
    H->>WS: broadcast painel.refresh
    H-->>M: {ok, redirect_url} to the pauta list
```

Differences from 3.1.x to check against §5:

- ✅ The Mesa can no longer overwrite a tablet vote at all. `_cast_vote` refuses with a 409-style error instead of keeping the stored value and warning at close (N-5e, K-3).
- ✅ `Não Votou` from the Mesa is never stored before the close. It only deletes the Mesa's own earlier entry (N-5d, K-9).
- ⚠️ N-5j: `close_voting` links votes with `votos.update(...)` and creates the `Não Votou` rows with `bulk_create`, so no AuditLog entries are written for them. 3.1.x uses per-row `save()`/`create()`.
- ⚠️ N-5f: `close_voting` counts every member in the phase's presence model without filtering `parlamentar.ativo`, and creates `Não Votou` for inactive members too. 3.1.x restricts both to present and active members.
- ⚠️ N-2/N-3: `_toggle_registro` uses `update()` with no row lock and no check that the item is still open and unregistered, and it records no `user`. It also doesn't create an AuditLog entry.
- ⚠️ N-4: `cancel_voting` calls `fechar_votacao_materia` without `transaction.atomic()` or a row lock.
- ⚠️ X-1: the Mesa's `vote` message takes `parlamentar_id` from the payload. That matches 3.1.x for the Mesa (which also votes on behalf of members), but the gate is `can_cast_vote = check_permission` (painel module perms), not the `sessao` module perms that guarded `VotacaoNominalAbstract`.
- The `vote_controller` and `votos_status` HTTP endpoints remain as fallbacks. The Vue app uses the WebSocket for votes and the snapshot for status.

### 14.5 Votação simbólica / secreta and leitura (v2 counterpart of §6 and §8)

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador (Mesa)
    participant S as Vue votacao-simbolica
    participant G as votacao_simbolica_v2_view
    participant VV as VotacaoView / VotacaoExpedienteView
    participant L as leitura_v2_view / leitura_v2_action
    participant DB as PostgreSQL
    participant WS as PainelConsumer
    Op->>G: GET votacaosimbolica_v2 or votacaosimbolicaexp_v2
    G->>DB: total_presentes, total_votantes (ativo) for the phase (V-2)
    G-->>Op: Vue shell + tipos_resultado
    S->>WS: connect for the live painel snapshot
    Op->>S: Salvar (votos, voto_presidente, resultado)
    S->>VV: POST JSON to the 3.1.x URL votacaosimbolica / votacaosimbolicaexp
    Note over VV,DB: same code path as 3.1.x: no transaction or lock (V-Q1)
    alt totals do not match votantes
        VV-->>S: 400 {ok: false, message}
    else ok
        VV->>DB: create RegistroVotacao, item.resultado, votacao_aberta=F (V-3)
        VV->>WS: broadcast painel.refresh
        VV-->>S: {ok: true, redirect_url}
    end
    Op->>L: GET leituraod_v2 / leituraexp_v2
    Op->>L: POST .../salvar (requires sessao module perms)
    L->>DB: RegistroLeitura update_or_create, resultado Matéria lida, votacao_aberta=F (L-2)
    L->>WS: broadcast painel.refresh
```

- Secreta still uses the 3.1.x screens (`votacaosecreta`, `votacaosecretaexp`). There is no v2 screen for it.
- ✅ `leitura_v2_action` requires `sessao` module permission.
- ⚠️ L-Q1 is still open: the 3.1.x leitura views (`leituraod`, `leituraexp`, `AbstractLeituraView`) are still routed and still have no permission check.
- V-Q1 is unchanged: the simbólica save still has no lock or double-submit check.

### 14.6 Painel telão and cronômetro (v2 counterpart of §9)

```mermaid
sequenceDiagram
    autonumber
    actor Op as Operador de Painel
    participant CL as Vue CronometroList (console)
    participant CP as cronometro_painel
    participant K as Django cache
    participant WS as PainelConsumer
    participant Tel as Vue painel (telão)
    Tel->>WS: connect ws/painel/{sessao_id}/
    WS-->>Tel: snapshot (masked unless is_operator)
    Op->>CL: start discurso
    CL->>CP: GET painel/cronometro?tipo=discurso&action=start&remaining=...
    CP->>K: set cronometro:ultimo_ativo = discurso
    CP->>K: set cronometro:discurso {action, start_ts, duration, remaining_at_start}
    CP->>WS: broadcast painel.refresh for the session with painel_aberto
    WS-->>Tel: snapshot with cronômetro state
    Tel->>Tel: remaining = remaining_at_start - (now - start_ts)
    Note over Tel: a reload or late join recomputes the same remaining time
```

- ✅ P-Q1 is fixed: the cronômetro state is shared through the cache instead of the operator's session.
- ⚠️ `cronometro_painel` still changes state over GET (as in 3.1.x), and it broadcasts to `SessaoPlenaria.objects.filter(painel_aberto=True).first()`, not to a session given by the caller. With two sessions with an open painel, only one gets the update.
- ⚠️ The cache keys `cronometro:<tipo>` are global, not per session or per tenant, unless the cache backend adds a prefix.
- P-8 (display rules) and P-10 (server clock) now live in the Vue components (`PainelHeader`, `PainelParlamentares`, `PainelResultado`, `Cronometro`). Check them there.
