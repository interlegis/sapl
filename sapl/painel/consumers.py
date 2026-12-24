import logging

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from sapl.painel.apps import AppConfig as PainelAppConfig
from sapl.votacao.models import Canal
from sapl.sessao.models import SessaoPlenaria
from sapl.utils import get_client_ip_from_scope

logger = logging.getLogger(__name__)


def _origem_confere(scope):
    """
    Origin do handshake igual ao Host da própria requisição. Com
    ALLOWED_HOSTS = ['*'], o AllowedHostsOriginValidator do asgi.py aceita
    qualquer Origin, e este consumer recebe vote e registro_toggle (X-3).
    Sem Origin (cliente que não é navegador) passa: o ataque que isto
    barra (outro site usando o cookie de quem está logado) sempre vem de
    um navegador, que sempre manda Origin.
    """
    from urllib.parse import urlsplit
    headers = dict(scope.get('headers') or [])
    origin = headers.get(b'origin')
    if not origin:
        return True
    # Só o nome do host: um proxy na frente (ingress, nginx com $host) pode
    # tirar a porta do Host, e a Origin mantém. Outro site tem outro nome.
    host = urlsplit('//' + headers.get(b'host', b'').decode('latin1')).hostname
    return urlsplit(origin.decode('latin1')).hostname == host


class _AcaoRecusada(Exception):
    """VoteError já com mensagem pronta para mostrar à Mesa."""


class _ScopeRequest:
    """
    Adaptador mínimo para reaproveitar build_dados_painel(request, pk) —
    que lê request.user/request.session para o cronômetro — a partir do
    scope de uma conexão WebSocket, que não é um HttpRequest de verdade.
    AuthMiddlewareStack (usado em sapl/asgi.py) já popula scope['user'] e
    scope['session'] a partir do cookie de sessão, então isso é só leitura,
    igual ao que get_cronometro_status já fazia.
    """

    def __init__(self, scope):
        self.user = scope['user']
        self.session = scope['session']


class PainelConsumer(AsyncJsonWebsocketConsumer):
    """
    Painel público, tela de voto individual (tablet), leitura e simbólica
    entram no grupo público `sessao_<id>`; a tela de votação nominal da
    Mesa entra pela rota /operador/ no grupo `sessao_<id>_operador`. O
    snapshot é sempre completo (não deltas) e montado uma vez por evento em
    broadcast_dados_painel(), uma versão por grupo: o voto real só vai
    para o grupo do operador.
    """

    async def connect(self):
        kwargs = self.scope['url_route']['kwargs']
        self.sessao_id = kwargs['sessao_id']
        # Rota /operador/: só a tela da Mesa (votação nominal) conecta por
        # ela. O papel vem da rota, não do usuário: o telão costuma logar
        # com um usuário que tem as mesmas permissões de módulo da Mesa, e
        # não pode receber o voto desmascarado.
        self.rota_operador = bool(kwargs.get('operador'))
        user = self.scope['user']

        if not _origem_confere(self.scope):
            await self._recusar(4403)
            return

        if not user.is_authenticated:
            await self._recusar(4401)
            return

        if self.rota_operador:
            pode_conectar = await self._is_operator(user)
        else:
            pode_conectar = await self._user_pode_conectar(user)
        if not pode_conectar:
            await self._recusar(4403)
            return

        if not await self._sessao_existe(self.sessao_id):
            await self._recusar(4404)
            return

        # Papéis calculados uma vez, na conexão — reaproveitados em todo
        # refresh subsequente sem reconsultar as permissões do usuário.
        # Registrar voto e bloquear/reabrir o registro é coisa da Mesa, com
        # o mesmo gate da tela (sessao), como era em nominal.html: assim o
        # Operador de Sessão volta a poder registrar.
        self.is_operator = self.rota_operador
        self.can_cast_vote = self.rota_operador

        from sapl.painel.views import grupo_painel
        self.group_name = grupo_painel(self.sessao_id, operador=self.rota_operador)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

        payload = await self._build_dados_painel(self.sessao_id)
        await self.send_json({'type': 'data', 'payload': payload})

    async def _recusar(self, code):
        # Fechar antes do accept() faz o daphne recusar o handshake com
        # HTTP 403, e o navegador só vê 1006: o código (sessão expirada,
        # sem permissão) nunca chegava e a tela tentava reconectar para
        # sempre. Aceita e fecha em seguida com o código.
        await self.accept()
        await self.close(code=code)

    async def disconnect(self, close_code):
        if hasattr(self, 'group_name'):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive_json(self, content, **kwargs):
        msg_type = content.get('type')
        if msg_type == 'ping':
            await self.send_json({'type': 'pong'})
        elif msg_type == 'vote':
            await self._handle_vote(content)
        elif msg_type == 'registro_toggle':
            await self._handle_registro_toggle(content)

    async def data(self, event):
        # Snapshot já montado por broadcast_dados_painel() na versão deste
        # grupo (pública ou do operador).
        await self.send_json({'type': 'data', 'payload': event['payload']})

    async def _handle_vote(self, content):
        if not getattr(self, 'can_cast_vote', False):
            await self.send_json({
                'type': 'vote_error',
                'message': 'Seu usuário não tem permissão para registrar votos.'})
            return

        if content.get('item_id') is None:
            await self.send_json({
                'type': 'vote_error',
                'message': 'Recarregue a tela antes de registrar o voto.'})
            return
        try:
            result = await self._cast_vote(content)
        except _AcaoRecusada as e:
            await self.send_json({'type': 'vote_error', 'message': str(e)})
            return
        except Exception:
            logger.exception('Falha ao registrar voto pelo WebSocket.')
            await self.send_json({
                'type': 'vote_error',
                'message': 'Erro ao registrar o voto. Tente de novo.'})
            return

        await self.send_json({'type': 'vote_ack', **result})
        await self._broadcast()

    async def _handle_registro_toggle(self, content):
        """
        Equivalente ao bloquear-registro-votacao/reabrir-votacao de
        nominal.html — mesmo gate de permissão do voto (can_cast_vote),
        já que é a mesma Mesa/operador que faz as duas coisas.
        """
        if not getattr(self, 'can_cast_vote', False):
            await self.send_json({
                'type': 'registro_toggle_error',
                'message': 'Seu usuário não tem permissão para esta ação.'})
            return

        aberto = bool(content.get('aberto'))
        try:
            result = await self._toggle_registro(aberto, content)
        except _AcaoRecusada as e:
            await self.send_json({'type': 'registro_toggle_error', 'message': str(e)})
            return
        except Exception:
            logger.exception('Falha ao bloquear/reabrir o registro pelo WebSocket.')
            await self.send_json({
                'type': 'registro_toggle_error',
                'message': 'Erro ao bloquear/reabrir o registro. Tente de novo.'})
            return

        await self.send_json({'type': 'registro_toggle_ack', **result})
        await self._broadcast()

    @database_sync_to_async
    def _broadcast(self):
        from sapl.painel.views import broadcast_dados_painel
        broadcast_dados_painel(None, self.sessao_id)

    @database_sync_to_async
    def _toggle_registro(self, aberto, content):
        # import local — mesmo motivo do import em _build_dados_painel.
        from sapl.painel.views import VoteError, _toggle_registro
        try:
            return _toggle_registro(
                self.scope['user'], self.sessao_id, aberto,
                item_id=content.get('item_id'),
                item_etapa=content.get('item_etapa'),
                rodada_id=content.get('rodada_id'))
        except VoteError as e:
            raise _AcaoRecusada(e.message) from None

    @database_sync_to_async
    def _cast_vote(self, content):
        # import local — mesmo motivo do import em _build_dados_painel.
        from sapl.painel.views import VoteError, _cast_vote
        try:
            return _cast_vote(
                self.scope['user'], self.sessao_id,
                content.get('parlamentar_id'), content.get('voto'),
                ip=get_client_ip_from_scope(self.scope),
                item_id=content.get('item_id'),
                item_etapa=content.get('item_etapa'),
                rodada_id=content.get('rodada_id'),
                request_id=content.get('request_id'),
                canal=Canal.MESA_WS)
        except VoteError as e:
            raise _AcaoRecusada(e.message) from None

    @database_sync_to_async
    def _build_dados_painel(self, sessao_id):
        # import local para evitar ciclo de import no carregamento do ASGI
        # (sapl.painel.views importa vários modelos/decorators de request
        # HTTP que não precisam existir antes do Django estar totalmente
        # pronto, o que já é garantido aqui por database_sync_to_async
        # rodar depois de django.setup() em sapl/asgi.py).
        import time

        from sapl.painel.views import build_dados_painel
        gerado_em = time.time()
        payload = build_dados_painel(
            _ScopeRequest(self.scope), sessao_id,
            force_mostrar_voto=getattr(self, 'is_operator', False))
        payload['gerado_em'] = gerado_em
        return payload

    @database_sync_to_async
    def _user_pode_conectar(self, user):
        """
        Aceita qualquer usuário que já teria acesso a alguma das três telas
        que este consumer substitui — não há um único modelo de permissão,
        já que painel público, vereador votando e operador registrando têm
        gates diferentes hoje: check_permission do módulo painel (usado por
        get_dados_painel), parlamentares.can_vote (usado por votante_view),
        e permissão do módulo sessao (usado por SessaoPermissionMixin na
        tela de registro do operador). Substitui o stub `return True` da
        referência em feat/painel-votacao-v2.
        """
        if user.has_module_perms(PainelAppConfig.label):
            return True
        if user.has_perm('parlamentares.can_vote'):
            return True
        if user.has_module_perms('sessao'):
            return True
        return False

    @database_sync_to_async
    def _is_operator(self, user):
        """
        Quem pode conectar pela rota /operador/ (e então receber o voto
        desmascarado): o mesmo gate da tela que a usa,
        votacao_nominal_v2_view (_check_sessao_permission).
        """
        from sapl.painel.views import check_permission_mesa
        return check_permission_mesa(user)

    @database_sync_to_async
    def _sessao_existe(self, sessao_id):
        return SessaoPlenaria.objects.filter(id=sessao_id).exists()
