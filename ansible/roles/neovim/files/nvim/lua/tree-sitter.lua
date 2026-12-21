-- Ansible's YAML files are YAML to tree-sitter; there is no ansible grammar,
-- so without this every one of them asks arborist for a parser that doesn't exist.
vim.treesitter.language.register("yaml", { "yaml.ansible", "ansible" })

require("arborist").setup({
	-- The image builds exactly this list (parsers_headless_install.lua), so it is
	-- the whole startup set; anything else still installs when a file needs it.
	ensure_installed = require("tree_sitter_plugins"),
	install_popular = false,
	-- Arch's neovim is built without wasmtime, so it can't load WASM parsers.
	-- Building them first only to discard them makes every install slow.
	prefer_wasm = false,
	-- No tree-sitter grammar exists for systemd units; vim-systemd-syntax
	-- highlights them, so stop asking arborist for a parser every session.
	ignore = { "startify", "systemd" },
	-- markdown.lua sets its own list-aware indentexpr
	disable = { indent = { "markdown" } },
})

local parser_pins = require("parser_pins")

-- An arborist update can move its parser pins, and arborist only builds
-- missing parsers, so rebuild the ones the update left behind.
vim.api.nvim_create_autocmd("PackChanged", {
	callback = function(ev)
		if ev.data.kind == "update" and ev.data.spec.name == "arborist.nvim" then
			parser_pins.rebuild_in_background()
		end
	end,
})

-- TODO: Remove once every home has site/parser-pins.json. Homes made before
-- parsers recorded their pins hold parsers built at unknown pins.
if not vim.uv.fs_stat(parser_pins.record_path()) then
	parser_pins.rebuild_in_background()
end
