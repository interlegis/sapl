from django.conf.urls import include, url
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView, \
    SpectacularRedocView

from sapl.api.deprecated import SessaoPlenariaViewSet
from sapl.api.views import ObtemToken, recria_token, SaplApiViewSetConstrutor

from .apps import AppConfig
from .voto_individual import EstadoVotanteView, VotoVotanteView
from .views_health import HealthzView, ReadyzView

app_name = AppConfig.name

router = SaplApiViewSetConstrutor.router()

# TODO: eliminar endpoint, transferido para SaplApiViewSetConstrutor
# verificar se ainda permanece necessidade desses endpoint's
# /api/sessao-planaria -> /api/sessao/sessaoplenaria/ecidadania
#  /api/sessao-planaria/{pk} -> /api/sessao/sessaoplenaria/{pk}/ecidadania
router.register(r'sessao-plenaria', SessaoPlenariaViewSet,
                basename='sessao_plenaria_old')

urlpatterns_router = router.urls

urlpatterns_api_doc = [
    url('^schema/swagger-ui/',
        SpectacularSwaggerView.as_view(url_name='sapl.api:schema_api'),
        name='swagger_ui_schema_api'),
    url('^schema/redoc/',
        SpectacularRedocView.as_view(url_name='sapl.api:schema_api'),
        name='redoc_schema_api'),
    url('^schema/', SpectacularAPIView.as_view(), name='schema_api'),
]

urlpatterns_voto_individual = [
    url(r'^sessao/votante/estado/$', EstadoVotanteView.as_view(),
        name='votante_estado'),
    url(r'^sessao/votante/voto/$', VotoVotanteView.as_view(),
        name='votante_voto'),
]

urlpatterns = [
    url(r'^api/', include(urlpatterns_voto_individual)),
    url(r'^api/', include(urlpatterns_api_doc)),
    url(r'^api/', include(urlpatterns_router)),

    url(r'^api/auth/token$', ObtemToken.as_view()),
    url(r'^api/recriar-token/(?P<pk>\d*)$', recria_token, name="recria_token"),
]
