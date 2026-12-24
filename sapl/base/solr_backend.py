import re

from haystack.backends import BaseEngine
from haystack.backends.solr_backend import SolrSearchBackend, SolrSearchQuery

from sapl.logging.filters import get_request_id

REQUEST_ID_RE = re.compile(r'[\w.-]{1,64}', re.ASCII)


class SaplSolrSearchBackend(SolrSearchBackend):
    """Envia o request_id junto com a consulta. O Solr ignora parâmetros que
    não conhece, mas os registra no log, o que permite ligar a consulta à
    linha do log de acesso do nginx (campo rid)."""

    def build_search_kwargs(self, *args, **kwargs):
        search_kwargs = super().build_search_kwargs(*args, **kwargs)
        request_id = get_request_id()
        # '-' é o valor fora de uma requisição (ex.: comandos do manage.py)
        if request_id != '-' and REQUEST_ID_RE.fullmatch(request_id):
            search_kwargs['sapl_rid'] = request_id
        return search_kwargs


class SaplSolrEngine(BaseEngine):
    backend = SaplSolrSearchBackend
    query = SolrSearchQuery
