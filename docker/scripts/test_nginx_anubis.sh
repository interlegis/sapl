#!/usr/bin/env bash
# End-to-end test of the Anubis check on public documents, with the real Anubis
# image and policy and the real nginx.conf / sapl.conf. No Gunicorn runs, so a
# request passed on to Django gets 502.
#
#   docker/scripts/test_nginx_anubis.sh          # run, then remove containers
#   KEEP=1 docker/scripts/test_nginx_anubis.sh   # leave them up (localhost:18081)
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CFG="$ROOT/docker/config/nginx"
NGX=sapl-anubis-nginx
ANB=sapl-anubis
IMG=ghcr.io/techarohq/anubis:v1.29.1
FAILS=0
CHROME_UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/150.0.0.0 Safari/537.36'
GOOGLE_UA='Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)'
PDF=/media/sapl/public/materialegislativa/2026/1/texto.pdf

cleanup() {
  [[ "${KEEP:-0}" == 1 ]] && return
  docker rm -f "$ANB" "$NGX" >/dev/null 2>&1 || true
}
trap cleanup EXIT

start_nginx() {   # $1 = ANUBIS_URL, $2 = ANUBIS_PAGINAS; same steps as start.sh
  docker exec -e ANUBIS_URL="$1" -e ANUBIS_PAGINAS="${2:-}" "$NGX" sh -c '
    nginx -s stop 2>/dev/null; sleep 0.5; rm -f /etc/nginx/anubis/*.conf
    if [ -n "$ANUBIS_URL" ]; then
      export NGINX_BURST_GENERAL=180
      envsubst "\${ANUBIS_URL} \${NGINX_BURST_GENERAL}" < /src/anubis/server.conf > /etc/nginx/anubis/server.conf
      cp /src/anubis/check.conf /etc/nginx/anubis/check.conf
      [ "$ANUBIS_PAGINAS" != relatorios ] || cp /src/anubis/check.conf /etc/nginx/anubis/relatorios.conf
    fi
    nginx -t -q && nginx'
  sleep 1
}

req() {           # path, user agent, client ip, extra curl args...
  local path=$1 ua=$2 ip=$3; shift 3
  docker exec "$NGX" curl -s -o /dev/null -w '%{http_code} %{content_type} %{redirect_url}' \
    -H "X-Forwarded-For: $ip" -H 'Host: sapl.teste' -A "$ua" "$@" "http://127.0.0.1$path"
}

expect() {        # name, expected prefix or *pattern*, then req args
  local name=$1 want=$2 got; shift 2
  got=$(req "$@")
  # shellcheck disable=SC2053
  if [[ "$got" == $want* ]]; then printf 'ok    %s\n' "$name"
  else printf 'FAIL  %s: expected %s, got %s\n' "$name" "$want" "$got"; FAILS=$((FAILS + 1)); fi
}

# The Compose policy (used here) and the Kubernetes one differ only in what comes
# after the rules, status codes and footer.
rules() { sed -n '/^bots:/,/^store:/p' "$1" | grep -vE '^ *(#|$)'; }
if [[ "$(rules "$ROOT/docker/anubis/botPolicy.yaml")" == "$(rules "$ROOT/docker/k8s/anubis/botPolicy.yaml")" ]]
then echo "ok    Compose and Kubernetes policies have the same rules"
else echo "FAIL  Compose and Kubernetes policies have different rules"; FAILS=$((FAILS + 1)); fi

docker rm -f "$ANB" "$NGX" >/dev/null 2>&1 || true
docker run -d --name "$NGX" -p 127.0.0.1:18081:80 debian:bookworm-slim sleep infinity >/dev/null
# Shares the network namespace with nginx, so no Docker network is needed.
docker run -d --name "$ANB" --network "container:$NGX" -e BIND=:8923 -e TARGET=" " \
  -e POLICY_FNAME=/data/cfg/botPolicy.yaml -e COOKIE_SAME_SITE=Lax \
  -e REDIRECT_DOMAINS=sapl.teste,localhost:18081 \
  -e ED25519_PRIVATE_KEY_HEX="$(openssl rand -hex 32)" \
  -v "$ROOT/docker/anubis:/data/cfg:ro" "$IMG" >/dev/null

echo "Installing nginx packages..."
docker exec "$NGX" sh -c 'apt-get update -qq && apt-get install -y -qq --no-install-recommends \
  nginx libnginx-mod-http-geoip2 libnginx-mod-http-ndk libnginx-mod-http-lua libmaxminddb0 \
  gettext-base curl ca-certificates >/dev/null 2>&1
  M=/var/interlegis/sapl/media/sapl/public
  mkdir -p /src /etc/nginx/geoip /etc/nginx/anubis /usr/lib/lua/resty /var/interlegis/sapl/sapl/static \
    $M/materialegislativa/2026/1
  groupadd -f nginx; rm -f /etc/nginx/sites-enabled/*
  echo x > /var/interlegis/sapl/sapl/static/500.html
  printf "%%PDF-1.4\n%%%%EOF\n" > $M/materialegislativa/2026/1/texto.pdf
  cp $M/materialegislativa/2026/1/texto.pdf $M/materialegislativa/2026/1/foto.jpg'
docker cp -q "$CFG/." "$NGX:/src"
docker cp -q "$ROOT/docker/geoip/GeoLite2-ASN.mmdb" "$NGX:/etc/nginx/geoip/GeoLite2-ASN.mmdb"
docker exec "$NGX" sh -c '
  cp /src/nginx.conf /src/blocklist.lua /etc/nginx/
  cp /src/resty_redis.lua /usr/lib/lua/resty/redis.lua
  cp /src/sapl_redis.lua /src/sapl_blocklist.lua /usr/lib/lua/
  export NGINX_BURST_GENERAL=180 NGINX_BURST_MEDIA=180 NGINX_BURST_API=120 NGINX_BURST_HEAVY=20
  envsubst "\${NGINX_BURST_GENERAL} \${NGINX_BURST_MEDIA} \${NGINX_BURST_API} \${NGINX_BURST_HEAVY}" \
    < /src/sapl.conf > /etc/nginx/conf.d/sapl.conf'

PUB=/media/sapl/public
ANEXOS=/materia/docacessorio
start_nginx ""
expect "off: PDF"                         "200 application/pdf"  "$PDF" "$CHROME_UA" 198.51.100.8
expect "off: session document -> Django"  502 $PUB/sessaoplenaria/1/ata/a.pdf "$CHROME_UA" 198.51.100.8
expect "off: attachment bundle -> Django" 502 $ANEXOS/pdf/1 "$CHROME_UA" 198.51.100.8
expect "off: no challenge page"           502 /.within.website/ "$CHROME_UA" 198.51.100.8

start_nginx http://127.0.0.1:8923
expect "browser without cookie"           "307*http://sapl.teste/.within.website/?redir=http%3A%2F%2Fsapl.teste%2Fmedia" "$PDF" "$CHROME_UA" 198.51.100.8
expect "query string is escaped"          "307*texto.pdf%3Fa%3D1%26b%3D2" "$PDF?a=1&b=2" "$CHROME_UA" 198.51.100.8
expect "https behind the ingress"         "307*https://sapl.teste/.within.website/?redir=https%3A" "$PDF" "$CHROME_UA" 198.51.100.8 -H 'X-Forwarded-Proto: https'
expect "forged X-Forwarded-Proto"         "307*http://sapl.teste/" "$PDF" "$CHROME_UA" 198.51.100.8 -H 'X-Forwarded-Proto: javascript'
expect "bot without JavaScript"           307 "$PDF" DocumentFetcher/1.0 198.51.100.9
expect "no User-Agent"                    307 "$PDF" "" 198.51.100.9
expect "forged cookie"                    307 "$PDF" "$CHROME_UA" 198.51.100.8 -b 'anubis-cookie-auth=x'
expect "range request"                    307 "$PDF" "$CHROME_UA" 198.51.100.8 -r 0-3
expect "upper case extension"             307 "${PDF%pdf}PDF" "$CHROME_UA" 198.51.100.8
expect "challenge page"                   "403 text/html" "/.within.website/?redir=http%3A%2F%2Fsapl.teste$PDF" "$CHROME_UA" 198.51.100.8
expect "Googlebot from a Google address"  "200 application/pdf" "$PDF" "$GOOGLE_UA" 66.249.66.1
expect "fake Googlebot"                   307 "$PDF" "$GOOGLE_UA" 198.51.100.8
expect "image is not checked"             "200 image/jpeg" "${PDF%texto.pdf}foto.jpg" "$CHROME_UA" 198.51.100.8
expect "session document"                 307 $PUB/sessaoplenaria/1/ata/a.pdf "$CHROME_UA" 198.51.100.8
expect "attachment bundle, PDF"           "307*redir=http%3A%2F%2Fsapl.teste%2Fmateria%2Fdocacessorio%2Fpdf%2F1" $ANEXOS/pdf/1 "$CHROME_UA" 198.51.100.8
expect "attachment bundle, ZIP"           307 $ANEXOS/zip/1 "$CHROME_UA" 198.51.100.8
expect "attachment bundle, Googlebot"     502 $ANEXOS/pdf/1 "$GOOGLE_UA" 66.249.66.1
expect "attachment list is not checked"   502 /materia/1/documentoacessorio "$CHROME_UA" 198.51.100.8
expect "restricted document -> Django"    502 $PUB/documentoadministrativo/1/a.pdf "$CHROME_UA" 198.51.100.8
expect "private/ -> Django"               502 /media/sapl/private/proposicao/1/a.pdf "$CHROME_UA" 198.51.100.8
expect "API is not checked"               502 /api/materia/ "$CHROME_UA" 198.51.100.8
expect "check location is internal"       404 /.anubis-check "$CHROME_UA" 198.51.100.8
expect "blocked bot is still blocked"     429 "$PDF" GPTBot 198.51.100.8

REL=/relatorios/1/etiqueta-materia-legislativa
expect "report, ANUBIS_PAGINAS empty"     502 $REL "$CHROME_UA" 198.51.100.8
expect "POST is not redirected"           502 $ANEXOS/pdf/1 "$CHROME_UA" 198.51.100.8 -X POST

start_nginx http://127.0.0.1:8923 relatorios
expect "report"                           "307*redir=http%3A%2F%2Fsapl.teste%2Frelatorios%2F1%2Fetiqueta-materia-legislativa%3Fa%3D1%26b%3D2" "$REL?a=1&b=2" "$CHROME_UA" 198.51.100.8
expect "report, HEAD"                     307 $REL "$CHROME_UA" 198.51.100.8 -I
expect "report, POST"                     502 $REL "$CHROME_UA" 198.51.100.8 -X POST
expect "report, Googlebot"                502 $REL "$GOOGLE_UA" 66.249.66.1
expect "document, with reports on"        307 "$PDF" "$CHROME_UA" 198.51.100.8
expect "bill page is not checked"         502 /materia/1 "$CHROME_UA" 198.51.100.8
expect "search is not checked"            502 /materia/pesquisar-materia "$CHROME_UA" 198.51.100.8
expect "API, with reports on"             502 /api/materia/ "$CHROME_UA" 198.51.100.8

docker pause "$ANB" >/dev/null
expect "Anubis hung: report is served"    502 $REL "$CHROME_UA" 198.51.100.8
expect "Anubis hung: document is served"  "200 application/pdf" "$PDF" "$CHROME_UA" 198.51.100.8
docker unpause "$ANB" >/dev/null
[[ "${KEEP:-0}" == 1 ]] || { docker stop -t 1 "$ANB" >/dev/null
expect "Anubis down: document is served"  "200 application/pdf" "$PDF" "$CHROME_UA" 198.51.100.8
expect "Anubis down: report is served"    502 $REL "$CHROME_UA" 198.51.100.8; }

# A central Anubis is reached by Service name; nginx must start without it.
start_nginx http://anubis.invalid:8923
expect "unresolvable Anubis: document is served" "200 application/pdf" "$PDF" "$CHROME_UA" 198.51.100.8

if (( FAILS )); then echo "$FAILS check(s) failed"; exit 1; fi
echo "All checks passed."
