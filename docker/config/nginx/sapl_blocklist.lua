-- sapl_blocklist.lua: Redis-backed early rejection before Gunicorn, mirroring
-- RateLimitMiddleware (sapl/middleware/ratelimit.py). Installed as
-- /usr/lib/lua/sapl_blocklist.lua; blocklist.lua calls check() per request and
-- nginx.conf's init_worker_by_lua_block calls start_refresh().
--
-- Per request:
--   1. IP prefix  — shared dict ip_prefix_blocked (from SET rl:ip_prefix:blocked) → 403
--   2. User-Agent — shared dict ua_blocked (from SET rl:bot:ua:blocked, sha256 of
--                   UA tokens)                                                    → 429
--   3. GET rl:ip:{ip}:blocked (skipped with a session cookie) and, for /api/,
--      rl:api:ns:{ns}:ip:{ip}:blocked, pipelined in one round trip               → 429
-- Locations that set $sapl_rl_bypass 1 (RATE_LIMIT_BYPASS_PATHS) skip all checks.
-- Checks 1–2 use no Redis I/O; the dicts are refreshed every REFRESH_INTERVAL s.
-- Any Redis failure fails open (the request goes on to Django).

local ffi = require("ffi")
local sapl_redis = require("sapl_redis")

local _M = {}

local REFRESH_INTERVAL = 60
local POD_NS = os.getenv("POD_NAMESPACE") or ""
local UA_COUNT_KEY = "__count"

ffi.cdef[[
unsigned char *SHA256(const unsigned char *d, size_t n, unsigned char *md);
]]
local digest_buf = ffi.new("unsigned char[32]")
local sha256_ok = pcall(function() return ffi.C.SHA256 end)

local function sha256_bin(s)
    ffi.C.SHA256(s, #s, digest_buf)
    return ffi.string(digest_buf, 32)
end

local function hex_to_bin(hex)
    if #hex ~= 64 or hex:find("[^%x]") then return nil end
    return (hex:gsub("%x%x", function(h) return string.char(tonumber(h, 16)) end))
end

-- Mirrors _refresh_ip_prefix_blocklist: '203.0.113' and '203.0.113.' become
-- '203.0.113.'; a full IPv4 address is kept as is.
function _M.normalize_prefix(entry)
    local stripped = entry:gsub("%.$", "")
    local _, dots = stripped:gsub("%.", "")
    return dots < 3 and (stripped .. ".") or stripped
end

-- Mirrors _is_ip_prefix_blocked: IPv4 only; anything else has no candidates.
function _M.prefix_candidates(ip)
    local a, b, c, d = ip:match("^(%d+)%.(%d+)%.(%d+)%.(%d+)$")
    if not a then return nil end
    return { a .. ".", a .. "." .. b .. ".", a .. "." .. b .. "." .. c .. ".", ip }
end

-- Mirrors _is_redis_blocked_ua's re.split(r'[\s/;()+,]+', ua).
function _M.ua_tokens(ua)
    local tokens = {}
    for t in ua:gmatch("[^%s/;()+,]+") do tokens[#tokens + 1] = t end
    return tokens
end

local function deny(status)
    ngx.status = status
    if status == 429 then ngx.header["Retry-After"] = "300" end
    ngx.header["Content-Type"] = "application/json"
    ngx.say(status == 403 and '{"detail":"Forbidden."}' or '{"detail":"Too Many Requests"}')
    return ngx.exit(status)
end

function _M.check()
    -- error_page and X-Accel-Redirect (/media-interna/) rerun the access phase;
    -- the original request was already checked.
    if ngx.req.is_internal() then return end
    -- Paths in RATE_LIMIT_BYPASS_PATHS skip the whole middleware in Django.
    if ngx.var.sapl_rl_bypass == "1" then return end

    local ip = ngx.var.remote_addr

    local candidates = _M.prefix_candidates(ip)
    if candidates then
        local dict = ngx.shared.ip_prefix_blocked
        for i = 1, #candidates do
            if dict:get(candidates[i]) then return deny(403) end
        end
    end

    local ua_dict = ngx.shared.ua_blocked
    local ua = ngx.var.http_user_agent
    if ua and sha256_ok and ua_dict:get(UA_COUNT_KEY) then
        local tokens = _M.ua_tokens(ua)
        for i = 1, #tokens do
            if ua_dict:get(sha256_bin(tokens[i])) then return deny(429) end
        end
    end

    -- Django skips rl:ip:{ip}:blocked for authenticated users (_evaluate,
    -- check 2), so a shared NAT IP blocked by anonymous traffic does not lock
    -- out staff. nginx cannot check the session; a request carrying the
    -- session cookie goes on to Django, which blocks it if it is not logged in.
    local check_ip = not ngx.var.cookie_sessionid
    local is_api = ngx.var.uri:sub(1, 5) == "/api/"
    if not check_ip and not is_api then return end

    local red, err = sapl_redis.connect(200)
    if not red then
        ngx.log(ngx.INFO, "blocklist: redis unavailable, failing open: ", err)
        return
    end

    red:init_pipeline()
    red:get("rl:ip:" .. ip .. ":blocked")
    red:get("rl:api:ns:" .. POD_NS .. ":ip:" .. ip .. ":blocked")
    local res
    res, err = red:commit_pipeline()
    if not res then
        red:close()
        ngx.log(ngx.INFO, "blocklist: redis pipeline failed, failing open: ", err)
        return
    end
    sapl_redis.release(red)

    if check_ip and res[1] == "1" then return deny(429) end
    if is_api and res[2] == "1" then return deny(429) end
end

-- Replaces dict's contents with keys; called only after a successful SMEMBERS,
-- so a Redis outage keeps the last known lists.
local function load_dict(dict, keys)
    dict:flush_all()
    for i = 1, #keys do dict:set(keys[i], 1) end
    dict:flush_expired()
end

local function refresh_lists(red)
    local members, err = red:smembers("rl:ip_prefix:blocked")
    if type(members) ~= "table" then return nil, "rl:ip_prefix:blocked: " .. tostring(err) end
    local keys = {}
    for i = 1, #members do keys[i] = _M.normalize_prefix(members[i]) end
    load_dict(ngx.shared.ip_prefix_blocked, keys)

    members, err = red:smembers("rl:bot:ua:blocked")
    if type(members) ~= "table" then return nil, "rl:bot:ua:blocked: " .. tostring(err) end
    keys = {}
    for i = 1, #members do
        local bin = hex_to_bin(members[i]:lower())
        if bin then keys[#keys + 1] = bin end
    end
    if #keys > 0 then keys[#keys + 1] = UA_COUNT_KEY end
    load_dict(ngx.shared.ua_blocked, keys)
    return true
end

local function refresh(premature)
    if premature then return end
    local red, err = sapl_redis.connect(500)
    if not red then
        ngx.log(ngx.WARN, "blocklist refresh skipped: ", err)
    else
        local ok
        ok, err = refresh_lists(red)
        if ok then
            sapl_redis.release(red)
        else
            red:close()
            ngx.log(ngx.WARN, "blocklist refresh failed: ", err)
        end
    end
    local ok
    ok, err = ngx.timer.at(REFRESH_INTERVAL, refresh)
    if not ok then ngx.log(ngx.ERR, "blocklist refresh timer: ", err) end
end

-- The dicts are shared by all workers, so only worker 0 refreshes them.
function _M.start_refresh()
    if sapl_redis.config_error() then
        ngx.log(ngx.ERR, "sapl_redis: ", sapl_redis.config_error(),
                "; Redis blocklist checks disabled")
        return
    end
    if not sha256_ok then
        ngx.log(ngx.ERR, "SHA256 not found in libcrypto; User-Agent blocklist disabled")
    end
    if ngx.worker.id() == 0 then
        ngx.timer.at(0, refresh)
    end
end

_M._hex_to_bin = hex_to_bin

return _M
