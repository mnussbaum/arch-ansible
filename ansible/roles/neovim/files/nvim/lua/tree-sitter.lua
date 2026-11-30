-- Ansible's YAML files are YAML to tree-sitter; there is no ansible grammar,
-- so without this every one of them asks arborist for a parser that doesn't exist.
vim.treesitter.language.register("yaml", { "yaml.ansible", "ansible" })

require("arborist").setup({
	-- The image builds exactly this list (parsers_headless_install.lua), so it is
	-- the whole startup set; anything else still installs when a file needs it.
	ensure_installed = require("tree_sitter_plugins"),
	install_popular = false,
	ignore = { "startify" },
	-- markdown.lua sets its own list-aware indentexpr
	disable = { indent = { "markdown" } },
})
