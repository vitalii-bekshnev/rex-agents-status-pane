-- Compact structure snapshot for the pin manager. One call returns every
-- session's windows, focused blocks, and root layout anchors.
local all, err = rex.call("session.attach_all", { event_scope = "session" })
if all == nil then
  error(err or "session.attach_all failed", 0)
end

local out = {}
for _, session in ipairs(all.sessions or {}) do
  local view = rex.call("session.view", { session_id = session.session_id })
  if view ~= nil then
    local windows = {}
    for _, window in ipairs(view.windows or {}) do
      local anchor_id = nil
      for _, layer in ipairs(window.layers or {}) do
        if layer.kind == "tiled" then
          local layout = layer.layout or {}
          anchor_id = layout.split_id or layout.block_id
          if anchor_id ~= nil then
            break
          end
        end
      end
      local blocks = {}
      for _, layer in ipairs(window.layers or {}) do
        for _, block in ipairs(layer.blocks or {}) do
          if block.block_id ~= nil then
            table.insert(blocks, {
              block_id = block.block_id,
              label = block.label,
            })
          end
        end
      end
      table.insert(windows, {
        window_id = window.window_id,
        focused_block_id = window.focused_block_id,
        anchor_id = anchor_id,
        blocks = blocks,
      })
    end
    table.insert(out, {
      session_id = session.session_id,
      active_window_id = view.active_window_id,
      windows = windows,
    })
  end
end
return out
