-- Tracks the arborist pin each tree-sitter parser was built at, so parsers are
-- rebuilt when an arborist update moves its pins. Arborist itself only builds
-- missing parsers, which leaves built ones behind the queries it ships.
-- init.lua sources every file in this directory, so loading has no side effects.
local M = {}

local lua_dir = vim.fs.dirname(debug.getinfo(1, "S").source:sub(2))
local config_dir = vim.fs.dirname(lua_dir)

local function parser_dir()
	return vim.fn.stdpath("data") .. "/site/parser"
end

-- Lives beside the parsers so the build cache and /etc/skel carry it with them.
function M.record_path()
	return vim.fn.stdpath("data") .. "/site/parser-pins.json"
end

local function read_pins_by_lang()
	local file = io.open(M.record_path(), "r")
	if not file then
		return {}
	end

	local content = file:read("*a")
	file:close()
	local ok, pins_by_lang = pcall(vim.json.decode, content)

	return ok and type(pins_by_lang) == "table" and pins_by_lang or {}
end

-- Unpinned parsers record "", so they rebuild only when missing.
local function current_pin(lang)
	return require("arborist.registry").resolve(lang).revision or ""
end

local function site_built(lang)
	return vim.uv.fs_stat(parser_dir() .. "/" .. lang .. ".so") ~= nil
end

local function loads(lang)
	local ok, loaded = pcall(vim.treesitter.language.add, lang)

	return ok and loaded == true
end

-- Parsers that need building: missing, or built at a pin other than arborist's
-- current one. One that loads from outside the data dir ships with neovim and
-- is left alone.
function M.stale(langs)
	local pins_by_lang = read_pins_by_lang()

	return vim.tbl_filter(function(lang)
		if not site_built(lang) then
			return not loads(lang)
		end

		return pins_by_lang[lang] ~= current_pin(lang)
	end, langs)
end

-- Records the current pin of each attempted parser that built and drops those
-- that failed, so they count as stale next time. errors_by_lang holds only the
-- failures, as arborist's install_batch reports them.
function M.record(langs, errors_by_lang)
	local pins_by_lang = read_pins_by_lang()
	for _, lang in ipairs(langs) do
		pins_by_lang[lang] = not errors_by_lang[lang] and current_pin(lang) or nil
	end

	vim.fn.mkdir(vim.fs.dirname(M.record_path()), "p")
	local file = assert(io.open(M.record_path(), "w"))
	file:write(vim.json.encode(pins_by_lang, { indent = "  ", sort_keys = true }) .. "\n")
	file:close()
end

-- flock's exit code when another rebuild holds the lock.
local LOCK_BUSY = 75

-- Rebuilds stale parsers in a separate headless nvim, since this session's
-- arborist keeps the pins it loaded at startup. Detached so quitting doesn't
-- cut the build short; the lock keeps concurrent sessions to one build.
function M.rebuild_in_background()
	local lock_path = vim.fn.stdpath("state") .. "/parser-rebuild.lock"
	vim.fn.mkdir(vim.fs.dirname(lock_path), "p")
	local cmd = {
		"flock",
		"-n",
		"-E",
		tostring(LOCK_BUSY),
		lock_path,
		"nvim",
		"--headless",
		"-u",
		"NONE",
		"-i",
		"NONE",
		"-c",
		"source " .. lua_dir .. "/pack_init.lua",
		"-c",
		"luafile " .. config_dir .. "/parsers_headless_install.lua",
	}

	vim.notify("Rebuilding tree-sitter parsers in the background", vim.log.levels.INFO)
	vim.system(cmd, { text = true, detach = true }, function(result)
		if result.code == LOCK_BUSY then
			return
		end

		vim.schedule(function()
			if result.code == 0 then
				vim.notify(vim.trim(result.stdout) .. "; restart nvim to use them", vim.log.levels.INFO)
			else
				vim.notify(vim.trim(result.stderr), vim.log.levels.ERROR)
			end
		end)
	end)
end

return M
