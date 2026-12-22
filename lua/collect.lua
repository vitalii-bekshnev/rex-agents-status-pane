-- Gather every Rex session, window, and terminal block plus the data the
-- agents status pane needs to detect agents and their status.
--
-- Run directly to inspect the raw data:
--   rex do lua/collect.lua --json

local function trim_process(p)
  if type(p) ~= "table" then
    return nil
  end
  local out = {}
  for _, key in ipairs({ "name", "argv0", "invoked_path", "path", "script", "cwd", "pid" }) do
    if p[key] ~= nil then
      out[key] = p[key]
    end
  end
  return out
end

local function is_terminal_block(block)
  local creator = block.creator_name or ""
  local flavor = block.flavor or ""
  return creator == "com.superlogical.terminal" or flavor:match("^com%.superlogical%.terminal%.") ~= nil
end

local all, attach_err = rex.call("session.attach_all", { event_scope = "session" })
if all == nil then
  error(attach_err or "session.attach_all failed", 0)
end

local server = rex.call("server.status") or {}
local hosts = rex.call("hosts.list") or {}

local out = {
  server = {
    host_id = server.host_id,
  },
  hosts = {},
  sessions = {},
}

for _, host in ipairs(hosts.hosts or {}) do
  table.insert(out.hosts, {
    label = host.label,
    host_id = host.host_id,
    endpoints = host.endpoints,
  })
end

for _, session in ipairs(all.sessions or {}) do
  local view = rex.call("session.view", { session_id = session.session_id })
  local record = {
    session_id = session.session_id,
    label = session.label,
    windows = {},
  }
  if view ~= nil then
    record.active_window_id = view.active_window_id
    for window_index, window in ipairs(view.windows or {}) do
      local anchor_id = nil
      for _, layer in ipairs(window.layers or {}) do
        if layer.kind == "tiled" then
          local layout = layer.layout or {}
          local split = layout.split
          anchor_id = (type(split) == "table" and split.split_id)
            or layout.split_id
            or layout.block_id
          if anchor_id ~= nil then
            break
          end
        end
      end
      local win = {
        window_id = window.window_id,
        label = window.label,
        index = window_index,
        focused_block_id = window.focused_block_id,
        anchor_id = anchor_id,
        blocks = {},
      }
      for _, layer in ipairs(window.layers or {}) do
        for _, block in ipairs(layer.blocks or {}) do
          if is_terminal_block(block) then
            local status = rex.call("block.method", {
              session_id = session.session_id,
              block_id = block.block_id,
              method = "program_status",
            })
            local process = rex.call("block.method", {
              session_id = session.session_id,
              block_id = block.block_id,
              method = "process",
            })
            local title = rex.call("block.method", {
              session_id = session.session_id,
              block_id = block.block_id,
              method = "title",
            })

            local entry = {
              block_id = block.block_id,
              label = block.label,
              flavor = block.flavor,
              creator_name = block.creator_name,
              host_id = block.host_id,
              window_id = window.window_id,
              window_label = window.label,
              window_index = window_index,
              focused = block.block_id == window.focused_block_id,
              layer_kind = layer.kind,
            }
            if type(status) == "table" and type(status.records) == "table" then
              entry.status = status.records
            end
            if type(title) == "table" and title.title ~= nil then
              entry.terminal_title = title.title
            end
            if type(process) == "table" then
              entry.foreground = trim_process(process.foreground)
              if type(process.ancestors) == "table" then
                entry.ancestors = {}
                for _, ancestor in ipairs(process.ancestors) do
                  local trimmed = trim_process(ancestor)
                  if trimmed ~= nil then
                    table.insert(entry.ancestors, trimmed)
                  end
                end
              end
            end
            table.insert(win.blocks, entry)
          end
        end
      end
      table.insert(record.windows, win)
    end
  end
  table.insert(out.sessions, record)
end

return out
