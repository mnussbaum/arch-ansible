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
