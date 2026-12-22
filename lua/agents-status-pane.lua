-- Interactive agents status dashboard for Rex.
--
-- Registers a toggle action that opens a live dashboard pane (split) showing
-- every coding agent running in Rex sessions, grouped into status sections
-- (and by machine when agents span multiple hosts). Selecting or clicking an
-- agent opens its session and tab.

local M = {}

local SHELL = "com.superlogical.terminal.shell"

local function dirname(path)
  return path:match("^(.*)/[^/]+$") or "."
end

local function repo_root()
  local src = debug.getinfo(1, "S").source
  if src:sub(1, 1) == "@" then
    src = src:sub(2)
  end
  return dirname(dirname(src))
end

local function find_block(window, predicate)
  for _, layer in ipairs(window.layers or {}) do
    for _, block in ipairs(layer.blocks or {}) do
      if predicate(block) then
        return block
      end
    end
  end
end

local function find_anchor(view, block_id)
  if block_id ~= nil then
    for _, window in ipairs(view.windows or {}) do
      for _, layer in ipairs(window.layers or {}) do
        for _, block in ipairs(layer.blocks or {}) do
          if block.block_id == block_id then
            return block, window
          end
        end
      end
    end
  end

  local active
  for _, window in ipairs(view.windows or {}) do
    if window.window_id == view.active_window_id then
      active = window
      break
    end
  end
  active = active or (view.windows or {})[1]
  if active == nil then
    return nil, nil
  end

  local focused = find_block(active, function(block)
    return block.block_id == active.focused_block_id
  end)
  if focused ~= nil then
    return focused, active
  end
  return find_block(active, function() return true end), active
end

local function terminal_cwd(session_id, block_id)
  local proc, err = rex.call("block.method", {
    session_id = session_id,
    block_id = block_id,
    method = "process",
  })
  if err ~= nil or type(proc) ~= "table" then
    return nil
  end

  local function cwd_of(process)
    if type(process) == "table" and type(process.cwd) == "string" and process.cwd ~= "" then
      return process.cwd
    end
  end

  local cwd = cwd_of(proc.foreground)
  if cwd == nil then
    for _, ancestor in ipairs(proc.ancestors or {}) do
      cwd = cwd_of(ancestor)
      if cwd ~= nil then
        break
      end
    end
  end
  return cwd or proc.home
end

function M.setup(opts)
  opts = opts or {}
  local root = repo_root()
  local label = opts.label or "agents-status-pane"
  local key = opts.key
  if key == nil then
    key = "shift+cmd+a"
  end
  local side = opts.side or "before"
  if side ~= "before" and side ~= "after" then
    side = "before"
  end
  local ratio = tonumber(opts.ratio) or 0.34
  if ratio < 0.1 then ratio = 0.1 end
  if ratio > 0.9 then ratio = 0.9 end
  local interval = tonumber(opts.interval) or 1.0
  if interval < 0.2 then interval = 0.2 end
  local group_by = opts.group_by or "session"
  local python = opts.python or "python3"
  local script = opts.script or (root .. "/agents-status-pane.py")
  local collector = opts.collector or (root .. "/lua/collect.lua")
  local focus = opts.focus
  if focus == nil then
    focus = true
  end
  local action_name = "agents_status_pane_toggle"

  rex.action{
    name = action_name,
    title = "Toggle Agents Status Pane",
    description = "Show or hide the live agents dashboard beside the current pane.",
    category = "Agents",
    keywords = "agents status dashboard claude grok omp codex pi sessions tabs",
    run = function(ctx, args)
      local session_id = ctx.session_id
      if session_id == nil then
        error("agents-status-pane needs a session", 0)
      end

      local view, verr = rex.session.view{}
      if verr ~= nil then
        error(verr, 0)
      end

      local anchor, window = find_anchor(view, ctx.block_id)
      if anchor == nil or window == nil then
        error("no pane to anchor the agents status pane", 0)
      end

      local pinned_label = label .. ":pinned"
      local existing = find_block(window, function(block)
        return (block.label == label or block.label == pinned_label) and block.block_id ~= nil
      end)
      if existing ~= nil then
        if existing.label == pinned_label then
          return { pinned = existing.block_id }
        end
        local _, cerr = rex.call("block.close", {
          session_id = session_id,
          block_id = existing.block_id,
        })
        if cerr ~= nil then
          error(cerr, 0)
        end
        return { closed = existing.block_id }
      end

      local command = {
        python,
        script,
        "--collector",
        collector,
        "--interval",
        tostring(interval),
        "--group-by",
        group_by,
        "--pane-label",
        label,
        "--side",
        side,
        "--ratio",
        tostring(ratio),
      }
      if ctx.client_id ~= nil and opts.client ~= false then
        table.insert(command, "--client")
        table.insert(command, ctx.client_id)
      end
      if opts.rex ~= nil then
        table.insert(command, "--rex")
        table.insert(command, opts.rex)
      end
      if opts.local_name ~= nil then
        table.insert(command, "--local-name")
        table.insert(command, opts.local_name)
      end

      local cwd = terminal_cwd(session_id, anchor.block_id) or os.getenv("HOME") or "/"
      local share = side == "before" and ratio or (1 - ratio)
      local split, serr = rex.session.new_split{
        anchor_id = anchor.block_id,
        direction = "horizontal",
        side = side,
        ratio = share,
        focus = focus,
        layout = rex.layout.block{
          flavor = SHELL,
          label = label,
          options = {
            cwd = cwd,
            command = command,
          },
        },
      }
      if serr ~= nil then
        error(serr, 0)
      end
      return { block_id = split.block_ids[1], cwd = cwd }
    end,
  }

  if key ~= false then
    rex.bind(key, action_name)
  end
  return M
end

return M
