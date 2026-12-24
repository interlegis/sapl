from django.middleware.http import ConditionalGetMiddleware


class SaplConditionalGetMiddleware(ConditionalGetMiddleware):
    """ConditionalGetMiddleware fora de /api/, onde as views já calculam
    Last-Modified e omitem validadores em respostas de erro ou negadas."""

    def process_response(self, request, response):
        if request.path.startswith('/api/'):
            return response
        return super().process_response(request, response)
