"""
Base comum das rodadas de votação: a votação de matéria (sessao) e, a
partir do #3899, os escrutínios das eleições da Mesa e das comissões.

Não é um app Django: só classes abstratas e funções. Depende apenas de
parlamentares e do model de usuário, para que sessao e comissoes possam
herdar daqui sem ciclo de import (materia importa comissoes, sessao
importa materia).
"""
