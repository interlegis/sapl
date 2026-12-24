import uuid

import pytest
from asgiref.sync import sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Permission
from model_bakery import baker

from sapl.base.models import AppConfig as ConfiguracoesAplicacao
from sapl.painel.consumers import PainelConsumer
from sapl.parlamentares.models import Legislatura, SessaoLegislativa
from sapl.sessao.models import SessaoPlenaria, TipoSessaoPlenaria

# Layer em memória para os testes — group_send/group_add não precisam de um
# Redis de verdade rodando; isso é o padrão recomendado pelo próprio
# Channels para testes (a validação end-to-end com Redis de verdade fica
# para a verificação manual em navegador, ver Parte 3 do plano).
#
# Usado via a fixture `settings` do pytest-django (autouse abaixo) em vez
# de @override_settings como decorator: neste Django 2.2 (sem suporte
# nativo a testes async), override_settings como decorator envolve a
# função com um wrapper síncrono que faz pytest-asyncio deixar de
# reconhecer a test function como uma coroutine — os testes eram
# silenciosamente pulados (PytestUnhandledCoroutineWarning) em vez de
# rodar.
IN_MEMORY_LAYER = {
    'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'},
}


@pytest.fixture(autouse=True)
def in_memory_channel_layer(settings):
    settings.CHANNEL_LAYERS = IN_MEMORY_LAYER


# database_sync_to_async roda o ORM noutra thread, com outra conexão, fora
# da transação que transaction=False desfaria no fim do teste: os dados
# eram gravados de verdade e, com --reuse-db, quebravam testes de outros
# apps. Por isso os testes async daqui usam transaction=True (as tabelas
# são esvaziadas depois de cada teste) com serialized_rollback=True (os
# dados criados pelas migrações são restaurados).


@sync_to_async
def _make_sessao():
    baker.make(ConfiguracoesAplicacao, mostrar_voto=True, mostrar_brasao_painel=False)
    legislatura = baker.make(Legislatura)
    sessao_legislativa = baker.make(SessaoLegislativa)
    tipo = baker.make(TipoSessaoPlenaria)
    return baker.make(SessaoPlenaria, legislatura=legislatura,
                      sessao_legislativa=sessao_legislativa, tipo=tipo, numero=1)


@sync_to_async
def _make_user(module_perms=None):
    user = get_user_model().objects.create_user(
        username='ws-user-{}'.format(uuid.uuid4().hex[:12]), password='x')
    if module_perms:
        user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label=module_perms))
    return user


async def _communicator(sessao_id, user, session=None, operador=False,
                        headers=None):
    path = '/ws/painel/{}/{}'.format(sessao_id, 'operador/' if operador else '')
    communicator = WebsocketCommunicator(
        PainelConsumer.as_asgi(), path, headers=headers)
    communicator.scope['user'] = user
    communicator.scope['session'] = session if session is not None else {}
    kwargs = {'sessao_id': sessao_id}
    if operador:
        kwargs['operador'] = True
    communicator.scope['url_route'] = {'kwargs': kwargs}
    return communicator


async def _recusado(communicator):
    """Código com que a conexão foi aceita e fechada logo em seguida."""
    connected, _ = await communicator.connect()
    assert connected
    mensagem = await communicator.receive_output()
    assert mensagem['type'] == 'websocket.close'
    return mensagem['code']


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_connect_autenticado_e_permitido_recebe_payload_inicial():
    sessao = await _make_sessao()
    user = await _make_user(module_perms='painel')

    communicator = await _communicator(sessao.pk, user)
    connected, _subprotocol = await communicator.connect()
    assert connected

    primeira_mensagem = await communicator.receive_json_from()
    assert primeira_mensagem['type'] == 'data'
    assert 'sessao_plenaria' in primeira_mensagem['payload']

    await communicator.disconnect()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_connect_nao_autenticado_e_rejeitado():
    sessao = await _make_sessao()

    communicator = await _communicator(sessao.pk, AnonymousUser())
    assert await _recusado(communicator) == 4401


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_connect_autenticado_sem_nenhuma_permissao_e_rejeitado():
    sessao = await _make_sessao()
    user = await _make_user(module_perms=None)

    communicator = await _communicator(sessao.pk, user)
    assert await _recusado(communicator) == 4403


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_connect_sessao_inexistente_e_rejeitado_sem_excecao_nao_tratada():
    user = await _make_user(module_perms='painel')

    communicator = await _communicator(999999, user)
    assert await _recusado(communicator) == 4404


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_broadcast_no_grupo_da_sessao_e_recebido_pelo_cliente_conectado():
    sessao = await _make_sessao()
    user = await _make_user(module_perms='painel')

    communicator = await _communicator(sessao.pk, user)
    connected, _subprotocol = await communicator.connect()
    assert connected
    await communicator.receive_json_from()  # payload inicial, descarta

    layer = get_channel_layer()
    await layer.group_send('sessao_{}'.format(sessao.pk),
                           {'type': 'data', 'payload': {'foo': 'bar'}})

    mensagem = await communicator.receive_json_from()
    assert mensagem == {'type': 'data', 'payload': {'foo': 'bar'}}

    await communicator.disconnect()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_ping_recebe_pong():
    sessao = await _make_sessao()
    user = await _make_user(module_perms='painel')

    communicator = await _communicator(sessao.pk, user)
    connected, _subprotocol = await communicator.connect()
    assert connected
    await communicator.receive_json_from()  # payload inicial, descarta

    await communicator.send_json_to({'type': 'ping'})
    resposta = await communicator.receive_json_from()
    assert resposta == {'type': 'pong'}

    await communicator.disconnect()


@pytest.mark.parametrize('scope, esperado', [
    # atrás do nginx (unix socket): client None, IP vem do cabeçalho
    ({'client': None, 'headers': [(b'x-forwarded-for', b'10.1.2.3')]}, '10.1.2.3'),
    ({'client': ['192.168.0.7', 5555], 'headers': []}, '192.168.0.7'),
    ({'client': None, 'headers': []}, '0.0.0.0'),
])
def test_get_client_ip_from_scope_nunca_devolve_none(scope, esperado):
    from sapl.utils import get_client_ip_from_scope
    assert get_client_ip_from_scope(scope) == esperado


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_voto_pelo_ws_atras_do_proxy_grava_ip_do_cabecalho():
    from unittest import mock
    sessao = await _make_sessao()
    user = await _make_user(module_perms='sessao')

    communicator = await _communicator(
        sessao.pk, user, operador=True,
        headers=[(b'x-forwarded-for', b'10.1.2.3')])
    communicator.scope['client'] = None

    with mock.patch('sapl.painel.views._cast_vote',
                    return_value={'parlamentar_id': 1, 'voto': 'Sim'}) as cast:
        connected, _ = await communicator.connect()
        assert connected
        await communicator.receive_json_from()
        await communicator.send_json_to(
            {'type': 'vote', 'parlamentar_id': 1, 'voto': 'Sim',
             'item_id': 1, 'item_etapa': 'ordemdia'})
        resposta = await communicator.receive_json_from()
        assert resposta['type'] == 'vote_ack'
        assert cast.call_args.kwargs['ip'] == '10.1.2.3'
    await communicator.disconnect()


@sync_to_async
def _make_user_painel_e_sessao():
    user = get_user_model().objects.create_user(
        username='ws-telao-{}'.format(uuid.uuid4().hex[:12]), password='x')
    user.user_permissions.add(*Permission.objects.filter(
        content_type__app_label__in=['painel', 'sessao']))
    return user


@sync_to_async
def _set_mostrar_voto(valor):
    ConfiguracoesAplicacao.objects.update(mostrar_voto=valor)


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_telao_com_permissoes_da_mesa_recebe_voto_mascarado():
    sessao = await _make_sessao()
    await _set_mostrar_voto(False)
    user = await _make_user_painel_e_sessao()

    communicator = await _communicator(sessao.pk, user)
    connected, _ = await communicator.connect()
    assert connected
    payload = (await communicator.receive_json_from())['payload']
    assert payload['mostrar_voto'] is False
    await communicator.disconnect()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_rota_operador_recebe_voto_desmascarado():
    sessao = await _make_sessao()
    await _set_mostrar_voto(False)
    user = await _make_user(module_perms='sessao')

    communicator = await _communicator(sessao.pk, user, operador=True)
    connected, _ = await communicator.connect()
    assert connected
    payload = (await communicator.receive_json_from())['payload']
    assert payload['mostrar_voto'] is True
    await communicator.disconnect()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_rota_operador_exige_permissao_de_sessao():
    sessao = await _make_sessao()
    user = await _make_user(module_perms='painel')

    communicator = await _communicator(sessao.pk, user, operador=True)
    assert await _recusado(communicator) == 4403


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_rota_publica_nao_aceita_voto():
    from unittest import mock
    sessao = await _make_sessao()
    user = await _make_user_painel_e_sessao()

    communicator = await _communicator(sessao.pk, user)
    with mock.patch('sapl.painel.views._cast_vote') as cast:
        connected, _ = await communicator.connect()
        assert connected
        await communicator.receive_json_from()
        await communicator.send_json_to(
            {'type': 'vote', 'parlamentar_id': 1, 'voto': 'Sim'})
        resposta = await communicator.receive_json_from()
        assert resposta['type'] == 'vote_error'
        assert not cast.called
    await communicator.disconnect()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_broadcast_monta_snapshot_uma_vez_por_papel_e_nao_por_conexao():
    from unittest import mock

    from sapl.painel import views as painel_views
    sessao = await _make_sessao()
    await _set_mostrar_voto(False)
    user_publico = await _make_user(module_perms='painel')
    user_mesa = await _make_user(module_perms='sessao')

    telas = []
    for _ in range(5):
        c = await _communicator(sessao.pk, user_publico)
        assert (await c.connect())[0]
        await c.receive_json_from()
        telas.append(c)
    mesa = await _communicator(sessao.pk, user_mesa, operador=True)
    assert (await mesa.connect())[0]
    await mesa.receive_json_from()

    original = painel_views.build_dados_painel
    with mock.patch.object(painel_views, 'build_dados_painel',
                           side_effect=original) as build:
        await sync_to_async(painel_views.broadcast_dados_painel)(None, sessao.pk)
        assert build.call_count == 2

    for c in telas:
        payload = (await c.receive_json_from())['payload']
        assert payload['mostrar_voto'] is False
        assert 'gerado_em' in payload
        await c.disconnect()
    payload_mesa = (await mesa.receive_json_from())['payload']
    assert payload_mesa['mostrar_voto'] is True
    assert await mesa.receive_nothing()
    await mesa.disconnect()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.asyncio
async def test_origin_de_outro_site_e_recusado():
    sessao = await _make_sessao()
    user = await _make_user(module_perms='painel')

    outro_site = await _communicator(sessao.pk, user, headers=[
        (b'host', b'sapl.casa.leg.br'), (b'origin', b'https://malicioso.example')])
    assert await _recusado(outro_site) == 4403

    # Origin com porta e Host sem ela (proxy que reescreve o Host)
    mesmo_site = await _communicator(sessao.pk, user, headers=[
        (b'host', b'sapl.casa.leg.br'), (b'origin', b'http://SAPL.casa.leg.br:8080')])
    connected, _ = await mesmo_site.connect()
    assert connected
    assert (await mesmo_site.receive_json_from())['type'] == 'data'
    await mesmo_site.disconnect()
