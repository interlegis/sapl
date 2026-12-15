"""
Eleição da Mesa Diretora e dos cargos das comissões.

Este pacote não é um app do Django. Ele guarda o que as duas eleições têm em
comum: as classes abstratas dos models, a apuração e as views genéricas. Os
models concretos ficam nos apps que os usam:

- ``sapl.sessao``: ``EleicaoMesa`` e afins, numa sessão plenária;
- ``sapl.comissoes``: ``EleicaoComissao`` e afins, numa reunião de comissão.

As classes abstratas só dependem de ``sapl.parlamentares``. Elas não podem
ficar em ``sapl.sessao``, porque ``materia`` importa ``comissoes`` e
``sessao`` importa ``materia``: ``comissoes`` herdar de ``sessao`` fecharia
um ciclo de import.
"""
