-- Neovim's settings for tests/test_h542_two_hosts.py: the ones docs/ACP_EDITORS.md gives a person, read
-- from that page, with the paths of this computer in place of the example's. The rest is Neovim's own.
local editors = vim.env.ACP_EDITORS
vim.opt.runtimepath:prepend(editors .. "/plenary.nvim")
vim.opt.runtimepath:prepend(editors .. "/codecompanion.nvim")
vim.opt.swapfile = false

local page = table.concat(vim.fn.readfile(vim.env.NERVA_PAGE), "\n")
local settings = page:match("```lua\n(.-)\n```")
for example, here in pairs({
  ["/home/you/jarvis-hub/.venv/bin/python"] = vim.env.NERVA_PYTHON,
  ["/home/you/jarvis-hub/scripts/nerva.py"] = vim.env.NERVA_SCRIPT,
  ["/home/you/.config/nerva/admin-token"] = vim.env.NERVA_TOKEN_FILE,
}) do
  local found
  settings, found = settings:gsub(vim.pesc(example), (here:gsub("%%", "%%%%")))
  assert(found == 1, example)
end
assert(load(settings))()

-- What a test reads. Everything it does is typed (tests/support/acp_editors.py).
_G.notices, _G.picks = {}, {}
vim.notify = function(text) table.insert(_G.notices, tostring(text)) end
vim.ui.select = function(items, _, choose)
  _G.picks = items
  _G.pick = function(n) choose(items[n], n) end
end
function _G.screen()
  local chat = require("codecompanion").last_chat()
  return chat and table.concat(vim.api.nvim_buf_get_lines(chat.bufnr, 0, -1, false), "\n") or ""
end
