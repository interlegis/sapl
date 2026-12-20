-- sapl_redis.lua: Redis connections for nginx Lua (blocklist.lua and the
-- ip_prefix_blocked refresh timer). Installed as /usr/lib/lua/sapl_redis.lua.
--
-- Settings, read once per worker (each needs an `env` line in nginx.conf):
--   REDIS_URL              redis[s]://[[user]:password@]host[:port][/db]
--                          The /db path is ignored, as in Django (settings.py).
--   RATELIMIT_REDIS_DB     DB holding the rl:* keys (default 1).
--   NGINX_REDIS_POOL_SIZE  connections per worker (default 4). With backlog set,
--                          this caps open connections, not only idle ones; extra
--                          requests queue until the timeout and then fail open.

local redis = require("resty.redis")

local _M = {}

local IDLE_TIMEOUT_MS = 10000

local function unescape(s)
    return (s:gsub("%%(%x%x)", function(h) return string.char(tonumber(h, 16)) end))
end

-- Returns a table {ssl, host, connect_host, port, user, password} or nil, err.
function _M.parse_url(url)
    local scheme, rest = url:match("^(rediss?)://(.*)$")
    if not scheme then
        return nil, "unsupported REDIS_URL (expected redis:// or rediss://)"
    end
    rest = rest:gsub("[/?#].*$", "")

    local userinfo, hostport = rest:match("^(.*)@([^@]*)$")
    if not userinfo then hostport = rest end

    local user, password
    if userinfo then
        local u, p = userinfo:match("^([^:]*):(.*)$")
        if u then
            user, password = unescape(u), unescape(p)
        else
            user = unescape(userinfo)
        end
        if user == "" then user = nil end
        if password == "" then password = nil end
    end

    -- nginx sockets take an IPv6 literal in brackets; TLS SNI takes it bare.
    local host, port = hostport:match("^%[(.+)%]:?(%d*)$")
    local connect_host = host and ("[" .. host .. "]")
    if not host then
        host, port = hostport:match("^([^:]+):?(%d*)$")
        connect_host = host
    end
    if not host then
        return nil, "REDIS_URL has no host"
    end

    return {
        ssl      = scheme == "rediss",
        host     = host,
        connect_host = connect_host,
        port     = tonumber(port) or 6379,
        user     = user,
        password = password,
    }
end

local function load_config()
    local c, err = _M.parse_url(os.getenv("REDIS_URL") or "redis://127.0.0.1:6379")
    if not c then return nil, err end

    c.db = tonumber(os.getenv("RATELIMIT_REDIS_DB")) or 1
    c.pool_size = tonumber(os.getenv("NGINX_REDIS_POOL_SIZE")) or 4
    c.opts = {
        pool        = table.concat({"sapl", c.ssl and "s" or "", c.host, c.port,
                                    c.db, c.user or ""}, ":"),
        pool_size   = c.pool_size,
        backlog     = c.pool_size * 4,
        ssl         = c.ssl,
        server_name = c.ssl and c.host or nil,
        ssl_verify  = c.ssl,
    }
    return c
end

local cfg, cfg_err = load_config()

-- Returns a connected client on the rate-limit DB, or nil, err.
-- Give it back with _M.release(red) after a successful exchange; on any error
-- call red:close() instead, so a broken connection never reaches the pool.
function _M.connect(timeout_ms)
    if not cfg then return nil, cfg_err end

    local red = redis:new()
    red:set_timeout(timeout_ms)
    local ok, err = red:connect(cfg.connect_host, cfg.port, cfg.opts)
    if not ok then return nil, "connect: " .. tostring(err) end

    -- A pooled connection is already authenticated and on cfg.db.
    if red:get_reused_times() == 0 then
        if cfg.password then
            if cfg.user then
                ok, err = red:auth(cfg.user, cfg.password)
            else
                ok, err = red:auth(cfg.password)
            end
            if not ok then red:close(); return nil, "auth: " .. tostring(err) end
        end
        if cfg.db ~= 0 then
            ok, err = red:select(cfg.db)
            if not ok then red:close(); return nil, "select: " .. tostring(err) end
        end
    end
    return red
end

function _M.release(red)
    local ok, err = red:set_keepalive(IDLE_TIMEOUT_MS, cfg.pool_size)
    if not ok then red:close() end
    return ok, err
end

function _M.config_error()
    return cfg_err
end

return _M
