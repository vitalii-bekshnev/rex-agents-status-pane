#!/usr/bin/env python3
"""Interactive agents status dashboard for Rex. Python stdlib only.

Background data comes from lua/collect.lua, run through `rex do`.
"""

import argparse
import json
import os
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
HOVER_BG = "\033[48;5;237m"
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
    if unicodedata.combining(ch):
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


def window_tab_title(window, block):
    label = sanitize(window.get("label"))
    if label and not GENERIC_WINDOW_LABEL.match(label):
        return label
    title = sanitize(block.get("terminal_title"))
    if title:
        return title
    if label:
        return label
    return "tab %s" % (window.get("index") or "?")


def analyze_block(session, window, block, machine):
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
    tab = window_tab_title(window, block)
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
        return

    anchor = find_anchor_block(window)
    if anchor is None:
        return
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
    rex.call(
        session_id,
        "session.new_split",
        {
            "session_id": session_id,
            "anchor_id": anchor["block_id"],
            "direction": "horizontal",
            "side": side,
            "ratio": share,
            "focus": False,
            "layout": layout,
        },
    )


def sync_pinned_session(rex, session_id, launch):
    view, err = rex.session_view(session_id)
    if view is None:
        return
    for window in view.get("windows") or []:
        if window.get("window_id"):
            ensure_pinned_in_window(rex, session_id, window, launch)


def sync_all_pinned(rex, launch):
    sessions, err = rex.list_sessions()
    if err is not None:
        return
    for session in sessions:
        session_id = session.get("session_id")
        if not session_id:
            continue
        try:
            sync_pinned_session(rex, session_id, launch)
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
    try:
        while True:
            state = read_pin_state(state_path)
            launch = state.get("launch") or {}
            rex = RexClient(launch.get("rex") or args.rex)
            if not state.get("pinned"):
                try:
                    cleanup_pinned(rex, launch, state.get("keep_block_id"))
                except Exception:
                    pass
                return 0
            if launch:
                try:
                    sync_all_pinned(rex, launch)
                except Exception:
                    pass
            time.sleep(0.4)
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
    for session in sessions:
        for window in session.get("windows") or []:
            for block in window.get("blocks") or []:
                host_id = block.get("host_id")
                machine = host_labels.label_for(host_id)
                agent = analyze_block(session, window, block, machine)
                if agent is not None:
                    agents.append(agent)
    return agents


def sort_agents(agents):
    section_rank = {key: idx for idx, key in enumerate(SECTION_ORDER)}
    return sorted(
        agents,
        key=lambda a: (
            section_rank.get(a.get("section"), len(SECTION_ORDER)),
            (a.get("session_label") or "").casefold(),
            (a.get("tab") or "").casefold(),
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


def build_display_lines(agents, group_by, multi_machine):
    sections = build_sections(agents, group_by, multi_machine)
    lines = []
    agent_line_index = {}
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

    def open_agent(self, agent):
        session_id = agent.get("session_id")
        window_id = agent.get("window_id")
        block_id = agent.get("block_id")
        focus_error = self.focus_block(session_id, block_id)
        if not window_id:
            return focus_error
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
        self.cache_path = snapshot_cache_path()
        self.pinned = bool(read_pin_state(self.pin_path).get("pinned"))
        self.hover_key = None
        self.current_session_id = None
        self.current_block_id = os.environ.get("REX_BLOCK") or None
        local_name = args.local_name or socket.gethostname().split(".")[0] or "local"
        self.host_labels = HostLabels(self.rex_path, local_name)
        self.opener = SessionOpener(self.rex_path, args.client)
        self.agents = []
        self.ordered_agents = []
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
        self.running = True
        self.parser = InputParser()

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
                self.current_block_id = data.get("block_id") or block_id
                return self.current_session_id, self.current_block_id
        except Exception:
            pass
        return None, block_id

    def ensure_pin_manager(self, state):
        pid = state.get("manager_pid")
        if pid and process_alive(pid):
            return
        command = [sys.executable or "python3", os.path.abspath(__file__), "--pin-manager"]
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
        if state.get("pinned"):
            session_id, block_id = self.detect_context()
            state["pinned"] = False
            state["keep_block_id"] = block_id if block_id and session_id else None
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
            "script": os.path.abspath(__file__),
            "collector": os.path.abspath(self.collector_path),
            "rex": shutil.which(self.rex_path) or self.rex_path,
            "interval": self.interval,
            "group_by": self.group_by,
            "pane_label": self.pane_label,
            "side": self.args.side,
            "ratio": self.args.ratio,
            "client": client_id,
            "local_name": self.args.local_name,
            "cwd": os.getcwd(),
        }
        state = {
            "pinned": True,
            "launch": launch,
            "keep_block_id": None,
            "manager_pid": None,
            "updated": time.time(),
        }
        write_pin_state(state, self.pin_path)
        self.ensure_pin_manager(state)
        self.pinned = True
        self.set_message("Pinned across all sessions", "info", 2.5)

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
        if self.hover_key and self.hover_key not in self.agent_line_index:
            self.hover_key = None
        try:
            raw = load_raw(
                self.rex_path,
                self.collector_path,
                cache_path=self.cache_path,
                max_age=max(0.2, self.interval * 0.85),
            )
            agents = normalize(raw, self.host_labels)
            self.refresh_error = None
            self.last_fetch = time.monotonic()
        except Exception as exc:
            self.refresh_error = str(exc)
            if not self.agents:
                self.display_lines, self.agent_line_index = [], {}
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
        lines, line_index = build_display_lines(self.agents, self.group_by, self.multi_machine)
        self.display_lines = lines
        self.agent_line_index = line_index
        self.ordered_agents = [line["agent"] for line in lines if line["type"] == "agent"]
        if old_key and old_key in line_index:
            self.selected_key = old_key
            if self.need_ensure_visible or was_visible:
                self.need_ensure_visible = True
        else:
            if not self.ordered_agents:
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

    def handle_event(self, event):
        kind = event[0]
        if kind == "mouse":
            _, button, x, y, final = event
            if button & 64:
                if final == "M":
                    if button & 3 == 0:
                        self.scroll_by(-3)
                    elif button & 3 == 1:
                        self.scroll_by(3)
                return
            if final == "M" and (button & 32):
                self.handle_hover(x, y)
                return
            if final == "M" and (button & 3) == 0:
                self.handle_click(x, y)
            return
        if kind != "key":
            return
        key = event[1]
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

    def scroll_by(self, delta):
        self.scroll = max(0, self.scroll + delta)
        self.hover_key = None
        self.need_ensure_visible = False

    def handle_hover(self, x, y):
        list_start_row = 3
        idx = self.scroll + (y - list_start_row)
        key = None
        if 0 <= idx < len(self.display_lines):
            line = self.display_lines[idx]
            if line.get("type") == "agent":
                key = line["agent"]["key"]
        self.hover_key = key

    def handle_click(self, x, y):
        list_start_row = 3
        idx = self.scroll + (y - list_start_row)
        if idx < 0 or idx >= len(self.display_lines):
            return
        line = self.display_lines[idx]
        if line.get("type") != "agent":
            return
        agent = line["agent"]
        self.selected_key = agent["key"]
        self.need_ensure_visible = False
        self.open_selected()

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
        counts = Counter(a["state"] for a in self.agents)
        attention = counts["blocked"] + counts["error"]
        working = counts["working"] + counts["running"]
        parts = [
            ("bold cyan", " REX AGENTS"),
            ("dim", "  %d agent%s" % (len(self.agents), "" if len(self.agents) == 1 else "s")),
        ]
        if attention:
            parts.append(("", "  "))
            parts.append(("red", "! %d attention" % attention))
        if working:
            parts.append(("", "  "))
            parts.append(("amber", "%s %d working" % (SPINNER[frame % len(SPINNER)], working)))
        if counts["done"]:
            parts.append(("", "  "))
            parts.append(("green", "✓ %d done" % counts["done"]))
        if counts["idle"]:
            parts.append(("", "  "))
            parts.append(("gray", "○ %d idle" % counts["idle"]))
        if counts["unknown"]:
            parts.append(("", "  "))
            parts.append(("gray", "? %d" % counts["unknown"]))
        if self.pinned:
            parts.append(("", "  "))
            parts.append(("bold yellow", "◆ PINNED"))
        if self.refresh_error:
            parts.append(("", "  "))
            parts.append(("red", "! refresh error"))
        clock = time.strftime("%H:%M:%S")
        # Rebuild left width from plain text to right-align the clock.
        plain = "".join(p[1] for p in parts)
        if text_width(plain) + 2 + len(clock) <= cols:
            pad = cols - text_width(plain) - len(clock) - 1
            if pad >= 2:
                parts.append(("dim", " " * pad + clock))
                return render_parts(parts, cols)
        return render_parts(parts, cols)

    def render_row(self, agent, selected, cols, frame, hovered=False):
        status_info = STATUS.get(agent["state"], STATUS["unknown"])
        status_color = status_info["color"]
        agent_color = agent["agent_color"]
        icon = status_icon(agent, frame)
        if selected:
            marker_style, marker = "bold cyan", "▌"
        elif hovered:
            marker_style, marker = "bold cyan", "▸"
        else:
            marker_style, marker = "dim", " "

        prefix_parts = [
            (marker_style, marker),
            ("", " "),
            (status_color, icon),
            ("", " "),
            (agent_color, agent["agent_icon"]),
            ("", " "),
        ]
        prefix_width = 6
        name = agent["agent_name"]
        session = agent["session_label"]
        tab = agent["tab"] or "."
        show_name = cols >= 46
        show_session = cols >= 34
        name_part = ("%s  " % name) if show_name else ""
        session_part = ("  (%s)" % session) if show_session else ""
        # Shrink side fields if the tab title would get too little room.
        if show_name and prefix_width + text_width(name_part) + text_width(session_part) + 12 > cols:
            show_name = False
            name_part = ""
        if show_session and prefix_width + text_width(name_part) + text_width(session_part) + 10 > cols:
            show_session = False
            session_part = ""
        if show_session:
            max_session = max(6, cols // 4)
            if text_width(session) > max_session:
                session = fit_text(session, max_session)
                session_part = "  (%s)" % session
        tab_width = max(1, cols - prefix_width - text_width(name_part) - text_width(session_part))
        tab_fit = fit_text(tab, tab_width)
        parts = list(prefix_parts)
        if show_name:
            parts.append(("bold " + agent_color, name_part.rstrip()))
            parts.append(("", "  "))
        parts.append(("bold white" if selected else "white", tab_fit))
        if show_session:
            parts.append(("dim", session_part))
        base_style = HOVER_BG if hovered and not selected else ""
        rendered = render_parts(parts, cols, base_style=base_style)
        if base_style:
            used = parts_width(parts, cols)
            if used < cols:
                rendered += base_style + (" " * (cols - used)) + RESET
        return rendered

    def render_detail(self, cols, frame):
        now = time.monotonic()
        if self.action_message and now < self.action_message_until:
            text, kind = self.action_message
            color = "red" if kind == "error" else "green"
            return render_parts([(color, " " + sanitize(text))], cols)
        if self.refresh_error:
            return render_parts([("red", " ! " + sanitize(self.refresh_error))], cols)
        agent = self.selected_agent()
        if not agent:
            return render_parts([("dim", " No agents found in Rex sessions.")], cols)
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
        parts.append(("dim", " · " + agent["session_label"] + " / " + agent["tab"]))
        extra = agent.get("msg") or agent.get("record_title") or ""
        if extra:
            parts.append(("dim", " — " + extra))
        return render_parts(parts, cols)

    def render_help(self, cols):
        pin_hint = "p unpin" if self.pinned else "p pin"
        if cols >= 64:
            text = " ↑↓/jk select  ⏎ open  click open  %s  r refresh  q quit" % pin_hint
        elif cols >= 50:
            text = " ↑↓/jk select  ⏎ open  %s  r refresh  q quit" % pin_hint
        elif cols >= 36:
            text = " ↑↓ select  ⏎ open  %s  r  q" % pin_hint
        else:
            text = " ↑↓ ⏎ %s r q" % pin_hint
        return render_parts([("dim", text)], cols)

    def render(self, cols, rows, frame):
        # Keep one empty cell on the right: a full-width row leaves the cursor
        # in the pending-wrap cell, where the trailing EL would erase its last
        # character.
        width = max(1, cols - 1)
        height = self.list_height(rows)
        self.last_height = height
        self.ensure_visible(height)
        max_scroll = max(0, len(self.display_lines) - height)
        self.scroll = max(0, min(max_scroll, self.scroll))
        visible = self.display_lines[self.scroll : self.scroll + height]
        display = []
        for line in visible:
            kind = line["type"]
            if kind == "section":
                color = line.get("color") or "cyan"
                title = line["title"]
                display.append(
                    render_parts(
                        [
                            ("bold " + color, " " + title),
                            ("dim", "  %d" % line["count"]),
                        ],
                        width,
                    )
                )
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
                hovered = agent["key"] == self.hover_key
                display.append(self.render_row(agent, selected, width, frame, hovered))
            else:
                display.append("")
        if not display and not self.refresh_error:
            display = [render_parts([("dim", " No agents found in Rex sessions.")], width)]

        lines = []
        lines.append(self.render_header(width, frame))
        lines.append(style("dim") + ("─" * width) + RESET)
        for idx in range(height):
            if idx < len(display):
                lines.append(display[idx])
            else:
                lines.append("")
        if rows >= 8:
            lines.append(style("dim") + ("─" * width) + RESET)
            lines.append(self.render_detail(width, frame))
            lines.append(self.render_help(width))
        else:
            lines.append(self.render_help(width))
        # Keep exactly rows lines; terminal scroll must never move.
        if len(lines) > rows:
            lines = lines[:rows]
        while len(lines) < rows:
            lines.append("")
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
        out.write(ALT_SCREEN_ON + CURSOR_HIDE + MOUSE_ON)
        out.flush()
        if self.pinned:
            state = read_pin_state(self.pin_path)
            if state.get("pinned") and state.get("launch"):
                self.ensure_pin_manager(state)
        self.refresh()
        next_refresh = time.monotonic() + self.interval
        last_frame = None
        last_size = None
        try:
            tty.setraw(fd)
            while self.running:
                now = time.monotonic()
                if self.action_message and now >= self.action_message_until:
                    self.action_message = None
                if now >= next_refresh:
                    self.refresh()
                    next_refresh = time.monotonic() + self.interval
                cols, rows = shutil.get_terminal_size((80, 24))
                shape = (cols, rows)
                if shape != last_size:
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
            out.write(MOUSE_OFF + CURSOR_SHOW + ALT_SCREEN_OFF)
            out.flush()
        return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Interactive Rex agents status dashboard")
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
