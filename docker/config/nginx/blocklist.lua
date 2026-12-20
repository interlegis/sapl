-- access_by_lua_file entry point; the checks live in sapl_blocklist.lua
-- (loaded once per worker, unlike this file, which runs on every request).
require("sapl_blocklist").check()
