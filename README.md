# rex-agents-status-pane

Interactive agents dashboard pane for [Rex](https://www.superlogical.com/rex).

Shows coding agents running in Rex sessions (`claude`, `grok`, `omp`, `codex`,
`pi`) grouped into sections by session, with agent and status icons. If agents
run on more than one machine, sessions are also grouped by machine. Select an
agent and press <kbd>Enter</kbd>, or click it, to open its session and tab.

No dependencies beyond `python3` and the `rex` CLI.

## Reading the pane

The header shows the total agent count and pin state. The next line counts
agents needing attention (blocked or error), active agents (working or running),
completed agents and idle agents. A `?` count appears for unknown states.
Narrow panes use icons for these totals and show **agents / tabs** beside
each session name.

Read each row from left to right as status, provider and tab. Wider panes
add provider names and room for a separate task title. A dim `┄` marks a tab
without an agent. The `▌` marks the selection, even when the mouse hovers
elsewhere. The footer shows the visible row range when scrolling, details for
the selection, and shortcuts that fit the pane. Action messages temporarily
replace the details. **Stale** means the last snapshot is still visible while
the dashboard retries.

## Controls and features

- Live dashboard in a regular Rex terminal split (works on Rex 1.0.x).
- Detects agents from the terminal's Program Status Protocol (OSC 7501),
  falling back to the foreground process chain.
- Actual provider icons via Nerd Fonts: Claude (`cod-claude`), Grok (X logo,
  `cod-twitter` in Nerd Fonts 3.5+), omp (outlined pi, `md-pi`), Codex
  (`cod-openai`), pi (`fae-pi`). Nerd Fonts 3.5 or newer is recommended.
- Status icons: `!` blocked, `✗` error, spinner working, `●` running, `✓` done,
  `○` idle, `?` unknown. A done agent keeps the green `✓` until you open its
  window/tab; once viewed, it is treated as read and shown with the gray idle
  `○` until the agent reports a newer done result.
- Sections by session by default, in Rex tab order. When agents run on more than one machine, each session
  is also grouped by machine. Use `group_by = "status"` for status sections or
  `group_by = "machine"` for machine sections.
- Shows session name, tab name, and status details for the selected agent. The
  tab name comes from the agent's terminal title (its current session name or
  task) when an agent is running, falling back to the agent status title and
  then the Rex window label. The row pointer tracks the agent in the same
  tab as the dashboard pane: it resets when that tab/window gains focus, after
  opening an agent, and after creating a session or tab. Tabs with no agent
  show no pointer rather than pointing at another tab.
- Empty tabs are listed too, so tabs with no agent yet can still be opened,
  reordered, or closed.
- Keyboard and mouse: <kbd>↑</kbd>/<kbd>↓</kbd> or <kbd>j</kbd>/<kbd>k</kbd>
  select, <kbd>Enter</kbd> opens, click opens, hover highlights the row, wheel
  scrolls, <kbd>g</kbd>/<kbd>G</kbd> jumps to top/bottom, <kbd>r</kbd> refreshes,
  <kbd>q</kbd>/<kbd>Esc</kbd> closes.
- Right-click context menu: empty space → **New session**; a session →
  **New tab** or **Close session**; a tab → **New tab** or **Close tab**.
  Press <kbd>m</kbd> for the selected agent’s tab menu or <kbd>n</kbd> for
  a new session. In a menu, use arrows or <kbd>j</kbd>/<kbd>k</kbd> to move,
  <kbd>Enter</kbd> to choose and <kbd>Esc</kbd> to cancel.
  Name prompts show a dim random placeholder; typing clears it and submitting
  empty uses the placeholder. If creation fails, edit the name and retry or
  press <kbd>Esc</kbd> to cancel. Newly created sessions/tabs are opened, selected
  in the Rex app, and focused on their terminal content right away.
- Drag a session header to reorder sessions (with all their tabs); drag a tab
  row within a session to reorder tabs. The highlighted
  destination shows ↑ for before or ↓ for after. Release to move, or press
  <kbd>Esc</kbd> to cancel.
- Pin with <kbd>p</kbd> to show the dashboard in every session and every tab.
  Each tab gets its own persistent pane at the configured side and ratio;
  switching tabs or sessions does not move panes or resize existing splits, and
  new sessions/tabs get one automatically. Resizing the pinned pane in any tab
  updates every other tab/session to the same size and saves that width; new
  tabs reuse it. Switching tabs focuses the tab's
  terminal content automatically; the pinned pane only takes focus when you
  click it. Creating a session or tab through the panel opens and focuses the new
  session/tab immediately. <kbd>p</kbd> again unpins (closes the other copies and
  keeps the current pane as a normal dashboard).
- Refreshes every second; spinner animates locally.

## Install

1. Put this repo somewhere, e.g. `~/Source/rex-agents-status-pane`.
2. Create `~/.config/rex/agents-status-pane.lua` (use your checkout path):

   ```lua
   return dofile(os.getenv("HOME") .. "/Source/rex-agents-status-pane/lua/agents-status-pane.lua")
   ```

3. Add to `~/.config/rex/init.lua`:

   ```lua
   require("agents-status-pane").setup{}
   ```

4. Reload:

   ```sh
   rex config check
   rex config reload
   ```

5. Press <kbd>Shift</kbd>+<kbd>Cmd</kbd>+<kbd>A</kbd> (or run **Toggle Agents
   Status Pane** from the command palette / `rex do agents_status_pane_toggle`).

The toggle opens a split to the left of the focused pane, or closes it if it is
already open in that window.

## Pinning across sessions

Press <kbd>p</kbd> in the dashboard to pin it. The current pane is marked pinned
and copies are added to every tab of every session; a small background manager
keeps one pinned pane in each tab (including newly created sessions and tabs).
 Pinned panes split the window root layout at the configured fraction, so every
 pane gets the same fixed width even in tabs that already contain multiple
 splits. The manager synchronizes their width across every tab and session: drag
 the divider on any pinned pane and the same ratio is applied to all other tabs
 and saved in the pin state, so switching tabs never changes the pane width.
 They are placed once and are never moved on tab or session switches, so
 switching tabs does not make the pane disappear/reappear or resize existing
 panes. The manager keeps terminal content focused on tab switches and after
opening an agent or empty tab, never leaving focus stuck in the pinned panel.
Pinned panes use terminal focus reporting (`CSI ?1004`) to reset their row
pointer to the agent in their own tab whenever that tab gains focus. Press
<kbd>p</kbd> again (or quit the pinned pane) to unpin and remove the copies.

The pin state lives in `~/.local/state/rex-agents-status-pane/pin.json` (or
`$XDG_STATE_HOME/rex-agents-status-pane/pin.json`). Read acknowledgements for
done agents live in `seen.json` in the same directory. Pinned panes use the block
label `<label>:pinned`; the `agents_status_pane_toggle` action leaves an already
pinned pane in place.

## Open behaviour and Remote Control

Clicking or pressing <kbd>Enter</kbd> runs the client action `session.select` with
the agent's session and window (tab). Rex.app only accepts client actions from
the CLI when **Remote Control** is enabled in **Settings → General → Client
Info**. Without it, the dashboard still focuses the block server-side and shows
a message explaining how to enable it.

On macOS the same preference can be enabled from the shell (takes effect
without restarting Rex):

```sh
defaults write com.superlogical.rex rex.client.remoteControl -bool true
```

## Options

Pass options to `setup`:

```lua
require("agents-status-pane").setup{
  key = "shift+cmd+a",       -- toggle key; false disables binding
  side = "before",           -- "before" = left, "after" = right
  ratio = 0.34,              -- share of the window the pane takes
  interval = 1.0,            -- seconds between refreshes
  group_by = "session",      -- "session", "status", or "machine"
  label = "agents-status-pane",
  focus = true,              -- focus the pane when opening
  python = "python3",
  script = "/optional/path/to/agents-status-pane.py",
  collector = "/optional/path/to/lua/collect.lua",
  rex = nil,                 -- override the rex executable
  local_name = nil,          -- override this machine's label
  client = true,             -- pass ctx.client_id as the target app client
}
```

## Agent detection

Agents are detected from `effective_app`/`app` in program status records
(`claude-code`, `grok`, `omp`, `codex`, `pi`, plus aliases), then from the
foreground process and its ancestors (`argv0`, invoked path, name, or script
path such as `pi-coding-agent`).

Status selection uses the root program status record; a blocked child record
overrides a working or idle root so waiting agents surface under **NEEDS
ATTENTION**. Agents with no status record but a live agent process are shown as
`running`.

## Try it standalone

```sh
python3 agents-status-pane.py --once
python3 agents-status-pane.py --once --group-by status
COLUMNS=30 python3 agents-status-pane.py --once
```

Omit `--once` to use the interactive dashboard. Run
`python3 agents-status-pane.py --help` for launch options. Use `--script`
to override the dashboard path for the pin manager and pinned copies.
