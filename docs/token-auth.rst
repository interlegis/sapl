1. Realizar o migrate

./manage.py migrate

2. Criar um API Token para usuário e anotar a API Key gerada.

python3 manage.py drf_create_token admin

3. Testar endpoint
curl http://localhost:8000/api/version -H 'Authorization: Token <API Key>'

4. Exemplo de POST
curl -d '{"nome_completo”:”Gozer The Gozerian“, "nome_parlamentar": “Gozer”, "sexo":"M"}' -X POST http://localhost:8000/api/parlamentares/parlamentar/ -H 'Authorization: Token <API Key>' -H 'Content-Type: application/json'

Troca de senha
--------------

Quando a senha do usuário muda, por qualquer caminho, o token dele é trocado e o anterior deixa de valer. Atualize as integrações que o utilizam. O novo token aparece na tela do usuário.

Obter o token pela API
----------------------

curl http://localhost:8000/api/auth/token -d '{"username": "...", "password": "..."}' -H 'Content-Type: application/json'

Validade
--------

O token vale 30 dias (API_TOKEN_TTL_DAYS; vazio, não expira). Vencido, a API responde 401, e uma nova chamada a /api/auth/token devolve outro. Integrações devem pedir um novo token ao receber 401. Ao atualizar o SAPL, o prazo dos tokens que já existem começa a contar do zero.

Limites
-------

- API_TOKEN_IPS: endereços ou redes que podem obter token, separados por vírgula. Vazio, qualquer um.
- LOGIN_FALHAS_USUARIO_IP (10/15m), LOGIN_FALHAS_IP (30/15m) e LOGIN_FALHAS_USUARIO (100/h): falhas de login aceitas no período, somando /login/, /admin/login/ e /api/auth/token. Acima disso, a resposta é 429 até o período acabar. Vazio desativa.
- LOGIN_RATE (35/m): envios do formulário por endereço, contados à parte em /login/ e /admin/login/.

Note: If you use TokenAuthentication in production you must ensure that your API is only available over https.

References: https://www.django-rest-framework.org/api-guide/authentication/#tokenauthentication
