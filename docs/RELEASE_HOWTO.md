# Como gerar releases do SAPL

### Tópicos

* [Versionamento](#versionamento)
* [Release semanal automática](#release-semanal-automática)
* [Disparo manual pelo GitHub](#disparo-manual-pelo-github)
* [Release local com release.sh](#release-local-com-releasesh)
* [Configuração inicial](#configuração-inicial)
* [Problemas comuns](#problemas-comuns)


## Versionamento

As versões seguem o formato `[major].[minor].[patch][-RC[num]]`, por exemplo `3.1.165` e `3.1.165-RC5`.

* **RC** (_release candidate_): incrementa o número do RC da versão em andamento (`3.1.165-RC5` → `3.1.165-RC6`).
* **Major** (versão final): promove o RC atual para versão final (`3.1.165-RC6` → `3.1.165`). Se a versão final já existe, gera a próxima (`3.1.166`).

Toda release:

1. atualiza a versão em `docker/docker-compose.yaml`, `sapl/settings.py` e `sapl/templates/base.html`;
2. adiciona ao topo de `CHANGES.md` a lista de commits desde a última tag (`git changelog`);
3. cria o commit `Release: <versão>` e a tag `<versão>` em `3.1.x`;
4. envia o branch e a tag para o GitHub e cria a _release_ (`gh release create`).


## Release semanal automática

O workflow `.github/workflows/weekly-release.yml` roda **toda segunda-feira às 08:00 (Brasília)** e:

1. verifica se há commits em `3.1.x` desde a última tag de release, ignorando os commits `Release:`;
2. se não houver, termina sem gerar release;
3. se houver, executa `./release.sh --rc --yes`, gerando o próximo RC;
4. publica no canal do Teams um cartão com a versão, as mudanças de `CHANGES.md` e o link da release.

O resumo de cada execução (aba **Actions** → execução → _Summary_) mostra a última tag, os commits novos e a decisão tomada.

Versões finais (**major**) **nunca** são geradas automaticamente.


## Disparo manual pelo GitHub

Em **Actions → Weekly release → Run workflow**, ou pela linha de comando:

```shell
# Simulação: apenas mostra o que seria liberado, sem alterar nada
gh workflow run weekly-release.yml -R interlegis/sapl -f dry_run=true

# Novo RC (só gera se houver commits novos)
gh workflow run weekly-release.yml -R interlegis/sapl -f release_type=rc

# Novo RC mesmo sem commits novos
gh workflow run weekly-release.yml -R interlegis/sapl -f release_type=rc -f force=true

# Versão final (promove o RC atual)
gh workflow run weekly-release.yml -R interlegis/sapl -f release_type=major

# Acompanhar a execução
gh run watch -R interlegis/sapl
```

| Opção | Valores | Efeito |
|-------|---------|--------|
| `release_type` | `rc` (padrão), `major` | Tipo de release. `major` dispensa a verificação de commits novos. |
| `force` | `true`/`false` | Para `rc`, gera a release mesmo sem commits novos. |
| `dry_run` | `true`/`false` | Apenas mostra a verificação no resumo; não gera release. |


## Release local com release.sh

O fluxo manual continua disponível. Requer `gh` autenticado e [`git-extras`](https://github.com/tj/git-extras) (`brew install git-extras` ou `apt install git-extras`), e deve ser executado na raiz do projeto, em `3.1.x` atualizado:

```shell
./release.sh --latest   # mostra a última versão
./release.sh --rc       # gera o próximo RC (pede confirmação)
./release.sh --major    # gera a versão final (pede confirmação)
```

O script pede duas confirmações: criar o commit/tag localmente e publicar no GitHub. Confira a versão e o `CHANGES.md` antes de publicar. A opção `--yes` (ou a variável `RELEASE_ASSUME_YES=1`) responde "sim" a todas as perguntas; é usada pelo workflow.


## Configuração inicial

Feita uma única vez por um mantenedor.

### 1. Token de release (`RELEASE_TOKEN`)

1. Em uma conta mantenedora (de preferência uma conta de serviço), acesse **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
2. **Resource owner:** `interlegis`; **Repository access:** apenas `interlegis/sapl`.
3. **Permissions:** **Contents → Read and write**.
4. Defina a expiração e **anote a data de renovação**.
5. Se a organização exigir aprovação de tokens, um _owner_ de `interlegis` deve aprová-lo em **Org settings → Personal access tokens → Pending requests**.

### 2. Permissão de push em `3.1.x`

Em **Settings → Branches** (e em **Settings → Rules → Rulesets**, se houver), permita que a conta do token ignore a proteção de `3.1.x`:

* adicione-a em **Allow specified actors to bypass required pull requests** e em **Restrict who can push**, se ativos;
* em _rulesets_, adicione-a à **Bypass list**;
* verifique se nenhuma regra bloqueia a criação de tags `3.1.*`.

### 3. Webhook do Teams (`TEAMS_WEBHOOK_URL`)

1. No canal do Teams: **⋯ → Workflows**.
2. Escolha o modelo **"Send webhook alerts to a channel"**.
3. Dê um nome (ex.: "SAPL Releases"), confirme equipe e canal e clique em **Add workflow**.
4. Copie a URL gerada e teste:

```shell
curl -fsS -H 'Content-Type: application/json' -d '{"type":"message","attachments":[{"contentType":"application/vnd.microsoft.card.adaptive","content":{"type":"AdaptiveCard","version":"1.4","body":[{"type":"TextBlock","text":"Teste SAPL"}]}}]}' "<URL>"
```

### 4. Segredos do repositório

Em **Settings → Secrets and variables → Actions**, ou:

```shell
gh secret set RELEASE_TOKEN -R interlegis/sapl
gh secret set TEAMS_WEBHOOK_URL -R interlegis/sapl
```

Sem `TEAMS_WEBHOOK_URL`, a release é gerada normalmente e a notificação é ignorada com um aviso.

### 5. Validação

Execute um `dry_run` (ver [Disparo manual](#disparo-manual-pelo-github)) e confira o resumo da execução.


## Problemas comuns

| Sintoma | Causa provável |
|---------|----------------|
| Falha no `git push origin 3.1.x` (`protected branch`) | Conta do `RELEASE_TOKEN` sem permissão para ignorar a proteção (passo 2). |
| `Bad credentials` / `403` | `RELEASE_TOKEN` expirado, sem `Contents: write` ou não aprovado pela organização. |
| `No new release tag was created` | `release.sh` terminou sem gerar commit/tag; veja o log da etapa _Run release.sh_. |
| Release gerada, mas sem mensagem no Teams | `TEAMS_WEBHOOK_URL` ausente ou o fluxo do Teams foi desativado/excluído. |
| Workflow não roda na segunda-feira | O GitHub desativa agendamentos após 60 dias sem atividade no repositório; reative em **Actions**. |
