-- Compact structure snapshot for the pin manager. One call returns every
-- session's windows, focused blocks, and root layout anchors.
local all, err = rex.call("session.attach_all", { event_scope = "session" })
if all == nil then
  error(err or "session.attach_all failed", 0)
end

local function collect_rects(node, out)
  if type(node) ~= "table" then
    return
  end
  if node.block_id ~= nil and type(node.rect) == "table" then
    out[node.block_id] = node.rect
  end
  if type(node.split) == "table" then
    collect_rects(node.split.before, out)
    collect_rects(node.split.after, out)
  end
  if node.before ~= nil or node.after ~= nil then
    collect_rects(node.before, out)
    collect_rects(node.after, out)
  end
end

local out = {}
for _, session in ipairs(all.sessions or {}) do
  local view = rex.call("session.view", { session_id = session.session_id })
  if view ~= nil then
    local windows = {}
    for _, window in ipairs(view.windows or {}) do
      local anchor_id = nil
      local rects = {}
      for _, layer in ipairs(window.layers or {}) do
        if layer.kind == "tiled" then
          local layout = layer.layout or {}
          local split = layout.split
          anchor_id = (type(split) == "table" and split.split_id)
            or layout.split_id
            or layout.block_id
          collect_rects(layout, rects)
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
              rect = rects[block.block_id],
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
