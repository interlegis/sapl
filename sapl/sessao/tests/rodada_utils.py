"""Fábricas comuns aos testes de rodada de votação."""
from model_bakery import baker

from sapl.materia.models import MateriaLegislativa, TipoMateriaLegislativa
from sapl.parlamentares.models import (Legislatura, Parlamentar,
                                       SessaoLegislativa, Votante)
from sapl.sessao.models import (ExpedienteMateria, OrdemDia, PresencaOrdemDia,
                                SessaoPlenaria, SessaoPlenariaPresenca,
                                TipoResultadoVotacao, TipoSessaoPlenaria)

SIMBOLICA, NOMINAL, SECRETA, LEITURA = 1, 2, 3, 4


def sessao_plenaria(**kwargs):
    kwargs.setdefault('numero', 1)
    return baker.make(SessaoPlenaria, legislatura=baker.make(Legislatura),
                      sessao_legislativa=baker.make(SessaoLegislativa),
                      tipo=baker.make(TipoSessaoPlenaria), **kwargs)


def materia():
    return baker.make(MateriaLegislativa,
                      tipo=baker.make(TipoMateriaLegislativa))


def ordem(sessao=None, tipo_votacao=NOMINAL, votacao_aberta=False, **kwargs):
    return baker.make(OrdemDia, sessao_plenaria=sessao or sessao_plenaria(),
                      materia=materia(), tipo_votacao=tipo_votacao,
                      votacao_aberta=votacao_aberta, registro_aberto=False,
                      **kwargs)


def expediente(sessao=None, tipo_votacao=NOMINAL, votacao_aberta=False):
    return baker.make(ExpedienteMateria,
                      sessao_plenaria=sessao or sessao_plenaria(),
                      materia=materia(), tipo_votacao=tipo_votacao,
                      votacao_aberta=votacao_aberta, registro_aberto=False)


def presente(item, ativo=True):
    """Parlamentar presente na fase do item."""
    parlamentar = baker.make(Parlamentar, ativo=ativo)
    modelo = (PresencaOrdemDia if isinstance(item, OrdemDia)
              else SessaoPlenariaPresenca)
    baker.make(modelo, sessao_plenaria=item.sessao_plenaria,
               parlamentar=parlamentar)
    return parlamentar


def votante(parlamentar, user):
    return baker.make(Votante, parlamentar=parlamentar, user=user)


def tipo_resultado(nome='Aprovado'):
    return baker.make(TipoResultadoVotacao, nome=nome)


def abrir(item):
    item.votacao_aberta = True
    item.save()
    return item
