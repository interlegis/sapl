"""
Rodadas de votação de uma sessão, e a marcação das rodadas de ensaio.

    manage.py rodadas_votacao --sessao 12
    manage.py rodadas_votacao --sessao 12 --marcar-ensaio <rodada_id> [...]
    manage.py rodadas_votacao --sessao 12 --marcar-ensaio todas
    ... --confirmar     (sem ele, só mostra o que seria feito)

Marcar como ensaio anula a rodada (ou cancela, se ainda aberta) com o
motivo "Ensaio", e apaga os votos e o resultado do item, como a anulação
pela tela da sessão. A rodada e a trilha de eventos ficam: nada de
auditoria é apagado. Resultados gravados antes das rodadas existirem
(sem rodada) ganham antes uma rodada registrada, e são anulados por ela.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sapl.sessao.models import (ExpedienteMateria, OrdemDia, RegistroVotacao,
                                RodadaVotacao, SessaoPlenaria)
from sapl.sessao.rodada import abrir_rodada, encerrar_rodada, filtro_item
from sapl.sessao.views import fechar_votacao_materia
from sapl.votacao.models import Canal, SituacaoRodada

MOTIVO = 'Ensaio'


class Command(BaseCommand):
    help = 'Lista as rodadas de votação de uma sessão e marca as de ensaio.'

    def add_arguments(self, parser):
        parser.add_argument('--sessao', type=int, required=True)
        parser.add_argument('--marcar-ensaio', nargs='+', metavar='RODADA',
                            help='uuid das rodadas, ou "todas"')
        parser.add_argument('--motivo', default=MOTIVO)
        parser.add_argument('--confirmar', action='store_true')

    def handle(self, *args, **opts):
        sessao = SessaoPlenaria.objects.filter(pk=opts['sessao']).first()
        if sessao is None:
            raise CommandError('Sessão não encontrada.')
        if not opts['marcar_ensaio']:
            return self.listar(sessao)

        motivo = opts['motivo'][:200]
        todas = opts['marcar_ensaio'] == ['todas']
        rodadas = RodadaVotacao.objects.filter(sessao_plenaria=sessao)
        if not todas:
            rodadas = rodadas.filter(uuid__in=opts['marcar_ensaio'])
            if rodadas.count() != len(set(opts['marcar_ensaio'])):
                raise CommandError('Rodada não encontrada nesta sessão.')
        rodadas = [r for r in rodadas.order_by('numero', 'pk')
                   if r.situacao in (SituacaoRodada.ABERTA,
                                     SituacaoRodada.REGISTRADA)]
        antigos = list(self._registros_sem_rodada(sessao)) if todas else []

        for r in rodadas:
            self.stdout.write(f'{"anular" if r.situacao == "registrada" else "cancelar"}'
                              f' rodada {r.uuid} ({self._descricao(r.item)}, '
                              f'nº {r.numero})')
        for registro in antigos:
            self.stdout.write(f'anular resultado sem rodada: registro '
                              f'{registro.pk} ({self._descricao(self._item(registro))})')
        if not rodadas and not antigos:
            self.stdout.write('Nada a marcar.')
            return
        if not opts['confirmar']:
            self.stdout.write(self.style.WARNING(
                'Nada foi alterado. Repita com --confirmar para aplicar.'))
            return

        with transaction.atomic():
            for registro in antigos:
                item = self._item(registro)
                rodada = abrir_rodada(item, canal=Canal.MIGRACAO)
                encerrar_rodada(rodada, SituacaoRodada.REGISTRADA,
                                canal=Canal.MIGRACAO,
                                motivo='Resultado anterior às rodadas.')
                RegistroVotacao.objects.filter(pk=registro.pk).update(
                    rodada=rodada)
                fechar_votacao_materia(item, canal=Canal.SISTEMA,
                                       motivo=motivo)
            for r in rodadas:
                item = type(r.item).objects.select_for_update().get(
                    pk=r.item.pk)
                ultima = RodadaVotacao.objects.filter(
                    **filtro_item(item)).order_by('-numero').first()
                if ultima.pk != r.pk:
                    self.stdout.write(self.style.WARNING(
                        f'rodada {r.uuid} não é a última do item: ignorada'))
                    continue
                fechar_votacao_materia(item, canal=Canal.SISTEMA,
                                       motivo=motivo)
        self.stdout.write(self.style.SUCCESS('Rodadas marcadas como ensaio.'))

    def listar(self, sessao):
        rodadas = RodadaVotacao.objects.filter(
            sessao_plenaria=sessao).order_by('aberta_em', 'pk')
        for r in rodadas:
            self.stdout.write(
                f'{r.uuid}  {r.situacao:<10} nº {r.numero}  '
                f'{r.aberta_em:%d/%m/%Y %H:%M}  {self._descricao(r.item)}  '
                f'eventos={r.eventos.count()}'
                + (f'  motivo="{r.motivo_encerramento}"'
                   if r.motivo_encerramento else ''))
        for registro in self._registros_sem_rodada(sessao):
            self.stdout.write(
                f'{"(sem rodada)":<36}  {"registrada":<10}       '
                f'{self._descricao(self._item(registro))}  '
                f'registro={registro.pk}')
        if not rodadas and not self._registros_sem_rodada(sessao).exists():
            self.stdout.write('Nenhuma votação nesta sessão.')

    @staticmethod
    def _registros_sem_rodada(sessao):
        ordens = OrdemDia.objects.filter(sessao_plenaria=sessao)
        expedientes = ExpedienteMateria.objects.filter(sessao_plenaria=sessao)
        return RegistroVotacao.objects.filter(rodada__isnull=True).filter(
            ordem__in=ordens) | RegistroVotacao.objects.filter(
            rodada__isnull=True, expediente__in=expedientes)

    @staticmethod
    def _item(registro):
        return registro.ordem if registro.ordem_id else registro.expediente

    @staticmethod
    def _descricao(item):
        if item is None:
            return '(item apagado)'
        etapa = 'ordem do dia' if isinstance(item, OrdemDia) else 'expediente'
        return f'{etapa} {item.pk}: {item.materia}'
