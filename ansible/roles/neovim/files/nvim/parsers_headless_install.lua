-- Builds the parsers in tree_sitter_plugins into stdpath('data')/site/parser
-- that are missing or behind arborist's pins (parser_pins.lua), skipping the
-- rest. pack_init.lua has already put arborist on the runtimepath. Prints how
-- many it built, and exits non-zero if any failed.
local langs = require("tree_sitter_plugins")
local parser_pins = require("parser_pins")

-- No startup, on-demand or scheduled installs of its own: this script installs
-- the list. Native parsers only; tree-sitter.lua says why.
require("arborist").setup({
	install_popular = false,
	automatic_install = false,
	ensure_installed = {},
	update_cadence = "manual",
	prefer_wasm = false,
})

local stale = parser_pins.stale(langs)

local results = nil
if #stale > 0 then
	require("arborist.install").install_batch(stale, function(r)
		results = r
	end)
	if not vim.wait(60 * 60 * 1000, function()
		return results ~= nil
	end, 500) then
		io.stderr:write("timed out building tree-sitter parsers\n")
		vim.cmd("cquit 1")
	end

	parser_pins.record(stale, results)

	local failed = {}
	for lang, err in pairs(results) do
		if err then
			table.insert(failed, lang .. ": " .. tostring(err))
		end
	end
	if #failed > 0 then
		table.sort(failed)
		io.stderr:write("failed to build tree-sitter parsers:\n" .. table.concat(failed, "\n") .. "\n")
		vim.cmd("cquit 1")
	end
end

io.stdout:write(string.format("built %d of %d tree-sitter parsers\n", #stale, #langs))
vim.cmd("qall!")
