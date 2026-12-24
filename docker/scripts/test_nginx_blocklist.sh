#!/usr/bin/env bash
# End-to-end test of the nginx Lua blocklist (sapl_blocklist.lua, sapl_redis.lua)
# against a password-protected Redis, using the same Debian nginx packages as
# docker/Dockerfile and the real nginx.conf / sapl.conf. No Gunicorn runs, so a
# request that passes every check gets 502.
#
#   docker/scripts/test_nginx_blocklist.sh          # run, then remove containers
#   KEEP=1 docker/scripts/test_nginx_blocklist.sh   # leave them up for poking
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CFG="$ROOT/docker/config/nginx"
NET=sapl-blocklist-test
NGX=sapl-blocklist-nginx
RDS=sapl-blocklist-redis
PW='s@cret/x'                       # exercises percent-decoding in REDIS_URL
URL_PW='s%40cret%2Fx'
DB=3                                # not 1, so a hard-coded DB would fail
FAILS=0

cleanup() {
  [[ "${KEEP:-0}" == 1 ]] && return
  docker rm -f "$NGX" "$RDS" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

r() { docker exec "$RDS" redis-cli -a "$PW" --no-auth-warning "$@" >/dev/null; }

start_nginx() {   # $1 = REDIS_URL
  docker exec -e REDIS_URL="$1" -e RATELIMIT_REDIS_DB="$DB" -e NGINX_REDIS_POOL_SIZE=4 \
    -e POD_NAMESPACE=sapl "$NGX" sh -c 'nginx -s stop 2>/dev/null; sleep 0.5; nginx'
  sleep 2         # first blocklist refresh runs at worker start
}

expect() {        # name, expected status, client ip, path, [user agent], [cookie]
  local got
  got=$(docker exec "$NGX" curl -s -o /dev/null -w '%{http_code}' -b "${6:-}" \
        -H "X-Forwarded-For: $3" -A "${5:-Mozilla/5.0}" "http://127.0.0.1$4")
  if [[ "$got" == "$2" ]]; then printf 'ok    %s\n' "$1"
  else printf 'FAIL  %s: expected %s, got %s\n' "$1" "$2" "$got"; FAILS=$((FAILS + 1)); fi
}

cleanup
docker network create "$NET" >/dev/null
docker run -d --name "$RDS" --network "$NET" redis:7-alpine redis-server --requirepass "$PW" >/dev/null
docker run -d --name "$NGX" --network "$NET" debian:bookworm-slim sleep infinity >/dev/null

echo "Installing nginx packages..."
docker exec "$NGX" sh -c 'apt-get update -qq && apt-get install -y -qq --no-install-recommends \
  nginx libnginx-mod-http-geoip2 libnginx-mod-http-ndk libnginx-mod-http-lua libmaxminddb0 \
  gettext-base curl ca-certificates >/dev/null 2>&1'

docker exec "$NGX" sh -c 'mkdir -p /src /etc/nginx/geoip /usr/lib/lua/resty \
  /var/interlegis/sapl/sapl/static; groupadd -f nginx; rm -f /etc/nginx/sites-enabled/*;
  echo x > /var/interlegis/sapl/sapl/static/500.html'
for f in nginx.conf sapl.conf blocklist.lua resty_redis.lua sapl_redis.lua sapl_blocklist.lua; do
  docker cp -q "$CFG/$f" "$NGX:/src/$f"
done
docker cp -q "$ROOT/docker/geoip/GeoLite2-ASN.mmdb" "$NGX:/etc/nginx/geoip/GeoLite2-ASN.mmdb"
# Same steps as docker/Dockerfile and start.sh (start_services).
docker exec "$NGX" sh -c '
  cp /src/nginx.conf /etc/nginx/nginx.conf
  cp /src/blocklist.lua /etc/nginx/blocklist.lua
  cp /src/resty_redis.lua /usr/lib/lua/resty/redis.lua
  cp /src/sapl_redis.lua /src/sapl_blocklist.lua /usr/lib/lua/
  export NGINX_BURST_GENERAL=180 NGINX_BURST_MEDIA=180 NGINX_BURST_API=120 NGINX_BURST_HEAVY=20
  envsubst "\${NGINX_BURST_GENERAL} \${NGINX_BURST_MEDIA} \${NGINX_BURST_API} \${NGINX_BURST_HEAVY}" \
    < /src/sapl.conf > /etc/nginx/conf.d/sapl.conf
  ns=$(awk "/^nameserver/ { print \$2 }" /etc/resolv.conf | tr "\n" " ")
  printf "resolver %s valid=30s ipv6=off;\n" "$ns" > /etc/nginx/conf.d/resolver.conf
  nginx -t -q'

UA_HASH=$(printf EvilBot | sha256sum 2>/dev/null || printf EvilBot | shasum -a 256)
UA_HASH=${UA_HASH%% *}
r -n "$DB" set rl:ip:203.0.113.9:blocked 1
r -n "$DB" set rl:ip:2001:db8::bad:blocked 1
r -n 1     set rl:ip:198.51.100.7:blocked 1          # wrong DB: must be ignored
r -n "$DB" set rl:api:ns:sapl:ip:198.51.100.20:blocked 1
r -n "$DB" sadd rl:ip_prefix:blocked 192.0.2 10.9.8.7
r -n "$DB" sadd rl:bot:ua:blocked "$UA_HASH"

start_nginx "redis://:$URL_PW@$RDS:6379/0"
expect "IP blocked in RATELIMIT_REDIS_DB"     429 203.0.113.9   /materia/
expect "IP blocked only in another DB"        502 198.51.100.7  /materia/
expect "clean IP"                             502 198.51.100.8  /materia/
expect "IP prefix 192.0.2."                   403 192.0.2.44    /materia/
expect "IP prefix entry with full address"    403 10.9.8.7      /materia/
expect "per-tenant API block on /api/"        429 198.51.100.20 /api/materia/
expect "per-tenant API block off /api/"       502 198.51.100.20 /materia/
expect "Redis UA token"                       429 198.51.100.8  /materia/ "Mozilla/5.0 (EvilBot/2.1; +x)"
expect "UA without a matching token"          502 198.51.100.8  /materia/ "Mozilla/5.0 EvilBotX"
expect "IPv6 client"                          502 2001:db8::1   /materia/
expect "IPv6 client blocked"                  429 2001:db8::bad /materia/
expect "blocked IP, session cookie"           502 203.0.113.9   /materia/ "" "sessionid=x"
expect "API tenant block, session cookie"     429 198.51.100.20 /api/materia/ "" "sessionid=x"
expect "IP prefix, session cookie"            403 192.0.2.44    /materia/ "" "sessionid=x"
expect "bypass path /voto-individual/"        502 203.0.113.9   /voto-individual/
expect "bypass path /painel/<pk>/dados"       502 192.0.2.44    /painel/7/dados
expect "bypass path /sessao/<pk>/matordemdia" 502 203.0.113.9   /sessao/7/matordemdia/votnom/1/2
expect "public /sessao/<pk>/resumo"           429 203.0.113.9   /sessao/7/resumo
expect "trap URL reaches Django"              502 198.51.100.8  /wp-login.php
expect "trap URL ending in .env"              502 198.51.100.8  /app/.env
expect "trap URL, blocked IP"                 429 203.0.113.9   /.git/config
expect "/static/ skips the blocklist"         404 203.0.113.9   /static/x.css

echo "Pool: 2000 requests, 50 concurrent, pool size 4..."
docker exec "$RDS" redis-cli -a "$PW" --no-auth-warning config resetstat >/dev/null
# Spread over 200 client IPs so limit_req (per IP) lets the requests reach Lua.
docker exec "$NGX" sh -c 'seq 2000 | xargs -P 50 -I{} sh -c "curl -s -o /dev/null \
  -H \"X-Forwarded-For: 198.51.100.\$(( {} % 200 + 1 ))\" http://127.0.0.1/materia/"'
conns=$(docker exec "$RDS" redis-cli -a "$PW" --no-auth-warning info stats \
        | awk -F: '/total_connections_received/ { print $2 + 0 }')
if (( conns <= 8 )); then echo "ok    pool reused connections ($conns opened)"
else echo "FAIL  pool opened $conns connections"; FAILS=$((FAILS + 1)); fi

r acl setuser rl on '>pw' '~rl:*' +get +smembers +select +auth
start_nginx "redis://rl:pw@$RDS:6379"
expect "ACL user and password"                429 203.0.113.9   /materia/

start_nginx "redis://:wrong@$RDS:6379"
expect "wrong password fails open"            502 203.0.113.9   /materia/

start_nginx "redis://:$URL_PW@$RDS:6379"
docker stop "$RDS" >/dev/null
expect "Redis down fails open"                502 203.0.113.9   /materia/
expect "Redis down keeps cached prefixes"     403 192.0.2.44    /materia/

if (( FAILS )); then echo "$FAILS check(s) failed"; exit 1; fi
echo "All checks passed."
