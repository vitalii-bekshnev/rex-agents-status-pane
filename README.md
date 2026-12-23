# rex-agents-status-pane

An interactive agents dashboard for [Rex](https://www.superlogical.com/rex).

It shows coding agents running in Rex sessions (`claude`, `grok`, `omp`, `codex`, `pi`)
with provider icons, live status, session and tab names. Click an agent or select it
and press <kbd>Enter</kbd> to open its session and tab.

Requirements: `python3`, the `rex` CLI, and a Nerd Font (5.0+ recommended).

## Install

1. Clone this repo somewhere, for example `~/Source/rex-agents-status-pane`.
2. Create `~/.config/rex/agents-status-pane.lua`:

   ```lua
   return dofile(os.getenv("HOME") .. "/Source/rex-agents-status-pane/lua/agents-status-pane.lua")
   ```

3. Add to `~/.config/rex/init.lua`:

   ```lua
   require("agents-status-pane").setup{}
   ```

4. Reload Rex config:

   ```sh
   rex config check
   rex config reload
   ```

Open the pane with <kbd>Shift</kbd>+<kbd>Cmd</kbd>+<kbd>A</kbd>, from the command
palette (**Toggle Agents Status Pane**), or with:

```sh
rex do agents_status_pane_toggle
```

## What it shows

- **Sections:** by session by default. `group_by = "status"` or `"machine"` is
  also supported. With multiple machines, sessions are grouped by machine too.
- **Rows:** status icon, provider icon, provider, and tab name. Tabs without an
  agent show a dim `┄`.
- **Tab name:** the agent's current session title when available, otherwise the
  Rex window label.
- **Header:** totals for attention, working, done, and idle agents.
- **Footer:** selected agent details, scroll position, and available shortcuts.

### Status icons

| Icon | Meaning |
| --- | --- |
| `!` | Blocked — needs your input |
| `✗` | Error |
| Spinner | Working |
| `●` | Running (process detected, no status report) |
| `✓` | Done — result not viewed yet |
| `○` | Idle, or done and already viewed |
| `?` | Unknown |

A done agent turns into the gray idle circle after you open its tab, until it
reports a newer done result.

### Provider icons

`claude`, `grok`, `omp`, `codex`, and `pi` are detected from terminal status
reports (OSC 7501) or the foreground process chain.

## Controls

| Input | Action |
| --- | --- |
| <kbd>↑</kbd>/<kbd>↓</kbd>, <kbd>j</kbd>/<kbd>k</kbd> | Move selection |
| Click, <kbd>Enter</kbd> | Open agent/tab |
| Hover | Highlight row |
| Wheel, <kbd>g</kbd>/<kbd>G</kbd> | Scroll / jump to top or bottom |
| Right-click, <kbd>m</kbd>, <kbd>n</kbd> | Menu for row, new tab, new session |
| Drag session or tab row | Reorder sessions or tabs |
| <kbd>p</kbd> | Pin/unpin across all sessions and tabs |
| <kbd>r</kbd> | Refresh now |
| <kbd>q</kbd>/<kbd>Esc</kbd> | Close pane or cancel |

Right-click an empty area for **New session**; a session for **New tab** or
**Close session**; a tab for **New tab** or **Close tab**. Name prompts use a
dim random placeholder; submit empty to use it.

## Pinning

Press <kbd>p</kbd> to show the dashboard in every tab of every session. Pinned
panes stay in place across tab/session switches, and new tabs get one automatically.
Resizing a pinned pane in any tab updates all panes and saves the width. Press
<kbd>p</kbd> again to unpin and remove the extra copies.

State files live under `~/.local/state/rex-agents-status-pane/`
(`$XDG_STATE_HOME/rex-agents-status-pane/`):

- `pin.json` — pinned state and pane width
- `seen.json` — read acknowledgements for done agents

## Remote Control

Opening a session from the dashboard asks Rex.app to select the session/tab.
Enable **Settings → General → Client Info → Remote Control**, or on macOS:

```sh
defaults write com.superlogical.rex rex.client.remoteControl -bool true
```

Without it, the dashboard still focuses the target block and shows a hint.

## Options

Pass options to `setup`:

```lua
require("agents-status-pane").setup{
  key = "shift+cmd+a",       -- toggle key; false disables it
  side = "before",           -- "before" = left, "after" = right
  ratio = 0.34,              -- pane share of the window
  interval = 1.0,            -- refresh interval in seconds
  group_by = "session",      -- "session", "status", or "machine"
  label = "agents-status-pane",
  focus = true,              -- focus the pane when opening
  python = "python3",
  script = nil,              -- override agents-status-pane.py path
  collector = nil,           -- override lua/collect.lua path
  rex = nil,                 -- override the rex executable
  local_name = nil,          -- override this machine's label
  client = true,             -- send client actions to the app
}
```

## Standalone

```sh
python3 agents-status-pane.py --once
python3 agents-status-pane.py --once --group-by status
COLUMNS=30 python3 agents-status-pane.py --once
```

Run `python3 agents-status-pane.py --help` for all flags.
