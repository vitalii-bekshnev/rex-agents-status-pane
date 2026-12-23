#!/usr/bin/env python3
"""Interactive agents status dashboard for Rex. Python stdlib only.

Background data comes from lua/collect.lua, run through `rex do`.
"""

import argparse
import json
import os
import plistlib
import random
import re
import select
import shutil
import socket
import subprocess
import sys
import termios
import time
import tty
import unicodedata

try:
    import fcntl
except ImportError:  # non-POSIX fallback
    fcntl = None
from collections import Counter

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"

CLEAR = "\033[H"
ALT_SCREEN_ON = "\033[?1049h"
ALT_SCREEN_OFF = "\033[?1049l"
CURSOR_HIDE = "\033[?25l"
CURSOR_SHOW = "\033[?25h"
MOUSE_ON = "\033[?1003h\033[?1006h"
MOUSE_OFF = "\033[?1006l\033[?1003l"
FOCUS_ON = "\033[?1004h"
FOCUS_OFF = "\033[?1004l"
SELECT_BG = "\033[48;5;23m"
HOVER_BG = "\033[48;5;237m"
DROP_BG = "\033[48;5;24m"
DEFAULT_PANE_LABEL = "agents-status-pane"
PINNED_LABEL_SUFFIX = ":pinned"

FG = {
    "reset": "",
    "bold": BOLD,
    "dim": DIM,
    "orange": "\033[38;5;208m",
    "violet": "\033[38;5;141m",
    "green": "\033[38;5;114m",
    "blue": "\033[38;5;75m",
    "yellow": "\033[38;5;220m",
    "red": "\033[38;5;203m",
    "bright_red": "\033[38;5;196m",
    "amber": "\033[38;5;214m",
    "cyan": "\033[38;5;80m",
    "gray": "\033[38;5;244m",
    "white": "\033[38;5;255m",
}

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

AGENTS = {
    # Actual provider marks from Nerd Fonts: cod-claude, X/Grok logo
    # (cod-twitter in Nerd Fonts 3.5), outlined pi for omp, cod-openai for
    # Codex, and the pi mark for pi.
    "claude": {"name": "claude", "icon": "\uec82", "color": "orange"},
    "grok": {"name": "grok", "icon": "\ueb72", "color": "violet"},
    "omp": {"name": "omp", "icon": "\U000f03ff", "color": "green"},
    "codex": {"name": "codex", "icon": "\uec81", "color": "blue"},
    "pi": {"name": "pi", "icon": "\ue22c", "color": "yellow"},
}
UNKNOWN_AGENT = {"name": "agent", "icon": "◆", "color": "gray"}

AGENT_ALIASES = {
    "claude": "claude",
    "claude-code": "claude",
    "claude_code": "claude",
    "claudecode": "claude",
    "grok": "grok",
    "grok-cli": "grok",
    "omp": "omp",
    "oh-my-pi": "omp",
    "oh-my-pi/omp": "omp",
    "codex": "codex",
    "codex-cli": "codex",
    "openai-codex": "codex",
    "pi": "pi",
    "pi-coding-agent": "pi",
    "pi-coding-agent/cli": "pi",
}

STATUS = {
    "blocked": {"section": "attention", "icon": "!", "color": "red", "label": "blocked"},
    "error": {"section": "attention", "icon": "✗", "color": "bright_red", "label": "error"},
    "working": {"section": "working", "icon": None, "color": "amber", "label": "working"},
    "running": {"section": "working", "icon": "●", "color": "cyan", "label": "running"},
    "done": {"section": "done", "icon": "✓", "color": "green", "label": "done"},
    "idle": {"section": "idle", "icon": "○", "color": "gray", "label": "idle"},
    "unknown": {"section": "other", "icon": "?", "color": "gray", "label": "unknown"},
}
SECTION_TITLES = {
    "attention": "NEEDS ATTENTION",
    "working": "WORKING",
    "done": "DONE",
    "idle": "IDLE",
    "other": "OTHER",
}
SECTION_ORDER = ["attention", "working", "done", "idle", "other"]
SECTION_COLORS = {
    "attention": "red",
    "working": "amber",
    "done": "green",
    "idle": "gray",
    "other": "gray",
}

KNOWN_STATES = set(STATUS.keys()) - {"unknown"}
STATE_PRIORITY = {"blocked": 5, "error": 4, "working": 3, "done": 2, "idle": 1}
GENERIC_WINDOW_LABEL = re.compile(r"^Window [0-9a-fA-F]{8}$")

CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")


def style(names):
    codes = []
    if isinstance(names, str):
        names = names.split()
    for name in names or ():
        if not name:
            continue
        code = FG.get(name, name)
        if code:
            codes.append(code)
    return "".join(codes)


def sanitize(text):
    if text is None:
        return ""
    text = ANSI_RE.sub("", str(text))
    text = CONTROL_RE.sub(" ", text)
    return " ".join(text.split())


def char_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def text_width(text):
    return sum(char_width(ch) for ch in text)


def fit_text(text, width):
    if width <= 0:
        return ""
    if text_width(text) <= width:
        return text
    if width == 1:
        return "…"
    out = []
    used = 0
    limit = width - 1
    for ch in text:
        w = char_width(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def parts_width(parts, width):
    width = max(1, width)
    used = 0
    for _, text in parts:
        if not text:
            continue
        room = width - used
        if room <= 0:
            break
        clipped = fit_text(text, room)
        used += text_width(clipped)
        if clipped != text:
            break
    return used


def render_parts(parts, width, base_style=""):
    """Render [(style_names, text)] clipped to width without ANSI bleed."""
    width = max(1, width)
    out = []
    used = 0
    for names, text in parts:
        if not text:
            continue
        room = width - used
        if room <= 0:
            break
        clipped = fit_text(text, room)
        st = base_style + style(names)
        if st:
            out.append(st + clipped + RESET)
        else:
            out.append(clipped)
        used += text_width(clipped)
        if clipped != text:
            break
    return "".join(out)


def render_padded(parts, width, base_style=""):
    rendered = render_parts(parts, width, base_style=base_style)
    if base_style:
        used = parts_width(parts, width)
        if used < width:
            rendered += base_style + (" " * (width - used)) + RESET
    return rendered


def aligned(label, trailing, width, fill=" "):
    """Reserve the trailing field before clipping the label."""
    names, text = label
    room = width - text_width(trailing[1])
    if room < 2:
        return [label]
    clipped = fit_text(text, room - 1)
    return [(names, clipped), ("gray", fill * (room - text_width(clipped))), trailing]


def basename(value):
    if not value:
        return ""
    value = str(value).strip()
    if value.startswith("-"):
        value = value[1:]
    return value.replace("\\", "/").rsplit("/", 1)[-1].lower()


def map_agent_app(value):
    if not value:
        return None
    key = str(value).strip().lower()
    if key in AGENT_ALIASES:
        return AGENT_ALIASES[key]
    for suffix in ("-cli", "-code"):
        if key.endswith(suffix) and key[: -len(suffix)] in AGENT_ALIASES:
            return AGENT_ALIASES[key[: -len(suffix)]]
    return None


def map_agent_process(proc):
    if not isinstance(proc, dict):
        return None
    candidates = [
        proc.get("argv0"),
        basename(proc.get("invoked_path")),
        basename(proc.get("path")),
        proc.get("name"),
    ]
    for raw in candidates:
        if not raw:
            continue
        s = str(raw).strip().lower()
        if s.startswith("-"):
            s = s[1:]
        base = s.replace("\\", "/").rsplit("/", 1)[-1]
        if base in AGENT_ALIASES:
            return AGENT_ALIASES[base]
        for prefix, agent in (
            ("claude", "claude"),
            ("grok", "grok"),
            ("omp", "omp"),
            ("codex", "codex"),
            ("pi", "pi"),
        ):
            if base == prefix or base.startswith(prefix + "-") or base.startswith(prefix + "_"):
                return agent
    script = str(proc.get("script") or "").lower().replace("\\", "/")
    if "pi-coding-agent" in script or "/@earendil-works/pi/" in script:
        return "pi"
    if "/.grok/" in script or "xai-grok" in script:
        return "grok"
    return None


def normalize_state(value):
    value = str(value or "").strip().lower()
    if value in KNOWN_STATES:
        return value
    return "idle"


def effective_status(records):
    if not records:
        return None, None
    root = None
    for rec in records:
        if not rec.get("id"):
            root = rec
            break
    blocked = [r for r in records if normalize_state(r.get("state")) == "blocked"]
    working = [r for r in records if normalize_state(r.get("state")) == "working"]
    if blocked:
        if root is not None and normalize_state(root.get("state")) == "blocked":
            return "blocked", root
        return "blocked", blocked[0]
    if root is not None:
        state = normalize_state(root.get("state"))
        # A worker still running means the agent is working, even if the root
        # record sits idle at a prompt.
        if state == "idle" and working:
            return "working", working[0]
        return state, root
    best = None
    best_rank = -1
    for rec in records:
        rank = STATE_PRIORITY.get(normalize_state(rec.get("state")), 0)
        if rank > best_rank:
            best = rec
            best_rank = rank
    return normalize_state(best.get("state")), best


def agent_from_records(records):
    for rec in records:
        agent = map_agent_app(rec.get("effective_app")) or map_agent_app(rec.get("app"))
        if agent:
            return agent
    return None


def window_tab_title(window, block, rec=None):
    # An agent sets the terminal title to its session name/topic. Prefer that
    # over a Rex window label (including auto-generated names like "tab-205a")
    # so agent rows always show what the agent is working on.
    title = sanitize(block.get("terminal_title"))
    if title:
        return title
    record_title = sanitize((rec or {}).get("title"))
    if record_title:
        return record_title
    label = sanitize(window.get("label"))
    if label and not GENERIC_WINDOW_LABEL.match(label):
        return label
    if label:
        return label
    return "tab %s" % (window.get("index") or "?")


def analyze_block(session, window, block, machine, session_index=0):
    records = block.get("status") or []
    if not isinstance(records, list):
        records = []
    foreground = block.get("foreground")
    ancestors = block.get("ancestors") or []

    agent = agent_from_records(records)
    if agent is None:
        agent = map_agent_process(foreground)
    if agent is None:
        for proc in ancestors:
            agent = map_agent_process(proc)
            if agent:
                break
    if agent is None:
        return None

    state, rec = effective_status(records)
    if state is None:
        if map_agent_process(foreground):
            state = "running"
        else:
            state = "unknown"
        rec = {}

    info = AGENTS.get(agent, UNKNOWN_AGENT)
    status_info = STATUS.get(state, STATUS["unknown"])
    kind = sanitize(rec.get("kind"))
    progress = rec.get("progress")
    msg = sanitize(rec.get("msg"))
    record_title = sanitize(rec.get("title"))

    session_label = sanitize(session.get("label")) or session.get("session_id", "")
    tab = window_tab_title(window, block, rec)
    display_session = session_label or "session"
    return {
        "key": "%s|%s|%s" % (session.get("session_id"), window.get("window_id"), block.get("block_id")),
        "agent": agent,
        "agent_name": info["name"],
        "agent_icon": info["icon"],
        "agent_color": info["color"],
        "state": state,
        "section": status_info["section"],
        "status_label": status_info["label"],
        "status_color": status_info["color"],
        "kind": kind,
        "progress": progress,
        "msg": msg,
        "record_title": record_title,
        "updated_at": rec.get("updated_at"),
        "session_id": session.get("session_id"),
        "session_label": display_session,
        "session_index": session_index,
        "window_id": window.get("window_id"),
        "window_label": sanitize(window.get("label")),
        "window_index": window.get("index") or 0,
        "block_id": block.get("block_id"),
        "tab": tab,
        "terminal_title": sanitize(block.get("terminal_title")),
        "host_id": block.get("host_id"),
        "machine": machine,
    }


def status_text(agent):
    state = agent.get("state") or "unknown"
    if state == "blocked":
        if agent.get("kind"):
            return "blocked (%s)" % agent["kind"]
        return "blocked"
    if state == "working":
        progress = agent.get("progress")
        if isinstance(progress, int):
            return "working %d%%" % progress
        return "working"
    return agent.get("status_label") or state


def status_icon(agent, frame):
    state = agent.get("state") or "unknown"
    info = STATUS.get(state, STATUS["unknown"])
    if info["icon"] is None:
        return SPINNER[frame % len(SPINNER)]
    return info["icon"]


def random_name(prefix):
    return "%s-%04x" % (prefix, random.randrange(0x1000, 0x10000))


def display_line_key(line):
    kind = line.get("type")
    if kind == "agent":
        return line["agent"].get("key")
    if kind == "empty_window":
        return line.get("key")
    if kind == "section" and line.get("session_id"):
        return "session|" + line["session_id"]
    if kind == "machine" and line.get("session_id"):
        return "machine|%s|%s" % (line["session_id"], line.get("title"))
    return None


def clean_error(text):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return "command failed"
    msg = lines[-1]
    if msg.startswith("Error: "):
        msg = msg[len("Error: "):]
    return msg


def pin_state_path():
    override = os.environ.get("REX_AGENTS_STATUS_PIN_STATE")
    if override:
        return override
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return os.path.join(base, "rex-agents-status-pane", "pin.json")


def read_pin_state(path=None):
    path = path or pin_state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def write_pin_state(state, path=None):
    path = path or pin_state_path()
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def seen_state_path():
    override = os.environ.get("REX_AGENTS_STATUS_SEEN_STATE")
    if override:
        return override
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return os.path.join(base, "rex-agents-status-pane", "seen.json")


def app_state_path():
    return os.environ.get("REX_AGENTS_APP_PLIST") or os.path.join(
        os.path.expanduser("~"), "Library", "Preferences", "com.superlogical.rex.plist"
    )


def active_app_session_id():
    try:
        with open(app_state_path(), "rb") as fh:
            prefs = plistlib.load(fh)
    except Exception:
        return None
    value = prefs.get("Workspace.lastFocusedSession")
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return None
    if isinstance(value, dict):
        session_id = value.get("sessionID")
        if isinstance(session_id, str) and session_id:
            return session_id
    return None


def read_seen_state(path=None):
    path = path or seen_state_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    seen = data.get("seen") if isinstance(data, dict) else None
    return seen if isinstance(seen, dict) else {}


def update_seen_state(updates, path=None):
    if not updates:
        return
    path = path or seen_state_path()
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    lock_path = path + ".lock"
    lock_fh = None
    try:
        lock_fh = open(lock_path, "a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            except OSError:
                pass
        seen = read_seen_state(path)
        changed = False
        for key, stamp in updates.items():
            if seen.get(key) != stamp:
                seen[key] = stamp
                changed = True
        if not changed:
            return
        if len(seen) > 500:
            seen = dict(list(seen.items())[-400:])
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"seen": seen}, fh, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        pass
    finally:
        if lock_fh is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            lock_fh.close()


def apply_seen_state(agents, seen):
    for agent in agents:
        if agent.get("state") != "done":
            continue
        stamp = str(agent.get("updated_at") or "")
        if seen.get(agent.get("key")) != stamp:
            continue
        agent["raw_state"] = "done"
        agent["read"] = True
        info = STATUS["idle"]
        agent["state"] = "idle"
        agent["section"] = info["section"]
        agent["status_label"] = info["label"]
        agent["status_color"] = info["color"]


def mark_viewed_agents_seen(raw, agents, path=None, app_session_id=None):
    app_session = app_session_id or active_app_session_id()
    if not app_session:
        return
    viewed_window = None
    for session in raw.get("sessions") or []:
        if session.get("session_id") == app_session:
            viewed_window = session.get("active_window_id")
            break
    if not viewed_window:
        return
    updates = {}
    for agent in agents:
        if agent.get("state") != "done":
            continue
        if agent.get("session_id") != app_session:
            continue
        if agent.get("window_id") != viewed_window:
            continue
        updates[agent["key"]] = str(agent.get("updated_at") or "")
    if updates:
        update_seen_state(updates, path)


def snapshot_cache_path():
    override = os.environ.get("REX_AGENTS_STATUS_CACHE")
    if override:
        return override
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return os.path.join(base, "rex-agents-status-pane", "snapshot.json")


def read_snapshot_cache(path, max_age):
    if not path or max_age <= 0:
        return None
    try:
        age = time.time() - os.stat(path).st_mtime
        if age > max_age:
            return None
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def write_snapshot_cache(path, data):
    if not path:
        return
    directory = os.path.dirname(path) or "."
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def process_alive(pid):
    try:
        os.kill(int(pid), 0)
    except Exception:
        return False
    return True


class RexClient:
    def __init__(self, rex_path):
        self.rex_path = rex_path

    def run(self, args, timeout=5.0):
        try:
            return subprocess.run(
                [self.rex_path] + args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout,
            )
        except Exception:
            return None

    def json_call(self, args, timeout=6.0):
        proc = self.run(args, timeout=timeout)
        if proc is None:
            return None, "rex command failed"
        if proc.returncode != 0:
            return None, clean_error(proc.stderr or proc.stdout)
        try:
            return json.loads(proc.stdout or "null"), None
        except Exception as exc:
            return None, str(exc)

    def list_sessions(self):
        data, err = self.json_call(["ls", "--json"], timeout=5.0)
        if data is None:
            return [], err
        return data.get("sessions") or [], None

    def session_view(self, session_id):
        return self.json_call(["api", "call", "-s", session_id, "session.view"])

    def call(self, session_id, method, args):
        command = ["api", "call"]
        if session_id:
            command += ["-s", session_id]
        command.append(method)
        if args is not None:
            command.append(json.dumps(args))
        return self.json_call(command)

    def rename_block(self, session_id, block_id, label):
        return self.run(
            ["block", "rename", block_id, label, "-s", session_id], timeout=4.0
        )

    def close_block(self, session_id, block_id):
        return self.run(["block", "close", block_id, "-s", session_id], timeout=4.0)


def iter_window_blocks(view, windows=None):
    for window in windows if windows is not None else (view.get("windows") or []):
        for layer in window.get("layers") or []:
            for block in layer.get("blocks") or []:
                yield window, block
        for block in window.get("blocks") or []:
            yield window, block


def find_block_in_view(view, block_id):
    for window, block in iter_window_blocks(view):
        if block.get("block_id") == block_id:
            return window, block
    return None, None


def active_window_of(view):
    windows = view.get("windows") or []
    if not windows:
        return None
    active_id = view.get("active_window_id")
    for window in windows:
        if window.get("window_id") == active_id:
            return window
    return windows[0]


def find_anchor_block(window):
    if not window:
        return None
    focused = window.get("focused_block_id")
    for _, block in iter_window_blocks({"windows": [window]}):
        if block.get("block_id") == focused:
            return block
    for _, block in iter_window_blocks({"windows": [window]}):
        if block.get("block_id"):
            return block
    return None


def pinned_block_label(launch):
    label = launch.get("pane_label") or DEFAULT_PANE_LABEL
    return label + PINNED_LABEL_SUFFIX


def pin_ratio_from_state(state, fallback=0.34):
    launch = state.get("launch") or {}
    value = state.get("ratio", launch.get("ratio", fallback))
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        ratio = float(fallback)
    return max(0.1, min(0.9, ratio))


def find_block_rect(node, block_id):
    if not isinstance(node, dict):
        return None
    if node.get("block_id") == block_id:
        rect = node.get("rect")
        if isinstance(rect, list) and len(rect) >= 3:
            return rect
        return None
    split = node.get("split")
    if isinstance(split, dict):
        for key in ("before", "after"):
            rect = find_block_rect(split.get(key), block_id)
            if rect is not None:
                return rect
    for key in ("before", "after"):
        rect = find_block_rect(node.get(key), block_id)
        if rect is not None:
            return rect
    return None


def window_block_rect(window, block_id):
    if not block_id:
        return None
    for layer in window.get("layers") or []:
        if layer.get("kind") != "tiled":
            continue
        rect = find_block_rect(layer.get("layout") or {}, block_id)
        if rect is not None:
            return rect
    return None


def update_pin_ratio(panel_ratio, path=None):
    try:
        ratio = float(panel_ratio)
    except (TypeError, ValueError):
        return
    ratio = max(0.1, min(0.9, ratio))
    state = read_pin_state(path)
    if not state.get("pinned"):
        return
    current = pin_ratio_from_state(state, ratio)
    if abs(current - ratio) < 0.005:
        return
    rounded = round(ratio, 4)
    state["ratio"] = rounded
    launch = state.get("launch")
    if isinstance(launch, dict):
        launch["ratio"] = rounded
        state["launch"] = launch
    state["updated"] = time.time()
    write_pin_state(state, path)


def launch_command(launch):
    python = launch.get("python") or sys.executable or "python3"
    script = launch.get("script") or os.path.abspath(__file__)
    collector = launch.get("collector") or os.path.join(
        os.path.dirname(script), "lua", "collect.lua"
    )
    command = [
        python,
        script,
        "--collector",
        collector,
        "--interval",
        str(launch.get("interval", 1.0)),
        "--group-by",
        launch.get("group_by", "session"),
        "--pane-label",
        launch.get("pane_label") or DEFAULT_PANE_LABEL,
        "--side",
        launch.get("side", "before"),
        "--ratio",
        str(launch.get("ratio", 0.34)),
    ]
    if launch.get("client"):
        command += ["--client", launch["client"]]
    if launch.get("rex"):
        command += ["--rex", launch["rex"]]
    if launch.get("local_name"):
        command += ["--local-name", launch["local_name"]]
    return command


def window_root_anchor(window):
    if window.get("anchor_id"):
        return window.get("anchor_id")
    for layer in window.get("layers") or []:
        if layer.get("kind") != "tiled":
            continue
        layout = layer.get("layout") or {}
        split = layout.get("split")
        anchor_id = (
            split.get("split_id")
            if isinstance(split, dict)
            else None
        ) or layout.get("split_id") or layout.get("block_id")
        if anchor_id:
            return anchor_id
    block = find_anchor_block(window)
    return block.get("block_id") if block else None


def ensure_pinned_in_window(rex, session_id, window, launch):
    label = pinned_block_label(launch)
    pinned = [
        block
        for _, block in iter_window_blocks({"windows": [window]})
        if block.get("label") == label and block.get("block_id")
    ]
    if pinned:
        for block in pinned[1:]:
            rex.close_block(session_id, block["block_id"])
        return pinned[0]["block_id"], False

    anchor_id = window_root_anchor(window)
    if anchor_id is None:
        return None, False
    side = launch.get("side", "before")
    if side != "after":
        side = "before"
    ratio = float(launch.get("ratio", 0.34) or 0.34)
    ratio = max(0.1, min(0.9, ratio))
    share = ratio if side == "before" else 1.0 - ratio
    cwd = launch.get("cwd") or os.path.expanduser("~")
    layout = {
        "block": {
            "flavor": "com.superlogical.terminal.shell",
            "label": label,
            "options": {"cwd": cwd, "command": launch_command(launch)},
        }
    }
    result, err = rex.call(
        session_id,
        "session.new_split",
        {
            "session_id": session_id,
            "anchor_id": anchor_id,
            "direction": "horizontal",
            "side": side,
            "ratio": share,
            "focus": False,
            "layout": layout,
        },
    )
    block_id = None
    if isinstance(result, dict) and result.get("block_ids"):
        block_id = result["block_ids"][0]
    return block_id, True


def block_is_pinned(block, pinned_label):
    label = block.get("label") or ""
    return label == pinned_label or label.endswith(":pinned")


def window_pinned_ratio(window, pinned_label):
    pinned_block = None
    for _, block in iter_window_blocks({"windows": [window]}):
        if block.get("block_id") and block_is_pinned(block, pinned_label):
            pinned_block = block
            break
    if pinned_block is None:
        return None
    rect = pinned_block.get("rect")
    if not (isinstance(rect, list) and len(rect) >= 3):
        rect = window_block_rect(window, pinned_block.get("block_id"))
    if isinstance(rect, list) and len(rect) >= 3:
        try:
            return float(rect[2])
        except (TypeError, ValueError):
            return None
    return None


def resize_pinned_in_window(rex, session_id, window, blocks, pinned_label, launch, ratio):
    pinned_block = None
    other_block = None
    for block in blocks:
        block_id = block.get("block_id")
        if not block_id:
            continue
        if block_is_pinned(block, pinned_label):
            if pinned_block is None:
                pinned_block = block
        elif other_block is None:
            other_block = block
    if pinned_block is None or other_block is None:
        return
    side = launch.get("side", "before")
    if side != "after":
        before_id = pinned_block["block_id"]
        after_id = other_block["block_id"]
        split_ratio = ratio
    else:
        before_id = other_block["block_id"]
        after_id = pinned_block["block_id"]
        split_ratio = 1.0 - ratio
    rex.call(
        session_id,
        "session.resize_pane",
        {
            "session_id": session_id,
            "direction": "horizontal",
            "before_block_id": before_id,
            "after_block_id": after_id,
            "ratio": max(0.01, min(0.99, split_ratio)),
        },
    )


def sync_pinned_view(
    rex,
    session_id,
    view,
    launch,
    active_seen=None,
    focus_memory=None,
    mismatch_since=None,
    force_resize=False,
):
    active_id = view.get("active_window_id")
    if active_seen is not None:
        previous = active_seen.get(session_id)
        active_seen[session_id] = active_id
    else:
        previous = active_id
    first_seen = previous is None
    active_changed = previous is not None and previous != active_id
    if focus_memory is None:
        focus_memory = {}
    if mismatch_since is None:
        mismatch_since = {}
    pinned_label = pinned_block_label(launch)
    target_ratio = pin_ratio_from_state({"launch": launch})

    for window in view.get("windows") or []:
        window_id = window.get("window_id")
        if not window_id:
            continue
        blocks = [
            block
            for _, block in iter_window_blocks({"windows": [window]})
            if block.get("block_id")
        ]
        non_pinned = [
            block["block_id"]
            for block in blocks
            if not block_is_pinned(block, pinned_label)
        ]
        focus = window.get("focused_block_id")
        mem_key = (session_id, window_id)
        if focus and focus in non_pinned:
            focus_memory[mem_key] = focus
        created_pinned_id, created = ensure_pinned_in_window(
            rex, session_id, window, launch
        )
        if created and created_pinned_id:
            # A freshly created window may still be settling its layout, so a
            # new split can come up at Rex's default ratio. Normalize it before
            # the new pane reports that transient size as the canonical ratio.
            blocks = blocks + [{"block_id": created_pinned_id, "label": pinned_label}]
            if non_pinned:
                resize_pinned_in_window(
                    rex,
                    session_id,
                    window,
                    blocks,
                    pinned_label,
                    launch,
                    target_ratio,
                )

        pinned_block = next(
            (block for block in blocks if block_is_pinned(block, pinned_label)),
            None,
        )
        if pinned_block is not None and non_pinned:
            ratio_key = (session_id, window_id)
            rect = pinned_block.get("rect")
            if not (isinstance(rect, list) and len(rect) >= 3):
                rect = window_block_rect(window, pinned_block.get("block_id"))
            width = float(rect[2]) if isinstance(rect, list) and len(rect) >= 3 else None
            if width is not None:
                if abs(width - target_ratio) > 0.005:
                    now = time.monotonic()
                    since = mismatch_since.get(ratio_key)
                    if since is None:
                        ratio_key_since = now
                        mismatch_since[ratio_key] = ratio_key_since
                    if force_resize or (since is not None and now - since >= 0.8):
                        resize_pinned_in_window(
                            rex,
                            session_id,
                            window,
                            blocks,
                            pinned_label,
                            launch,
                            target_ratio,
                        )
                        mismatch_since.pop(ratio_key, None)
                else:
                    mismatch_since.pop(ratio_key, None)

        if window_id != active_id:
            continue
        should_focus = first_seen or active_changed
        if not should_focus:
            continue
        if focus and focus in non_pinned:
            continue
        target = focus_memory.get(mem_key)
        if target not in non_pinned:
            target = non_pinned[0] if non_pinned else None
        if target and focus != target:
            rex.call(
                session_id,
                "session.focus_block",
                {"session_id": session_id, "block_id": target},
            )


def sync_pinned_session(
    rex,
    session_id,
    launch,
    active_seen=None,
    focus_memory=None,
    mismatch_since=None,
    force_resize=False,
):
    view, err = rex.session_view(session_id)
    if view is None:
        return
    sync_pinned_view(
        rex,
        session_id,
        view,
        launch,
        active_seen,
        focus_memory,
        mismatch_since,
        force_resize,
    )


def sync_all_pinned(
    rex,
    launch,
    active_seen=None,
    sync_script=None,
    focus_memory=None,
    mismatch_since=None,
    force_resize=False,
    state_path=None,
    ratio_tracker=None,
):
    snapshot = None
    if sync_script:
        snapshot, err = rex.json_call(["do", sync_script], timeout=8.0)
        if not isinstance(snapshot, list):
            snapshot = None
    if snapshot is not None:
        if ratio_tracker is not None:
            pinned_label = pinned_block_label(launch)
            canonical = pin_ratio_from_state({"launch": launch})
            ratios = {}
            for view in snapshot:
                session_id = view.get("session_id")
                if not session_id:
                    continue
                for window in view.get("windows") or []:
                    window_id = window.get("window_id")
                    if not window_id:
                        continue
                    ratio = window_pinned_ratio(window, pinned_label)
                    if ratio is not None:
                        ratios[(session_id, window_id)] = ratio
            previous = ratio_tracker.setdefault("prev", {})
            changed = []
            for key, ratio in ratios.items():
                old = previous.get(key)
                if (
                    old is not None
                    and abs(old - canonical) <= 0.005
                    and abs(ratio - canonical) > 0.008
                ):
                    changed.append((key, ratio))
            if len(changed) == 1:
                changed_key, changed_ratio = changed[0]
                others_ok = all(
                    key == changed_key or abs(ratio - canonical) <= 0.008
                    for key, ratio in ratios.items()
                )
                if others_ok:
                    new_ratio = max(0.1, min(0.9, round(changed_ratio, 4)))
                    if abs(new_ratio - canonical) > 0.005:
                        launch["ratio"] = new_ratio
                        if state_path:
                            update_pin_ratio(new_ratio, state_path)
                        force_resize = True
            previous.update(ratios)
        for view in snapshot:
            session_id = view.get("session_id")
            if not session_id:
                continue
            try:
                sync_pinned_view(
                    rex,
                    session_id,
                    view,
                    launch,
                    active_seen,
                    focus_memory,
                    mismatch_since,
                    force_resize,
                )
            except Exception:
                continue
        return
    sessions, err = rex.list_sessions()
    if err is not None:
        return
    for session in sessions:
        session_id = session.get("session_id")
        if not session_id:
            continue
        try:
            sync_pinned_session(
                rex,
                session_id,
                launch,
                active_seen,
                focus_memory,
                mismatch_since,
                force_resize,
            )
        except Exception:
            continue


def cleanup_pinned(rex, launch, keep_block_id=None):
    sessions, err = rex.list_sessions()
    if err is not None:
        return
    label = pinned_block_label(launch)
    normal_label = launch.get("pane_label") or DEFAULT_PANE_LABEL
    for session in sessions:
        session_id = session.get("session_id")
        if not session_id:
            continue
        view, err = rex.session_view(session_id)
        if view is None:
            continue
        for _, block in iter_window_blocks(view):
            if block.get("label") != label:
                continue
            block_id = block.get("block_id")
            if not block_id:
                continue
            if keep_block_id and block_id == keep_block_id:
                rex.rename_block(session_id, block_id, normal_label)
            else:
                rex.close_block(session_id, block_id)


def run_pin_manager(args):
    state_path = pin_state_path()
    sync_script = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "lua", "manager_sync.lua"
    )
    directory = os.path.dirname(state_path) or "."
    os.makedirs(directory, exist_ok=True)
    lock_fh = None
    if fcntl is not None:
        lock_fh = open(state_path + ".lock", "w")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock_fh.close()
            return 0
    active_seen = {}
    focus_memory = {}
    mismatch_since = {}
    ratio_tracker = {}
    last_ratio = None
    try:
        while True:
            state = read_pin_state(state_path)
            launch = dict(state.get("launch") or {})
            rex = RexClient(launch.get("rex") or args.rex)
            if not state.get("pinned"):
                try:
                    cleanup_pinned(rex, launch, state.get("keep_block_id"))
                except Exception:
                    pass
                return 0
            if launch:
                target_ratio = pin_ratio_from_state(state, launch.get("ratio", args.ratio))
                launch["ratio"] = target_ratio
                ratio_changed = last_ratio is not None and abs(target_ratio - last_ratio) > 0.001
                last_ratio = target_ratio
                try:
                    sync_all_pinned(
                        rex,
                        launch,
                        active_seen,
                        sync_script,
                        focus_memory,
                        mismatch_since,
                        ratio_changed,
                        state_path,
                        ratio_tracker,
                    )
                except Exception:
                    pass
            time.sleep(0.15)
    finally:
        if lock_fh is not None:
            try:
                lock_fh.close()
            except Exception:
                pass


class HostLabels:
    def __init__(self, rex_path, local_name, interval=60.0):
        self.rex_path = rex_path
        self.local_name = local_name
        self.local_host_id = None
        self.labels = {}
        self.attempted = {}
        self.interval = interval

    def update(self, raw, unknown_host_ids):
        server = raw.get("server") or {}
        if server.get("host_id"):
            self.local_host_id = server["host_id"]
        if self.local_host_id:
            self.labels[self.local_host_id] = self.local_name
        hosts = raw.get("hosts") or []
        for host in hosts:
            if host.get("host_id") and host.get("label"):
                self.labels[host["host_id"]] = sanitize(host["label"])
        if not unknown_host_ids:
            return
        now = time.monotonic()
        for host in hosts:
            if host.get("host_id"):
                continue
            label = host.get("label")
            if not label:
                continue
            if self.attempted.get(label, 0.0) > now - self.interval:
                continue
            self.attempted[label] = now
            try:
                proc = subprocess.run(
                    [
                        self.rex_path,
                        "-S",
                        label,
                        "--timeout",
                        "2s",
                        "api",
                        "call",
                        "server.status",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=3,
                )
                if proc.returncode == 0:
                    info = json.loads(proc.stdout or "{}")
                    host_id = info.get("host_id")
                    if host_id:
                        self.labels[host_id] = sanitize(label)
            except Exception:
                pass

    def label_for(self, host_id):
        if not host_id or host_id == self.local_host_id:
            return self.local_name
        return self.labels.get(host_id) or ("host:" + str(host_id)[:8])


def load_raw_uncached(rex_path, collector_path, timeout=8.0):
    if not os.path.exists(collector_path):
        raise RuntimeError("collector not found: %s" % collector_path)
    try:
        proc = subprocess.run(
            [rex_path, "do", collector_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise RuntimeError("rex command not found: %s" % rex_path)
    except subprocess.TimeoutExpired:
        raise RuntimeError("rex collector timed out")
    if proc.returncode != 0:
        raise RuntimeError(clean_error(proc.stderr or proc.stdout))
    try:
        return json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise RuntimeError("bad collector output: %s" % exc)


def load_raw(rex_path, collector_path, timeout=8.0, cache_path=None, max_age=0.0):
    if cache_path and max_age > 0:
        cached = read_snapshot_cache(cache_path, max_age)
        if cached is not None:
            return cached

        lock_fh = None
        if fcntl is not None:
            try:
                os.makedirs(os.path.dirname(cache_path) or ".", mode=0o700, exist_ok=True)
                lock_fh = open(cache_path + ".lock", "w")
                try:
                    fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    lock_fh.close()
                    lock_fh = None
            except Exception:
                lock_fh = None

        if lock_fh is None and fcntl is not None:
            deadline = time.monotonic() + min(1.0, max(0.3, timeout))
            while time.monotonic() < deadline:
                time.sleep(0.05)
                cached = read_snapshot_cache(cache_path, max_age)
                if cached is not None:
                    return cached

        try:
            raw = load_raw_uncached(rex_path, collector_path, timeout=timeout)
            write_snapshot_cache(cache_path, raw)
            return raw
        finally:
            if lock_fh is not None:
                try:
                    lock_fh.close()
                except Exception:
                    pass

    return load_raw_uncached(rex_path, collector_path, timeout=timeout)


def normalize(raw, host_labels):
    sessions = raw.get("sessions") or []
    host_labels.update(raw, set())
    unknown = set()
    for session in sessions:
        for window in session.get("windows") or []:
            for block in window.get("blocks") or []:
                host_id = block.get("host_id")
                if host_id and host_id != host_labels.local_host_id and host_id not in host_labels.labels:
                    unknown.add(host_id)
    host_labels.update(raw, unknown)

    agents = []
    for session_index, session in enumerate(sessions, 1):
        for window in session.get("windows") or []:
            for block in window.get("blocks") or []:
                host_id = block.get("host_id")
                machine = host_labels.label_for(host_id)
                agent = analyze_block(session, window, block, machine, session_index)
                if agent is not None:
                    agents.append(agent)
    return agents


def normalize_sessions(raw, host_labels, agents):
    by_window = {}
    for agent in agents:
        by_window.setdefault(agent.get("window_id"), []).append(agent)
    local_machine = (
        host_labels.label_for(host_labels.local_host_id)
        if host_labels.local_host_id
        else (host_labels.local_name or "local")
    )
    result = []
    for session_index, session in enumerate(raw.get("sessions") or [], 1):
        session_id = session.get("session_id")
        label = sanitize(session.get("label")) or session_id or "session"
        windows = []
        for window_index, window in enumerate(session.get("windows") or [], 1):
            window_id = window.get("window_id")
            window_agents = by_window.get(window_id, [])
            host_id = None
            for block in window.get("blocks") or []:
                if block.get("host_id"):
                    host_id = block["host_id"]
                    break
            machine = host_labels.label_for(host_id) if host_id else local_machine
            if window_agents:
                tab = window_agents[0].get("tab") or sanitize(window.get("label")) or "Tab"
            else:
                tab = sanitize(window.get("label")) or "Tab"
            windows.append(
                {
                    "window_id": window_id,
                    "window_label": sanitize(window.get("label")) or "Tab",
                    "window_index": window.get("index") or window_index,
                    "tab": tab,
                    "agents": window_agents,
                    "machine": machine,
                    "anchor_id": window.get("anchor_id"),
                }
            )
        all_agents = [agent for window in windows for agent in window["agents"]]
        result.append(
            {
                "session_id": session_id,
                "label": label,
                "index": session_index,
                "windows": windows,
                "agents": all_agents,
            }
        )
    return result


def sort_agents(agents):
    section_rank = {key: idx for idx, key in enumerate(SECTION_ORDER)}
    return sorted(
        agents,
        key=lambda a: (
            section_rank.get(a.get("section"), len(SECTION_ORDER)),
            a.get("session_index") or 0,
            a.get("window_index") or 0,
            a.get("block_id") or "",
        ),
    )


def build_sections(agents, group_by, multi_machine):
    if group_by == "session":
        buckets = {}
        for agent in agents:
            buckets.setdefault(agent["session_label"], []).append(agent)
        sections = []
        for label in sorted(buckets, key=lambda value: value.casefold()):
            sections.append(
                {
                    "key": label,
                    "title": label,
                    "color": "cyan",
                    "agents": buckets[label],
                }
            )
    elif group_by == "machine":
        buckets = {}
        for agent in agents:
            buckets.setdefault(agent["machine"], []).append(agent)
        sections = []
        for label in sorted(buckets, key=lambda value: value.casefold()):
            sections.append(
                {
                    "key": label,
                    "title": label,
                    "color": "blue",
                    "agents": buckets[label],
                }
            )
    else:
        buckets = {}
        for agent in agents:
            buckets.setdefault(agent["section"], []).append(agent)
        sections = []
        for key in SECTION_ORDER:
            if key not in buckets:
                continue
            sections.append(
                {
                    "key": key,
                    "title": SECTION_TITLES[key],
                    "color": SECTION_COLORS[key],
                    "agents": buckets[key],
                }
            )

    result = []
    for section in sections:
        agents_in_section = section["agents"]
        section["count"] = len(agents_in_section)
        groups = []
        if multi_machine and group_by != "machine":
            by_machine = {}
            for agent in agents_in_section:
                by_machine.setdefault(agent["machine"], []).append(agent)
            for machine in sorted(by_machine, key=lambda value: value.casefold()):
                groups.append(
                    {
                        "title": machine,
                        "agents": sort_agents(by_machine[machine]),
                    }
                )
        else:
            groups.append({"title": None, "agents": sort_agents(agents_in_section)})
        section["groups"] = groups
        result.append(section)
    return result


def build_display_lines(agents, group_by, multi_machine, sessions_meta=None):
    lines = []
    agent_line_index = {}
    if group_by == "session" and sessions_meta is not None:
        for session_index, session in enumerate(sessions_meta):
            windows = session.get("windows") or []
            lines.append(
                {
                    "type": "section",
                    "title": session["label"],
                    "count": len(session.get("agents") or []),
                    "color": "cyan",
                    "session_id": session["session_id"],
                    "session_label": session["label"],
                    "session_index": session["index"],
                    "window_count": len(windows),
                }
            )
            groups = []
            if multi_machine:
                by_machine = {}
                for window in windows:
                    by_machine.setdefault(window["machine"], []).append(window)
                for machine in sorted(by_machine, key=lambda value: value.casefold()):
                    groups.append(
                        (
                            machine,
                            sorted(by_machine[machine], key=lambda w: w["window_index"]),
                        )
                    )
            else:
                groups.append(
                    (None, sorted(windows, key=lambda w: w["window_index"]))
                )
            for machine, wins in groups:
                if machine:
                    lines.append(
                        {
                            "type": "machine",
                            "title": machine,
                            "session_id": session["session_id"],
                        }
                    )
                for window in wins:
                    window_agents = window.get("agents") or []
                    if window_agents:
                        for agent in window_agents:
                            agent_line_index[agent["key"]] = len(lines)
                            lines.append({"type": "agent", "agent": agent})
                    else:
                        lines.append(
                            {
                                "type": "empty_window",
                                "session_id": session["session_id"],
                                "session_label": session["label"],
                                "window_id": window["window_id"],
                                "window_label": window["window_label"],
                                "window_index": window["window_index"],
                                "tab": window["tab"],
                                "machine": window["machine"],
                                "key": "window|%s|%s"
                                % (session["session_id"], window["window_id"]),
                            }
                        )
            if session_index != len(sessions_meta) - 1:
                lines.append({"type": "blank"})
        return lines, agent_line_index

    sections = build_sections(agents, group_by, multi_machine)
    for section_index, section in enumerate(sections):
        lines.append(
            {
                "type": "section",
                "title": section["title"],
                "count": section["count"],
                "color": section["color"],
            }
        )
        for group in section["groups"]:
            if group["title"]:
                lines.append({"type": "machine", "title": group["title"]})
            for agent in group["agents"]:
                agent_line_index[agent["key"]] = len(lines)
                lines.append({"type": "agent", "agent": agent})
        if section_index != len(sections) - 1:
            lines.append({"type": "blank"})
    return lines, agent_line_index


class SessionOpener:
    def __init__(self, rex_path, client_id=None):
        self.rex_path = rex_path
        self.client_id = client_id
        self.discovered = False

    def _run(self, args, timeout=4.0):
        return subprocess.run(
            [self.rex_path] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )

    def discover_client(self):
        if self.discovered and self.client_id:
            return self.client_id
        self.discovered = True
        try:
            proc = self._run(["client", "ls", "--json"], timeout=3.0)
            if proc.returncode != 0:
                return None
            data = json.loads(proc.stdout or "{}")
        except Exception:
            return None
        clients = data.get("clients") or []
        apps = [
            c
            for c in clients
            if c.get("connection_state") == "connected"
            and (c.get("info") or {}).get("kind") == "app"
        ]
        if self.client_id:
            for client in apps:
                if client.get("client_id") == self.client_id:
                    return self.client_id
        if apps:
            self.client_id = apps[0].get("client_id")
            return self.client_id
        return None

    def focus_block(self, session_id, block_id):
        if not session_id or not block_id:
            return None
        try:
            proc = self._run(
                [
                    "api",
                    "call",
                    "-s",
                    session_id,
                    "session.focus_block",
                    json.dumps({"block_id": block_id}),
                ],
                timeout=3.0,
            )
            if proc.returncode != 0:
                return clean_error(proc.stderr or proc.stdout)
        except Exception as exc:
            return str(exc)
        return None

    def select_window(self, session_id, window_id):
        if not session_id or not window_id:
            return "missing session or window"
        client_id = self.discover_client()
        if not client_id:
            return "No connected Rex app found"
        args = json.dumps({"session_id": session_id, "window_id": window_id})
        try:
            proc = self._run(
                [
                    "-C",
                    client_id,
                    "--timeout",
                    "3s",
                    "do",
                    "session.select",
                    "--args",
                    args,
                    "--json",
                ],
                timeout=4.0,
            )
        except subprocess.TimeoutExpired:
            return "Rex app did not answer"
        except Exception as exc:
            return str(exc)
        if proc.returncode == 0:
            return None
        err = clean_error(proc.stderr or proc.stdout)
        # The client may have reconnected under a new id.
        self.discovered = False
        new_client = self.discover_client()
        if new_client and new_client != client_id:
            try:
                retry = self._run(
                    [
                        "-C",
                        new_client,
                        "--timeout",
                        "3s",
                        "do",
                        "session.select",
                        "--args",
                        args,
                        "--json",
                    ],
                    timeout=4.0,
                )
                if retry.returncode == 0:
                    return None
                err = clean_error(retry.stderr or retry.stdout)
            except Exception:
                pass
        if "not accepting actions" in err or "Remote Control" in err:
            return "Enable Remote Control in Rex.app (Settings > General) to jump between sessions"
        return err

    def focus_window_main(self, session_id, window_id):
        if not session_id or not window_id:
            return "missing session or window"
        rex = RexClient(self.rex_path)
        view, err = rex.session_view(session_id)
        if view is None:
            return err or "could not inspect session"
        for window in view.get("windows") or []:
            if window.get("window_id") != window_id:
                continue
            for _, block in iter_window_blocks(view, [window]):
                label = block.get("label") or ""
                if label.endswith(":pinned"):
                    continue
                if block.get("block_id"):
                    return self.focus_block(session_id, block["block_id"])
            return None
        return "window not found"

    def open_window(self, session_id, window_id):
        if not session_id or not window_id:
            return "missing session or window"
        focus_error = self.focus_window_main(session_id, window_id)
        if focus_error:
            return focus_error
        return self.select_window(session_id, window_id)

    def open_agent(self, agent):
        session_id = agent.get("session_id")
        window_id = agent.get("window_id")
        block_id = agent.get("block_id")
        focus_error = self.focus_block(session_id, block_id)
        if not window_id:
            return focus_error
        return self.select_window(session_id, window_id)


class InputParser:
    def __init__(self):
        self.buf = b""
        self.esc_since = None

    def feed(self, data):
        self.buf += data
        if self.buf.startswith(b"\x1b") and self.esc_since is None:
            self.esc_since = time.monotonic()

    def events(self):
        events = []
        while self.buf:
            if self.buf.startswith(b"\x1b"):
                if len(self.buf) == 1:
                    if self.esc_since is not None and time.monotonic() - self.esc_since >= 0.06:
                        self.buf = b""
                        self.esc_since = None
                        events.append(("key", "esc"))
                    break
                if self.buf.startswith(b"\x1b["):
                    if self.buf.startswith(b"\x1b[<"):
                        match = re.match(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])", self.buf)
                        if not match:
                            if len(self.buf) > 64:
                                self.buf = self.buf[1:]
                                continue
                            break
                        self.buf = self.buf[match.end():]
                        self.esc_since = None
                        events.append(
                            (
                                "mouse",
                                int(match.group(1)),
                                int(match.group(2)),
                                int(match.group(3)),
                                match.group(4).decode(),
                            )
                        )
                        continue
                    # CSI sequence: find final byte 0x40-0x7e.
                    final = None
                    for idx in range(2, len(self.buf)):
                        byte = self.buf[idx]
                        if 0x40 <= byte <= 0x7E:
                            final = idx
                            break
                    if final is None:
                        break
                    seq = self.buf[2 : final + 1].decode("ascii", "ignore")
                    self.buf = self.buf[final + 1 :]
                    self.esc_since = None
                    if seq == "I":
                        events.append(("focus", True))
                        continue
                    if seq == "O":
                        events.append(("focus", False))
                        continue
                    decoded = self.decode_csi(seq)
                    if decoded:
                        events.append(decoded)
                    continue
                if self.buf.startswith(b"\x1bO"):
                    if len(self.buf) < 3:
                        break
                    seq = self.buf[2:3].decode("ascii", "ignore")
                    self.buf = self.buf[3:]
                    self.esc_since = None
                    mapping = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
                    if seq in mapping:
                        events.append(("key", mapping[seq]))
                    continue
                second = self.buf[1:2]
                if second in (b"[", b"O"):
                    break
                # Unknown escape sequence: treat escape as its own key.
                self.buf = self.buf[1:]
                self.esc_since = None
                events.append(("key", "esc"))
                continue

            byte = self.buf[0]
            if byte < 0x80:
                self.buf = self.buf[1:]
                if byte == 0x1B:
                    continue
                if byte in (0x0D, 0x0A):
                    events.append(("key", "enter"))
                elif byte == 0x03:
                    events.append(("key", "ctrl+c"))
                elif byte == 0x04:
                    events.append(("key", "ctrl+d"))
                elif byte in (0x08, 0x7F):
                    events.append(("key", "backspace"))
                elif 0x20 <= byte < 0x7F:
                    events.append(("key", chr(byte)))
                continue
            # UTF-8 multi-byte sequence; need at least its full length.
            if byte & 0xE0 == 0xC0:
                length = 2
            elif byte & 0xF0 == 0xE0:
                length = 3
            elif byte & 0xF8 == 0xF0:
                length = 4
            else:
                self.buf = self.buf[1:]
                continue
            if len(self.buf) < length:
                break
            chunk = self.buf[:length]
            self.buf = self.buf[length:]
            try:
                events.append(("key", chunk.decode("utf-8")))
            except UnicodeDecodeError:
                pass
        if self.buf.startswith(b"\x1b"):
            if self.esc_since is None:
                self.esc_since = time.monotonic()
        else:
            self.esc_since = None
        return events

    @staticmethod
    def decode_csi(seq):
        if seq in ("A",):
            return ("key", "up")
        if seq in ("B",):
            return ("key", "down")
        if seq in ("C",):
            return ("key", "right")
        if seq in ("D",):
            return ("key", "left")
        if seq in ("H", "1~", "7~"):
            return ("key", "home")
        if seq in ("F", "4~", "8~"):
            return ("key", "end")
        if seq == "5~":
            return ("key", "pageup")
        if seq == "6~":
            return ("key", "pagedown")
        return None


class Dashboard:
    def __init__(self, args):
        self.args = args
        self.rex_path = args.rex
        self.collector_path = args.collector
        self.interval = max(0.2, args.interval)
        self.group_by = args.group_by
        self.pane_label = args.pane_label or DEFAULT_PANE_LABEL
        self.pinned_label = self.pane_label + PINNED_LABEL_SUFFIX
        self.pin_path = pin_state_path()
        self.seen_path = seen_state_path()
        self.cache_path = snapshot_cache_path()
        self.pinned = bool(read_pin_state(self.pin_path).get("pinned"))
        self.focused = True
        self.hover_key = None
        self.menu = None
        self.menu_rect = None
        self.prompt = None
        self.drag = None
        self.drag_target = None
        self.cols = 0
        self.rows = 0
        self.current_session_id = None
        self.current_window_id = None
        self.current_block_id = os.environ.get("REX_BLOCK") or None
        local_name = args.local_name or socket.gethostname().split(".")[0] or "local"
        self.host_labels = HostLabels(self.rex_path, local_name)
        self.opener = SessionOpener(self.rex_path, args.client)
        self.agents = []
        self.ordered_agents = []
        self.sessions = []
        self.display_lines = []
        self.agent_line_index = {}
        self.multi_machine = False
        self.selected_key = None
        self.scroll = 0
        self.need_ensure_visible = True
        self.refresh_error = None
        self.action_message = None
        self.action_message_until = 0.0
        self.last_fetch = 0.0
        self.last_height = 1
        self.started_monotonic = time.monotonic()
        self.running = True
        self.parser = InputParser()
        if self.current_block_id:
            self.detect_context()

    def set_message(self, text, kind="error", seconds=5.0):
        self.action_message = (text, kind)
        self.action_message_until = time.monotonic() + seconds

    def detect_context(self):
        block_id = os.environ.get("REX_BLOCK") or self.current_block_id
        if not block_id:
            return None, None
        try:
            proc = subprocess.run(
                [self.rex_path, "whoami", "--json"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=3.0,
            )
            if proc.returncode == 0:
                data = json.loads(proc.stdout or "{}")
                self.current_session_id = data.get("session_id")
                self.current_window_id = data.get("window_id")
                self.current_block_id = data.get("block_id") or block_id
                return self.current_session_id, self.current_block_id
        except Exception:
            pass
        return None, block_id

    def ensure_pin_manager(self, state):
        pid = state.get("manager_pid")
        if pid and process_alive(pid):
            return
        command = [sys.executable or "python3", self.args.script, "--pin-manager"]
        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except Exception as exc:
            self.set_message("Could not start pin manager: %s" % exc, "error", 7.0)
            return
        state["manager_pid"] = proc.pid
        write_pin_state(state, self.pin_path)

    def toggle_pin(self):
        state = read_pin_state(self.pin_path)
        canonical_ratio = pin_ratio_from_state(state, self.args.ratio)
        if state.get("pinned"):
            session_id, block_id = self.detect_context()
            state["pinned"] = False
            state["keep_block_id"] = block_id if block_id and session_id else None
            state["ratio"] = canonical_ratio
            state["updated"] = time.time()
            write_pin_state(state, self.pin_path)
            self.pinned = False
            if state.get("manager_pid") and not process_alive(state["manager_pid"]):
                launch = state.get("launch") or {}
                rex = RexClient(launch.get("rex") or self.rex_path)
                try:
                    cleanup_pinned(rex, launch, state.get("keep_block_id"))
                except Exception:
                    pass
            self.set_message("Unpinned status pane", "info", 2.0)
            return

        session_id, block_id = self.detect_context()
        if session_id and block_id:
            RexClient(self.rex_path).rename_block(session_id, block_id, self.pinned_label)
        client_id = self.opener.discover_client() or self.args.client
        launch = {
            "python": sys.executable or "python3",
            "script": self.args.script,
            "collector": os.path.abspath(self.collector_path),
            "rex": shutil.which(self.rex_path) or self.rex_path,
            "interval": self.interval,
            "group_by": self.group_by,
            "pane_label": self.pane_label,
            "side": self.args.side,
            "ratio": canonical_ratio,
            "client": client_id,
            "local_name": self.args.local_name,
            "cwd": os.getcwd(),
        }
        state = {
            "pinned": True,
            "ratio": canonical_ratio,
            "launch": launch,
            "keep_block_id": None,
            "manager_pid": None,
            "updated": time.time(),
        }
        write_pin_state(state, self.pin_path)
        self.ensure_pin_manager(state)
        self.pinned = True
        self.set_message("Pinned across all sessions", "info", 2.5)

    def sync_ratio_from_pane(self):
        if time.monotonic() - self.started_monotonic < 2.0:
            # Ignore initial layout settling when a new tab creates this pane;
            # the pin manager normalizes the pane to the saved ratio.
            return
        if (
            not self.pinned
            or not self.current_session_id
            or not self.current_window_id
            or not self.current_block_id
        ):
            return
        view, err = RexClient(self.rex_path).session_view(self.current_session_id)
        if view is None:
            return
        for window in view.get("windows") or []:
            if window.get("window_id") != self.current_window_id:
                continue
            rect = window_block_rect(window, self.current_block_id)
            if isinstance(rect, list) and len(rect) >= 3:
                update_pin_ratio(rect[2], self.pin_path)
            return

    def unpin_for_quit(self):
        state = read_pin_state(self.pin_path)
        if not state.get("pinned"):
            return
        state["pinned"] = False
        state["keep_block_id"] = None
        state["updated"] = time.time()
        write_pin_state(state, self.pin_path)
        self.pinned = False

    def refresh(self):
        self.pinned = bool(read_pin_state(self.pin_path).get("pinned"))
        try:
            raw = load_raw(
                self.rex_path,
                self.collector_path,
                cache_path=self.cache_path,
                max_age=max(0.2, self.interval * 0.85),
            )
            agents = normalize(raw, self.host_labels)
            if not self.args.once:
                try:
                    mark_viewed_agents_seen(raw, agents, self.seen_path)
                except Exception:
                    pass
            apply_seen_state(agents, read_seen_state(self.seen_path))
            self.sessions = normalize_sessions(raw, self.host_labels, agents)
            self.refresh_error = None
            self.last_fetch = time.monotonic()
        except Exception as exc:
            self.refresh_error = str(exc)
            return
        old_index = self.selected_index()
        old_key = self.selected_key
        old_line = self.agent_line_index.get(old_key) if old_key else None
        was_visible = (
            old_line is not None
            and self.scroll <= old_line < self.scroll + self.last_height
        )
        machines = sorted({a["machine"] for a in agents})
        self.multi_machine = len(machines) > 1
        self.agents = sort_agents(agents)
        lines, line_index = build_display_lines(
            self.agents, self.group_by, self.multi_machine, self.sessions
        )
        self.display_lines = lines
        self.agent_line_index = line_index
        self.ordered_agents = [line["agent"] for line in lines if line["type"] == "agent"]
        line_keys = {display_line_key(line) for line in lines}
        if self.hover_key and self.hover_key not in line_keys:
            self.hover_key = None
        if old_key and old_key in line_index:
            self.selected_key = old_key
            if self.need_ensure_visible or was_visible:
                self.need_ensure_visible = True
        else:
            preferred = self.current_window_agent_key()
            if not self.ordered_agents:
                self.selected_key = None
                self.scroll = 0
            elif preferred is not None:
                self.selected_key = preferred
                self.need_ensure_visible = True
            elif self.current_window_id:
                self.selected_key = None
                self.scroll = 0
            else:
                idx = max(
                    0,
                    min(
                        len(self.ordered_agents) - 1,
                        old_index if old_index is not None else 0,
                    ),
                )
                self.selected_key = self.ordered_agents[idx]["key"]
                self.need_ensure_visible = True

    def current_window_agent_key(self):
        if not self.current_window_id:
            return None
        for agent in self.ordered_agents:
            if agent.get("window_id") != self.current_window_id:
                continue
            if self.current_session_id and agent.get("session_id") != self.current_session_id:
                continue
            return agent.get("key")
        return None

    def reset_selection_to_current_window(self):
        if not self.current_window_id:
            return False
        preferred = self.current_window_agent_key()
        if preferred is None:
            if self.selected_key is not None:
                self.selected_key = None
                self.scroll = 0
            return False
        if self.selected_key != preferred:
            self.selected_key = preferred
            self.need_ensure_visible = True
        return True

    def selected_index(self):
        if not self.selected_key:
            return None
        for idx, agent in enumerate(self.ordered_agents):
            if agent["key"] == self.selected_key:
                return idx
        return None

    def selected_agent(self):
        idx = self.selected_index()
        if idx is None:
            return None
        return self.ordered_agents[idx]

    def move_selection(self, delta):
        if not self.ordered_agents:
            return
        idx = self.selected_index()
        if idx is None:
            idx = 0
        else:
            idx = max(0, min(len(self.ordered_agents) - 1, idx + delta))
        self.selected_key = self.ordered_agents[idx]["key"]
        self.need_ensure_visible = True

    def jump_selection(self, index):
        if not self.ordered_agents:
            return
        idx = max(0, min(len(self.ordered_agents) - 1, index))
        self.selected_key = self.ordered_agents[idx]["key"]
        self.need_ensure_visible = True

    def open_selected(self):
        agent = self.selected_agent()
        if not agent:
            return
        error = self.opener.open_agent(agent)
        if error:
            self.set_message(error, "error", seconds=7.0)
        else:
            self.set_message(
                "Opened %s in %s" % (agent["tab"], agent["session_label"]),
                "info",
                seconds=2.0,
            )
            self.reset_selection_to_current_window()

    def line_at_y(self, y):
        if not 3 <= y < 3 + self.last_height:
            return None, None
        idx = self.scroll + (y - 3)
        if 0 <= idx < len(self.display_lines):
            return idx, self.display_lines[idx]
        return None, None

    def handle_event(self, event):
        kind = event[0]
        if kind == "mouse":
            _, button, x, y, final = event
            self.handle_mouse(button, x, y, final)
            return
        if kind == "focus":
            self.focused = event[1]
            self.hover_key = None
            if self.focused:
                self.reset_selection_to_current_window()
            return
        if kind != "key":
            return
        self.handle_key(event[1])

    def handle_key(self, key):
        if self.prompt is not None:
            if key in ("esc", "ctrl+c", "ctrl+d"):
                self.prompt = None
            elif key == "enter":
                self.submit_prompt()
            elif key == "backspace":
                self.prompt.pop("error", None)
                self.prompt["value"] = self.prompt["value"][:-1]
            elif len(key) == 1 and key.isprintable():
                self.prompt.pop("error", None)
                self.prompt["value"] += key
            return

        if self.menu is not None:
            items = self.menu["items"]
            index = self.menu["hover"]
            if key in ("up", "k", "down", "j"):
                step = 1 if key in ("down", "j") else -1
                self.menu["hover"] = 0 if index is None else (index + step) % len(items)
            elif key == "enter" and index is not None:
                self.execute_menu_item(items[index])
            elif key in ("esc", "m", "q", "ctrl+c", "ctrl+d"):
                self.menu = self.menu_rect = None
            return

        if self.drag:
            self.drag = self.drag_target = None
            if key == "esc":
                return
        if key == "n":
            self.open_prompt("new_session")
            return
        if key == "m":
            self.need_ensure_visible = True
            self.ensure_visible(self.last_height)
            index = self.agent_line_index.get(self.selected_key)
            self.open_context_menu(2, 3 + index - self.scroll if index is not None else 1)
            return
        if key in ("q", "Q", "esc", "ctrl+c", "ctrl+d"):
            if self.pinned:
                self.unpin_for_quit()
            self.running = False
        elif key in ("up", "k"):
            self.move_selection(-1)
        elif key in ("down", "j"):
            self.move_selection(1)
        elif key in ("pageup",):
            self.move_selection(-10)
        elif key in ("pagedown",):
            self.move_selection(10)
        elif key in ("home", "g"):
            self.jump_selection(0)
        elif key in ("end", "G"):
            self.jump_selection(len(self.ordered_agents) - 1)
        elif key == "enter":
            self.open_selected()
        elif key in ("r", "R"):
            self.refresh()
        elif key in ("p", "P"):
            self.toggle_pin()

    def handle_mouse(self, button, x, y, final):
        if self.prompt is not None:
            return
        if button & 64:
            if self.menu:
                return
            if final == "M":
                if button & 3 == 0:
                    self.scroll_by(-3)
                elif button & 3 == 1:
                    self.scroll_by(3)
            return

        if self.menu is not None:
            if button & 32:
                if (button & 3) == 3:
                    self.hover_menu(x, y)
                return
            if final == "M" and (button & 3) == 2:
                self.open_context_menu(x, y)
                return
            if final == "M" and (button & 3) == 0:
                item = self.menu_item_at(x, y)
                if item is not None:
                    self.execute_menu_item(item)
                else:
                    self.menu = None
                    self.menu_rect = None
                return
            return

        if final == "M" and (button & 32):
            if (button & 3) == 0 and self.drag is not None:
                self.update_drag_motion(x, y)
            elif (button & 3) == 3:
                self.handle_hover(x, y)
            return
        if final == "m":
            if (button & 3) == 0 and self.drag is not None:
                self.finish_press(x, y)
            return
        if final == "M":
            if (button & 3) == 2:
                self.open_context_menu(x, y)
                return
            if (button & 3) == 0:
                self.start_press(x, y)

    def scroll_by(self, delta):
        self.scroll = max(0, self.scroll + delta)
        self.hover_key = None
        self.need_ensure_visible = False

    def handle_hover(self, x, y):
        idx, line = self.line_at_y(y)
        self.hover_key = display_line_key(line) if line is not None else None

    def start_press(self, x, y):
        self.drag_target = None
        idx, line = self.line_at_y(y)
        payload = None
        if line is not None:
            kind = line.get("type")
            if kind == "section" and self.group_by == "session" and line.get("session_id"):
                payload = {
                    "kind": "session",
                    "session_id": line["session_id"],
                    "label": line["title"],
                    "line_idx": idx,
                }
            elif kind == "agent":
                agent = line["agent"]
                payload = {
                    "kind": "tab",
                    "session_id": agent.get("session_id"),
                    "window_id": agent.get("window_id"),
                    "label": agent.get("tab") or agent.get("window_label") or "tab",
                    "line_idx": idx,
                }
            elif kind == "empty_window":
                payload = {
                    "kind": "tab",
                    "session_id": line.get("session_id"),
                    "window_id": line.get("window_id"),
                    "label": line.get("tab") or "tab",
                    "line_idx": idx,
                }
        self.drag = {
            "payload": payload,
            "start_x": x,
            "start_y": y,
            "active": False,
            "target": None,
        }

    def update_drag_motion(self, x, y):
        drag = self.drag
        if not drag:
            return
        payload = drag.get("payload")
        if not payload:
            return
        if y != drag["start_y"]:
            drag["active"] = True
        if not drag["active"]:
            return
        idx, line = self.line_at_y(y)
        target = None
        if line is not None:
            kind = line.get("type")
            if payload["kind"] == "session":
                if (
                    kind == "section"
                    and line.get("session_id")
                    and line["session_id"] != payload["session_id"]
                ):
                    target = {
                        "kind": "session",
                        "session_id": line["session_id"],
                        "label": line["title"],
                        "after": idx > payload["line_idx"],
                    }
            elif kind in ("agent", "empty_window"):
                if kind == "agent":
                    sid = line["agent"].get("session_id")
                    wid = line["agent"].get("window_id")
                    label = line["agent"].get("tab") or "tab"
                else:
                    sid = line.get("session_id")
                    wid = line.get("window_id")
                    label = line.get("tab") or "tab"
                if sid == payload["session_id"] and wid and wid != payload["window_id"]:
                    target = {
                        "kind": "tab",
                        "session_id": sid,
                        "window_id": wid,
                        "label": label,
                        "after": idx > payload["line_idx"],
                    }
        drag["target"] = target
        if target is None:
            self.drag_target = None
        else:
            self.drag_target = {"target": target, "key": display_line_key(line)}

    def finish_press(self, x, y):
        drag = self.drag
        self.drag = None
        self.drag_target = None
        if drag is None:
            return
        if drag.get("active"):
            target = drag.get("target")
            payload = drag.get("payload")
            if not target or not payload:
                return
            if target["kind"] == "session":
                self.move_session(payload["session_id"], target["session_id"], target["after"])
            else:
                self.move_window(
                    payload["session_id"],
                    payload["window_id"],
                    target["window_id"],
                    target["after"],
                )
            return
        self.handle_click(x, y)

    def handle_click(self, x, y):
        idx, line = self.line_at_y(y)
        if line is None:
            return
        kind = line.get("type")
        if kind == "agent":
            agent = line["agent"]
            self.selected_key = agent["key"]
            self.need_ensure_visible = False
            self.open_selected()
        elif kind == "empty_window":
            error = self.opener.open_window(line.get("session_id"), line.get("window_id"))
            if error:
                self.set_message(error, "error", 7.0)
            else:
                self.set_message(
                    "Opened %s in %s" % (line.get("tab"), line.get("session_label")),
                    "info",
                    2.0,
                )
                self.reset_selection_to_current_window()

    def open_context_menu(self, x, y):
        idx, line = self.line_at_y(y)
        kind = line.get("type") if line is not None else None
        items = []
        if kind == "section" and line.get("session_id"):
            sid = line["session_id"]
            slabel = line.get("session_label") or line.get("title") or "session"
            items = [
                {"label": "+ New tab…", "action": "new_tab", "session_id": sid, "session_label": slabel},
                {"label": "✕ Close session", "action": "close_session", "session_id": sid, "session_label": slabel, "danger": True},
            ]
        elif kind == "agent":
            agent = line["agent"]
            sid = agent.get("session_id")
            slabel = agent.get("session_label") or "session"
            items = [
                {"label": "+ New tab…", "action": "new_tab", "session_id": sid, "session_label": slabel},
                {"label": "✕ Close tab", "action": "close_tab", "session_id": sid, "window_id": agent.get("window_id"), "danger": True},
            ]
        elif kind == "empty_window":
            sid = line.get("session_id")
            slabel = line.get("session_label") or "session"
            items = [
                {"label": "+ New tab…", "action": "new_tab", "session_id": sid, "session_label": slabel},
                {"label": "✕ Close tab", "action": "close_tab", "session_id": sid, "window_id": line.get("window_id"), "danger": True},
            ]
        else:
            items = [{"label": "+ New session…", "action": "new_session"}]
        title = "Rex"
        if kind == "section" and line.get("session_id"):
            title = slabel
        elif kind in ("agent", "empty_window"):
            title = line.get("agent", line).get("tab") or "Tab"
        self.menu = {"x": x, "y": y, "items": items, "hover": 0, "title": title}
        self.hover_key = None
        self.menu_rect = None
        self.drag = None
        self.drag_target = None

    def menu_item_at(self, x, y):
        if self.menu is None or self.menu_rect is None:
            return None
        rect = self.menu_rect
        top = rect["top"]
        left = rect["left"]
        width = rect["width"]
        height = rect["height"]
        if not (top <= y < top + height and left < x < left + width - 1):
            return None
        item_index = y - (top + 1)
        items = self.menu.get("items") or []
        if 0 <= item_index < len(items):
            return items[item_index]
        return None

    def hover_menu(self, x, y):
        if self.menu is None or self.menu_rect is None:
            return
        item = self.menu_item_at(x, y)
        items = self.menu.get("items") or []
        self.menu["hover"] = items.index(item) if item in items else None

    def execute_menu_item(self, item):
        self.menu = None
        self.menu_rect = None
        action = item.get("action")
        if action == "new_session":
            self.open_prompt("new_session")
        elif action == "new_tab":
            self.open_prompt("new_tab", item.get("session_id"), item.get("session_label"))
        elif action == "close_session":
            error = self.close_session(item.get("session_id"))
            if error:
                self.set_message(error, "error", 7.0)
            else:
                self.set_message("Closed session", "info", 2.0)
                self.refresh()
        elif action == "close_tab":
            error = self.close_window(item.get("session_id"), item.get("window_id"))
            if error:
                self.set_message(error, "error", 7.0)
            else:
                self.set_message("Closed tab", "info", 2.0)
                self.refresh()

    def open_prompt(self, kind, session_id=None, session_label=None):
        if kind == "new_session":
            title = "New session"
            placeholder = random_name("session")
        else:
            title = "New tab"
            placeholder = random_name("tab")
        self.prompt = {
            "kind": kind,
            "title": title,
            "placeholder": placeholder,
            "value": "",
            "session_id": session_id,
            "session_label": session_label,
        }
        self.menu = None
        self.menu_rect = None
        self.drag = None
        self.drag_target = None

    def submit_prompt(self):
        prompt = self.prompt
        if prompt is None:
            return
        name = (prompt.get("value") or "").strip() or prompt["placeholder"]
        self.action_message = None
        if prompt["kind"] == "new_session":
            error = self.create_session(name)
            ok_message = "Created session %s" % name
        elif prompt["kind"] == "new_tab":
            error = self.create_tab(prompt.get("session_id"), name)
            ok_message = "Created tab %s" % name
        else:
            error = None
            ok_message = "Created"
        if error:
            prompt["error"] = sanitize(error)
        else:
            self.prompt = None
            if not self.action_message:
                self.set_message(ok_message, "info", 2.5)
            self.refresh()
            self.reset_selection_to_current_window()

    def create_session(self, name):
        rex = RexClient(self.rex_path)
        proc = rex.run(
            ["new", name, "-c", os.getcwd(), "--window", "Terminal", "--json"],
            timeout=8.0,
        )
        if proc is None:
            return "rex new failed"
        if proc.returncode != 0:
            return clean_error(proc.stderr or proc.stdout)
        try:
            data = json.loads(proc.stdout or "{}")
        except Exception:
            data = {}
        session_id = data.get("session_id")
        first = (data.get("initial_windows") or [{}])[0]
        window_id = first.get("window_id")
        blocks = first.get("block_ids") or []
        return self.focus_created(session_id, window_id, blocks)

    def focus_created(self, session_id, window_id, blocks):
        # Creation succeeded. A focus failure must not invite duplicate creation.
        error = None
        if session_id and blocks:
            error = self.opener.focus_block(session_id, blocks[0])
        if session_id and window_id and not error:
            error = self.opener.select_window(session_id, window_id)
        if error:
            self.set_message(error, "error", 7.0)

    def create_tab(self, session_id, name):
        if not session_id:
            return "missing session"
        rex = RexClient(self.rex_path)
        proc = rex.run(
            [
                "window",
                "new",
                name,
                "-s",
                session_id,
                "-c",
                os.getcwd(),
                "--json",
            ],
            timeout=8.0,
        )
        if proc is None:
            return "rex window new failed"
        if proc.returncode != 0:
            return clean_error(proc.stderr or proc.stdout)
        try:
            data = json.loads(proc.stdout or "{}")
        except Exception:
            data = {}
        window_id = data.get("window_id")
        blocks = data.get("block_ids") or []
        return self.focus_created(session_id, window_id, blocks)

    def close_session(self, session_id):
        if not session_id:
            return "missing session"
        proc = RexClient(self.rex_path).run(["session", "kill", session_id], timeout=5.0)
        if proc is None:
            return "rex session kill failed"
        if proc.returncode != 0:
            return clean_error(proc.stderr or proc.stdout)
        return None

    def close_window(self, session_id, window_id):
        if not session_id or not window_id:
            return "missing window"
        proc = RexClient(self.rex_path).run(
            ["window", "close", window_id, "-s", session_id], timeout=5.0
        )
        if proc is None:
            return "rex window close failed"
        if proc.returncode != 0:
            return clean_error(proc.stderr or proc.stdout)
        return None

    def move_session(self, session_id, target_session_id, after):
        rex = RexClient(self.rex_path)
        sessions, err = rex.list_sessions()
        if err is not None:
            self.set_message(err, "error", 5.0)
            return
        ids = [s.get("session_id") for s in sessions if s.get("session_id")]
        if session_id not in ids or target_session_id not in ids or session_id == target_session_id:
            return
        before = None
        if after:
            target_index = ids.index(target_session_id)
            for other in ids[target_index + 1 :]:
                if other != session_id:
                    before = other
                    break
        else:
            before = target_session_id
        args = {"session_id": session_id}
        if before:
            args["before_session_id"] = before
        data, err = rex.call(None, "session.move", args)
        if err is not None:
            self.set_message(err, "error", 5.0)
        else:
            self.set_message("Moved session", "info", 2.0)
            self.refresh()

    def move_window(self, session_id, window_id, target_window_id, after):
        rex = RexClient(self.rex_path)
        view, err = rex.session_view(session_id)
        if view is None:
            self.set_message(err or "session view failed", "error", 5.0)
            return
        ids = [
            w.get("window_id") for w in view.get("windows") or [] if w.get("window_id")
        ]
        if window_id not in ids or target_window_id not in ids or window_id == target_window_id:
            return
        before = None
        if after:
            target_index = ids.index(target_window_id)
            for other in ids[target_index + 1 :]:
                if other != window_id:
                    before = other
                    break
        else:
            before = target_window_id
        args = {"session_id": session_id, "window_id": window_id}
        if before:
            args["before_window_id"] = before
        data, err = rex.call(None, "session.move_window", args)
        if err is not None:
            self.set_message(err, "error", 5.0)
        else:
            self.set_message("Moved tab", "info", 2.0)
            self.refresh()

    def list_height(self, rows):
        if rows >= 8:
            return max(1, rows - 5)
        return max(1, rows - 3)

    def ensure_visible(self, height):
        if not self.need_ensure_visible or not self.selected_key:
            return
        line_idx = self.agent_line_index.get(self.selected_key)
        if line_idx is None:
            return
        if line_idx < self.scroll:
            self.scroll = line_idx
        elif line_idx >= self.scroll + height:
            self.scroll = line_idx - height + 1
        max_scroll = max(0, len(self.display_lines) - height)
        self.scroll = max(0, min(max_scroll, self.scroll))
        self.need_ensure_visible = False

    def render_header(self, cols, frame):
        badge = "◆ pinned" if self.pinned else self.group_by
        if self.refresh_error:
            badge = "! stale" if self.display_lines else "! offline"
        color = "red" if self.refresh_error else ("cyan" if self.pinned else "gray")
        if cols >= 47:
            badge += "  " + time.strftime("%H:%M:%S")
        title = " REX  /  AGENTS  %2d" % len(self.agents) if cols >= 36 else " AGENTS  %2d" % len(self.agents)
        return render_parts(aligned(("bold", title), (color, badge), cols), cols)

    def render_summary(self, cols, frame):
        counts = Counter(a["state"] for a in self.agents)
        active = counts["working"] + counts["running"]
        icon = SPINNER[frame % len(SPINNER)] if counts["working"] else "●"
        fields = [
            ("!", "attention", counts["blocked"] + counts["error"], "red"),
            (icon, "active", active, "amber"),
            ("✓", "done", counts["done"], "green"),
            ("○", "idle", counts["idle"], "gray"),
        ]
        if counts["unknown"]:
            fields.append(("?", "unknown", counts["unknown"], "gray"))
        for verbose in (True, False):
            parts = []
            for mark, label, count, color in fields:
                parts.append((color if count else "gray", f" {mark}{count:3}"))
                if verbose:
                    parts.append(("dim", " " + label + " "))
            if sum(len(t) for _, t in parts) <= cols:
                break
        return render_parts(parts, cols)

    def render_row(self, agent, selected, cols, frame, hovered=False, drop=False):
        color = STATUS.get(agent["state"], STATUS["unknown"])["color"]
        marker = self.drop_marker() if drop else ("▌" if selected else " ")
        parts = [
            ("bold cyan", marker + " "),
            (color, status_icon(agent, frame) + " "),
            (agent["agent_color"], agent["agent_icon"] + " "),
        ]
        if cols >= 47:
            parts.append(("white" if selected else "gray", f'{agent["agent_name"]:<8}'))
        tab = agent["tab"] or "."
        room = cols - sum(text_width(t) for _, t in parts)
        extra = agent.get("record_title")
        if self.group_by != "session" and cols >= 32:
            extra = agent["session_label"]
        elif cols < 44 or extra == tab:
            extra = None
        label = [("bold white" if selected else "", tab)]
        if extra:
            label = aligned(label[0], ("gray", "  " + fit_text(extra, room // 2)), room)
        base = HOVER_BG if hovered else ""
        if selected and self.focused:
            base = SELECT_BG
        if drop:
            base = DROP_BG
        return render_padded(parts + label, cols, base)

    def drop_marker(self):
        return "↓" if self.drag_target["target"]["after"] else "↑"

    def render_detail(self, cols, frame):
        now = time.monotonic()
        if self.drag and self.drag.get("active") and self.drag.get("payload"):
            payload = self.drag["payload"]
            target = self.drag.get("target")
            if target:
                direction = "after" if target["after"] else "before"
                room = max(1, (cols - len(direction) - 4) // 2)
                return render_parts([
                    ("", " " + fit_text(payload["label"], room)),
                    ("bold cyan", f" {direction} "),
                    ("", fit_text(target["label"], room)),
                ], cols)
            hint = "a session header" if payload["kind"] == "session" else "a tab here"
            return render_parts([("cyan", " Drop on " + hint)], cols)
        if self.action_message and now < self.action_message_until:
            text, kind = self.action_message
            if "Remote Control" in text and cols < 78:
                text = "Enable Remote Control"
            color = "red" if kind == "error" else "green"
            return render_parts([(color, (" ! " if kind == "error" else " ✓ ") + sanitize(text))], cols)
        if self.refresh_error:
            return render_parts([("red", " ! " + sanitize(self.refresh_error))], cols)
        agent = self.selected_agent()
        if not agent:
            hint = " ↑↓ Select an agent" if self.agents else " Right-click for actions"
            return render_parts([("dim", hint)], cols)
        status_info = STATUS.get(agent["state"], STATUS["unknown"])
        agent_color = agent["agent_color"]
        icon = status_icon(agent, frame)
        parts = [
            ("", " "),
            (agent_color, agent["agent_icon"]),
            ("", " " + agent["agent_name"]),
            ("dim", " · "),
            (status_info["color"], "%s %s" % (icon, status_text(agent))),
        ]
        if self.multi_machine:
            parts.append(("dim", " · " + agent["machine"]))
        extra = agent.get("msg") or agent.get("record_title") or agent["tab"]
        parts.append(("", "  " + extra))
        parts.append(("dim", " · " + agent["session_label"]))
        if extra != agent["tab"]:
            parts.append(("dim", " / " + agent["tab"]))
        return render_parts(parts, cols)

    def render_help(self, cols):
        if self.menu:
            hints = [("↑↓", "move"), ("↵", "pick"), ("Esc", "back")]
        elif self.drag and self.drag["active"]:
            hints = [("Release", "move" if self.drag_target else "cancel"), ("Esc", "cancel")]
        else:
            hints = [("↑↓", "move"), ("↵", "open"), ("m", "menu"),
                     ("p", "unpin" if self.pinned else "pin"), ("r", "refresh"),
                     ("q", "quit"), ("n", "session"), ("drag", "reorder")]
        parts = []
        used = 0
        for key, action in hints:
            size = len(key) + len(action) + 3
            if used + size - 1 > cols:
                break
            parts.extend([("bold cyan", " " + key), ("dim", " " + action + " ")])
            used += size
        return render_parts(parts, cols)

    def render(self, cols, rows, frame):
        # Keep one empty cell on the right: a full-width row leaves the cursor
        # in the pending-wrap cell, where the trailing EL would erase its last
        # character.
        self.cols = cols
        self.rows = rows
        width = max(1, cols - 1)
        height = self.list_height(rows)
        if self.last_height != height:
            self.need_ensure_visible = True
        self.last_height = height
        self.ensure_visible(height)
        max_scroll = max(0, len(self.display_lines) - height)
        self.scroll = max(0, min(max_scroll, self.scroll))
        visible = self.display_lines[self.scroll : self.scroll + height]
        drop_key = self.drag_target.get("key") if self.drag_target else None
        display = []
        for line in visible:
            kind = line["type"]
            key = display_line_key(line)
            hovered = key is not None and key == self.hover_key
            drop = key is not None and key == drop_key
            if kind == "section":
                color = line.get("color") or "cyan"
                count = line["count"]
                totals = f" {count} agent" + ("s" if count != 1 else "")
                if "window_count" in line:
                    tabs = line["window_count"]
                    totals += f" · {tabs} tab" + ("s" if tabs != 1 else "")
                    if width < 42:
                        totals = f" {count} / {tabs}"
                mark = self.drop_marker() if drop else "╶"
                title = mark + " " + line["title"] + " "
                parts = aligned(("bold " + color, title), ("gray", totals), width, "─")
                base_style = DROP_BG if drop else (HOVER_BG if hovered else "")
                display.append(render_padded(parts, width, base_style=base_style))
            elif kind == "machine":
                display.append(
                    render_parts(
                        [
                            ("dim", "   ▸ "),
                            ("cyan", line["title"]),
                        ],
                        width,
                    )
                )
            elif kind == "agent":
                agent = line["agent"]
                selected = agent["key"] == self.selected_key
                display.append(
                    self.render_row(
                        agent,
                        selected,
                        width,
                        frame,
                        hovered=hovered,
                        drop=drop,
                    )
                )
            elif kind == "empty_window":
                tab = line.get("tab") or line.get("window_label") or "tab"
                marker = self.drop_marker() if drop else " "
                parts = [("cyan", marker), ("gray", "   ┄ "), ("white" if drop else "dim", tab)]
                if width >= 47:
                    parts[1] = ("gray", "   ┄ terminal")
                    parts.insert(2, ("", " "))
                base_style = DROP_BG if drop else (HOVER_BG if hovered else "")
                display.append(render_padded(parts, width, base_style=base_style))
            else:
                display.append("")
        if not display:
            if self.refresh_error:
                title, hint = "Cannot load Rex sessions", "Retrying automatically"
            elif self.sessions:
                title, hint = "No agents running", "Start an agent in a tab"
            else:
                title, hint = "No sessions yet", "Press n to create one"
            display = [
                render_parts([("bold", " " + title)], width),
                render_parts([("dim", " " + hint)], width),
            ]

        lines = [self.render_header(width, frame), self.render_summary(width, frame)]
        for idx in range(height):
            if idx < len(display):
                lines.append(display[idx])
            else:
                lines.append("")
        if rows >= 8:
            position = ""
            if max_scroll:
                position = f" {self.scroll + 1}–{self.scroll + height} / {len(self.display_lines)}"
            if self.action_message and width < 78 and "Remote Control" in self.action_message[0]:
                lines.append(render_parts([("red", " Rex.app › Settings › General")], width))
            else:
                rule = "─" * max(0, width - len(position))
                lines.append(render_parts([("gray", rule + position)], width))
            lines.append(self.render_detail(width, frame))
            lines.append(self.render_help(width))
        else:
            lines.append(self.render_detail(width, frame) if self.refresh_error or self.action_message else self.render_help(width))
        # Keep exactly rows lines; terminal scroll must never move.
        if len(lines) > rows:
            lines = lines[:rows]
        while len(lines) < rows:
            lines.append("")

        if self.prompt is not None and len(lines) >= 2:
            prompt = self.prompt
            value = prompt.get("value") or ""
            error = prompt.get("error")
            if len(lines) >= 3:
                context = " · " + prompt["session_label"] if prompt.get("session_label") else ""
                lines[-3] = render_parts([("bold cyan", " " + prompt["title"]), ("dim", context)], width)
            room = max(1, width - 4)
            if value.strip():
                tail = fit_text(value[::-1], room)[::-1]
                if tail.startswith("…"):
                    start = 1
                    while start < len(tail) and not char_width(tail[start]):
                        start += 1
                    tail = "…" + tail[start:]
                field = [("white", tail), ("cyan", "▏")]
            else:
                field = [("cyan", "▏"), ("dim", fit_text(prompt["placeholder"], room))]
            lines[-2] = render_padded([("red" if error else "bold cyan", " › "), *field], width, HOVER_BG)
            lines[-1] = render_parts(
                [("red", " ! " + error)] if error else
                [("cyan", " ↵ "), ("", "create" if value.strip() else "use default"), ("cyan", "  Esc "), ("", "cancel")],
                width,
            )

        if self.menu is not None:
            items = self.menu.get("items") or []
            longest = max((text_width(item["label"]) for item in items), default=8)
            box_width = min(width, max(22, longest + 5))
            box_height = len(items) + 2
            left = max(1, min(self.menu["x"], max(1, cols - box_width - 1)))
            top = max(1, min(self.menu["y"], max(1, rows - box_height)))
            title = fit_text(self.menu["title"], box_width - 5)
            rule = "─" * max(0, box_width - 4 - text_width(title))
            box = [render_parts([("gray", "╭ "), ("bold cyan", title), ("gray", " " + rule + "╮")], box_width)]
            for index, item in enumerate(items):
                label = fit_text(item["label"], max(1, box_width - 5))
                pad = " " * max(0, box_width - 5 - text_width(label))
                selected = self.menu.get("hover") == index
                base_style = SELECT_BG if selected else HOVER_BG
                if item.get("danger"):
                    color = "red"
                elif selected:
                    color = "bold white"
                else:
                    color = "white"
                parts = [
                    ("cyan" if selected else "dim", "│› " if selected else "│  "),
                    (color, label + pad),
                    ("dim", " │"),
                ]
                box.append(render_parts(parts, box_width, base_style=base_style))
            box.append(render_parts([("dim", "╰" + ("─" * (box_width - 2)) + "╯")], box_width))
            for index, menu_line in enumerate(box):
                row_index = (top - 1) + index
                if 0 <= row_index < len(lines):
                    left_pad = " " * (left - 1)
                    right_pad = " " * max(0, width - (left - 1) - box_width)
                    lines[row_index] = left_pad + menu_line + right_pad
            self.menu_rect = {
                "top": top,
                "left": left,
                "width": box_width,
                "height": box_height,
            }
        else:
            self.menu_rect = None
        return lines

    def run_once(self):
        self.refresh()
        cols, rows = shutil.get_terminal_size((100, 24))
        if not self.agents:
            rows = min(rows, 12)
        frame = 0
        lines = self.render(cols, rows, frame)
        sys.stdout.write("\n".join(lines).rstrip() + "\n")
        return 0 if not self.refresh_error else 1

    def run(self):
        fd = sys.stdin.fileno()
        old_term = termios.tcgetattr(fd)
        out = sys.stdout
        out.write(ALT_SCREEN_ON + CURSOR_HIDE + MOUSE_ON + FOCUS_ON)
        out.flush()
        if self.pinned:
            state = read_pin_state(self.pin_path)
            if state.get("pinned") and state.get("launch"):
                self.ensure_pin_manager(state)
        self.refresh()
        next_refresh = time.monotonic() + self.interval
        last_frame = None
        last_size = None
        ratio_sync_due = None
        try:
            tty.setraw(fd)
            while self.running:
                now = time.monotonic()
                if self.action_message and now >= self.action_message_until:
                    self.action_message = None
                if now >= next_refresh:
                    self.refresh()
                    next_refresh = time.monotonic() + self.interval
                if ratio_sync_due is not None and now >= ratio_sync_due:
                    ratio_sync_due = None
                    self.sync_ratio_from_pane()
                cols, rows = shutil.get_terminal_size((80, 24))
                shape = (cols, rows)
                if shape != last_size:
                    if last_size is not None and self.pinned:
                        ratio_sync_due = now + 0.25
                    last_size = shape
                    last_frame = None
                frame = int(now * 10)
                lines = self.render(cols, rows, frame)
                screen = CLEAR + "\033[K\r\n".join(lines) + "\033[K\033[J"
                if screen != last_frame:
                    out.write(screen)
                    out.flush()
                    last_frame = screen

                has_working = any(a["state"] == "working" for a in self.agents)
                timeout = min(0.25, max(0.02, next_refresh - time.monotonic()))
                if has_working:
                    timeout = min(timeout, 0.1)
                if self.action_message:
                    timeout = min(timeout, 0.2)
                ready, _, _ = select.select([sys.stdin], [], [], timeout)
                if ready:
                    try:
                        data = os.read(fd, 1024)
                    except OSError:
                        break
                    if not data:
                        break
                    self.parser.feed(data)
                    for event in self.parser.events():
                        self.handle_event(event)
                        if not self.running:
                            break
                else:
                    for event in self.parser.events():
                        self.handle_event(event)
                        if not self.running:
                            break
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_term)
            out.write(FOCUS_OFF + MOUSE_OFF + CURSOR_SHOW + ALT_SCREEN_OFF)
            out.flush()
        return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Interactive Rex agents status dashboard")
    parser.add_argument("--script", type=os.path.abspath, default=os.path.abspath(__file__),
                        help="Dashboard script for the pin manager and pinned copies")
    parser.add_argument("--rex", default=os.environ.get("REX_BIN", "rex"))
    parser.add_argument(
        "--collector",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "lua", "collect.lua"),
    )
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument(
        "--group-by",
        choices=("status", "session", "machine"),
        default="session",
        help="How to section the dashboard (default: session)",
    )
    parser.add_argument("--client", default=os.environ.get("REX_CLIENT") or None)
    parser.add_argument("--local-name", default=None)
    parser.add_argument("--pane-label", default=DEFAULT_PANE_LABEL)
    parser.add_argument("--side", choices=("before", "after"), default="before")
    parser.add_argument("--ratio", type=float, default=0.34)
    parser.add_argument("--once", action="store_true", help="Print one frame and exit")
    parser.add_argument("--pin-manager", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.pin_manager:
        return run_pin_manager(args)
    if args.local_name is None:
        args.local_name = socket.gethostname().split(".")[0] or "local"
    dashboard = Dashboard(args)
    if args.once or not sys.stdout.isatty() or not sys.stdin.isatty():
        return dashboard.run_once()
    return dashboard.run()


if __name__ == "__main__":
    sys.exit(main())
