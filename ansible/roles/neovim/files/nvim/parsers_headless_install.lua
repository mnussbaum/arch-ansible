-- Builds every parser in tree_sitter_plugins into stdpath('data')/site/parser,
-- skipping those already built. pack_init.lua has already put arborist on the
-- runtimepath. Prints how many it built, and exits non-zero if any failed.
local langs = require("tree_sitter_plugins")

-- No startup or on-demand installs of its own: this script installs the list.
-- Native parsers only; tree-sitter.lua says why.
require("arborist").setup({
	install_popular = false,
	automatic_install = false,
	ensure_installed = {},
	prefer_wasm = false,
})

local function built(lang)
	local ok, loaded = pcall(vim.treesitter.language.add, lang)

	return ok and loaded == true
end

local missing = vim.tbl_filter(function(lang)
	return not built(lang)
end, langs)

local results = nil
if #missing > 0 then
	require("arborist.install").install_batch(missing, function(r)
		results = r
	end)
	if not vim.wait(60 * 60 * 1000, function()
		return results ~= nil
	end, 500) then
		io.stderr:write("timed out building tree-sitter parsers\n")
		vim.cmd("cquit 1")
	end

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

io.stdout:write(string.format("built %d of %d tree-sitter parsers\n", #missing, #langs))
vim.cmd("qall!")
