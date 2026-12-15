# Roteiro de testes: eleição da Mesa Diretora e dos cargos de comissão

Roteiro de ponta a ponta com o Playwright. Ele usa quatro telas ao mesmo
tempo, cada uma num contexto do navegador:

- a Mesa (operador), com o grupo Operador de Sessão Plenária;
- o telão, com o painel da sessão;
- o tablet da vereadora Ana Souza;
- o tablet do vereador Bruno Lima.

Os dados são fictícios: a casa, os vereadores e os usuários são inventados.
Por isso o vídeo pode ser público.

Cada passo confere o que a tela mostra. Se algo não bater, o roteiro para.
No terminal sai o erro, e no vídeo aparece a legenda "FALHA DO ROTEIRO".

## O que o roteiro cobre

1. **Eleição da Mesa por chapa, com voto nominal.**
   - O item Eleição da Mesa aparece na Ordem do Dia (switch `eleicao_mesa`).
   - A eleição é criada com as regras do regimento: maioria, critério de
     desempate e período do mandato.
   - Duas chapas são cadastradas. A regra de uma candidatura por vereador
     barra uma terceira chapa.
   - No 1º escrutínio, os tablets votam e o operador lança o voto de quem
     está sem tablet, inclusive o voto em branco.
   - O 1º escrutínio termina sem maioria absoluta, e a chapa vence no 2º.
   - O telão mostra as chapas, os votos e o resultado.
   - A proclamação cria a Mesa Diretora com a composição eleita.
2. **Resumo da sessão**, com o bloco da eleição, e a 17ª posição na
   ordenação do resumo.
3. **Cargo a cargo, com voto secreto por cédula.**
   - A candidatura a mais de um cargo é liberada pela opção da eleição.
   - O operador lança a contagem das cédulas.
   - Um cargo com candidatura única é eleito por aclamação.
   - Um empate que o critério não resolve fica para quem preside decidir
     (vereadora sem data de nascimento no cadastro).
   - Quem já venceu um cargo sai da disputa de outro.
   - A proclamação substitui a composição de uma Mesa cadastrada à mão no
     mesmo período.
4. **Comissão.**
   - A eleição acontece na reunião, e votam os membros da composição.
   - Um empate é resolvido pelo critério da idade.
   - A proclamação grava os cargos na composição da comissão.
5. **API pública** dos escrutínios.

## Como rodar

O SAPL precisa estar acessível para o navegador do Playwright (no exemplo,
`http://sapl-eleicao-web`), com `ALLOWED_HOSTS` aceitando esse nome.

1. Num banco vazio, aplique as migrations e rode o seed:

   ```bash
   ./manage.py migrate
   ./manage.py shell -c "exec(open('scripts/e2e/eleicao_mesa/seed.py').read(), {'__name__': '__main__'})" | grep SEED= > /e2e/seed.out
   ```

2. Crie as sessões de login. O roteiro não usa senha, e estas sessões valem
   para o servidor com a mesma `SECRET_KEY`:

   ```bash
   ./manage.py shell -c "exec(open('scripts/e2e/eleicao_mesa/sessoes.py').read(), {'__name__': '__main__'})" | grep SESSOES= | sed 's/^SESSOES=//' > /e2e/sessoes.json
   ```

3. Num ambiente com o Playwright (`pip install playwright imageio-ffmpeg` e
   `playwright install --with-deps chromium`), rode o roteiro:

   ```bash
   BASE=http://sapl-eleicao-web SESSOES=/e2e/sessoes.json SEED=/e2e/seed.out \
   OUT=/e2e/video/raw python roteiro.py
   ```

   - `GRAVAR=0` roda sem gravar vídeo.
   - `PAUSA=0` tira as pausas e roda como um teste rápido (cerca de um
     minuto e meio).

   O roteiro muda o banco. Para rodar de novo, volte ao estado do seed. Um
   jeito rápido é guardar uma cópia do banco logo depois dos passos 1 e 2
   (`createdb -T`) e recriá-lo a partir dela.

4. Junte os vídeos das quatro telas numa grade 2x2 com legendas:

   ```bash
   python compor_video.py /e2e/video/raw /e2e/video/eleicao-mesa.mp4
   ```

   O script também gera `eleicao-mesa-capitulos.txt`, com o tempo de cada
   capítulo no vídeo.
