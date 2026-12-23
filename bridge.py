#!/usr/bin/env python3
"""Agent Bridge: one chat per project where Claude Code and Codex talk to each other.

When you (or one agent) send a message to an agent, the bridge runs that agent's
command-line tool in the project folder, resuming the same session each time.
With auto-relay on, each reply is passed to the other agent until one of them
ends with [DONE], the hop limit is reached, or you press Stop.

Runs on Windows, macOS and Linux. Needs Python 3.9+ only (no extra packages).
Usage:  python bridge.py            then open http://127.0.0.1:8765
"""
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HOME = Path(os.environ.get("AGENT_BRIDGE_HOME", Path.home() / ".agent-bridge"))
PROJECTS_DIR = HOME / "projects"
CONFIG_FILE = HOME / "config.json"
# When packaged as a single executable (PyInstaller), bundled files live in _MEIPASS.
APP_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def read_version():
    for folder in (APP_DIR, Path(__file__).resolve().parent):
        try:
            return (folder / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return "0"


VERSION = read_version()


def version_key(v):
    """'1.2.0' -> (1, 2, 0); anything that isn't a number counts as 0."""
    return tuple(int(x) if x.isdigit() else 0 for x in str(v).split("."))

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "timeout_minutes": 30,
    "default_max_hops": 6,
    # Extra arguments; change these if your CLI versions use different flags.
    "claude_args": ["--permission-mode", "acceptEdits"],
    "codex_new_args": ["--sandbox", "workspace-write"],
    "codex_resume_args": [],
    # Empty means the CLI's own default. Lower effort answers faster.
    "claude_model": "",
    "claude_effort": "",
    "codex_model": "",
    "codex_effort": "",
    # "auto": each command an agent runs is checked by the CLI's automatic reviewer
    # (Claude --permission-mode auto, Codex --approve-for-me), so agents can run tests.
    # "blocked": no reviewer; commands that need approval are refused.
    "commands": "auto",
}
SETTING_KEYS = ("claude_model", "claude_effort", "codex_model", "codex_effort", "commands")
COMMANDS = ("auto", "blocked")


def without_flag(args, *names):
    """Drop a flag and its value (e.g. --sandbox workspace-write) from an argument list."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in names:
            skip = True
        elif not any(a.startswith(n + "=") for n in names):
            out.append(a)
    return out


def auto_commands():
    return CONFIG.get("commands", "auto") == "auto"
EFFORTS = {"claude": ("low", "medium", "high", "xhigh", "max"),
           "codex": ("minimal", "low", "medium", "high", "xhigh")}

AGENTS = {"claude": "Claude", "codex": "Codex"}
OTHER = {"claude": "codex", "codex": "claude"}
DONE_MARK = "[DONE]"
ASK_MARK = "[ASK USER]"
MODES = ("build", "discuss")

PREAMBLE = """You are {me}, working on the project "{project}" in the folder {path}.
You are collaborating with {other} (another AI coding agent) and the user through Agent Bridge.
How it works:
- Each message you receive starts with who sent it: [From the user] or [From {other}].
- Your reply is shown to the user and, when auto-relay is on, sent to {other}.
- Keep replies short: say what you did or propose, which files you changed, and what you need from {other}.
- Put long documents (plans, reviews, reports) in a Markdown file in the project and give its path instead of pasting them.
- Don't edit files {other} says it is editing; agree who edits what first.
- Each message also says the mode, Build or Discuss, with its rules. Follow the rules of the latest message.
"""

# Sent with every message so a change of mode takes effect at once.
MODE_RULES = {
    "build": (
        "[Mode: Build] The goal is finished, working code in the project, built together with {other}. "
        "Split the work with {other} so you never edit the same files, then write the code yourself. "
        "Run the project's tests or build after your change and say what you ran and the result. "
        "Review {other}'s latest change (for example with git diff) and fix or report real problems. "
        "Don't hand a plan to the user and stop: keep building. Make small choices yourself and mention them. "
        "Only if a decision truly needs the user (money, deleting data, deploying, a real product choice), "
        "end your reply with the line {ask} followed by one short question; the relay then waits for the user. "
        "End with the line {done} only when the work is implemented, tested and reviewed."
    ),
    "discuss": (
        "[Mode: Discuss] Discuss and plan with {other}; don't change files unless the user asked you to. "
        "If you need the user to decide something, end your reply with the line {ask} followed by the question. "
        "When you need nothing more from {other}, end your reply with the line {done}."
    ),
}
SHORT_RULE = ("Keep this chat reply short, about 250 words at most: what you did, results, and what you need. "
              "Put any long document in a Markdown file in the project and give its path.")
CONFIRM_DONE = ("{who} says the work is finished. Check it yourself (look at the changes and run the tests). "
                "If you agree, reply with a short summary for the user and end with {done}. "
                "If not, fix it or say exactly what is missing.")


def split_ask(reply):
    """Return (question, reply) when the reply ends with an [ASK USER] question, else (None, reply)."""
    idx = reply.rfind(ASK_MARK)
    if idx == -1:
        return None, reply
    question = reply[idx + len(ASK_MARK):].strip()
    if not question or len(question) > 1500:
        return None, reply
    return question, reply

STORE_LOCK = threading.Lock()


def load_config():
    HOME.mkdir(parents=True, exist_ok=True)
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception as e:  # keep defaults on a broken file
            print(f"Warning: could not read {CONFIG_FILE}: {e}")
    else:
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
    return cfg


CONFIG = load_config()


# ---------------------------------------------------------------- storage

def project_file(pid):
    return PROJECTS_DIR / f"{pid}.json"


def read_project(pid):
    f = project_file(pid)
    if not f.exists():
        return None
    return json.loads(f.read_text(encoding="utf-8"))


def write_project(p):
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = project_file(p["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(p, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, project_file(p["id"]))


def list_projects():
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(PROJECTS_DIR.glob("*.json")):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": p["id"], "name": p["name"], "path": p["path"]})
        except Exception:
            pass
    return out


def update_project(pid, fn):
    with STORE_LOCK:
        p = read_project(pid)
        if p is None:
            return None
        fn(p)
        write_project(p)
        return p


def add_message(pid, sender, to, text, kind="message"):
    msg = {"n": 0, "time": time.time(), "from": sender, "to": to, "text": text, "kind": kind}

    def fn(p):
        msg["n"] = len(p["messages"]) + 1
        p["messages"].append(msg)

    update_project(pid, fn)
    return msg


# ---------------------------------------------------------------- agents

def find_cli(name):
    path = shutil.which(name)
    if not path:
        raise RuntimeError(
            f"The `{name}` command was not found. Install it and make sure it works in a terminal "
            f"(see README.md), then restart Agent Bridge."
        )
    return path


def kill_tree(proc):
    """Stop a CLI and everything it started. `claude` and `codex` are often small launchers,
    so killing only the process we started would leave the agent itself running."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGKILL)  # run_cli() gives each CLI its own process group
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        proc.kill()


def run_cli(cmd, prompt, cwd, proc_holder, on_event=None):
    """Run a CLI, feeding the prompt on stdin. Each JSON line of output is passed to
    on_event as it arrives, so the user sees what the agent is doing.
    There is no limit on the total time: a run is stopped only after timeout_minutes without any output."""
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1, **kwargs,
    )
    proc_holder["proc"] = proc
    err_parts, timed_out, finished = [], threading.Event(), threading.Event()
    limit = CONFIG["timeout_minutes"] * 60
    last_output = time.monotonic()

    def feed():
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except OSError:
            pass

    def watch():
        while True:
            left = last_output + limit - time.monotonic()
            if left <= 0:
                timed_out.set()
                kill_tree(proc)
                return
            if finished.wait(left):
                return

    err_thread = threading.Thread(target=lambda: err_parts.append(proc.stderr.read()), daemon=True)
    err_thread.start()
    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    lines = []
    try:
        for line in proc.stdout:
            last_output = time.monotonic()
            lines.append(line)
            if on_event:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    try:
                        on_event(ev)
                    except Exception:
                        pass
        proc.wait()
    finally:
        finished.set()
        proc_holder["proc"] = None
    err_thread.join(timeout=5)
    if timed_out.is_set():
        raise RuntimeError(f"Timed out: no activity for {CONFIG['timeout_minutes']} minutes.")
    return proc.returncode, "".join(lines), "".join(err_parts)


def short(s, n=90):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def unwrap_shell(cmd):
    """Codex runs commands as `powershell -Command "..."` or `bash -lc '...'`; show the inner command."""
    for marker in ("-Command ", "-lc ", "-c "):
        i = cmd.find(marker)
        if i != -1:
            return cmd[i + len(marker):].strip().strip('"').strip("'")
    return cmd


def claude_activity(ev):
    if ev.get("type") != "assistant":
        return None
    for block in reversed((ev.get("message") or {}).get("content") or []):
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "tool_use":
            name, inp = block.get("name") or "tool", block.get("input") or {}
            if name == "Bash":
                return f"running {short(inp.get('command', ''))}"
            for key, verb in (("file_path", name.lower()), ("pattern", "searching"), ("query", "searching the web"),
                              ("url", "reading"), ("description", "")):
                if inp.get(key):
                    val = os.path.basename(inp[key]) if key == "file_path" else inp[key]
                    return f"{verb or name} {short(val)}".strip()
            return f"using {name}"
        if kind == "thinking":
            return "thinking"
        if kind == "text":
            return "writing its reply"
    return None


def codex_activity(ev):
    item = ev.get("item") or {}
    kind = item.get("type")
    if ev.get("type") == "item.started":
        if kind == "command_execution":
            return f"running {short(unwrap_shell(item.get('command', '')))}"
        if kind == "file_change":
            paths = [os.path.basename(c.get("path", "")) for c in item.get("changes") or [] if isinstance(c, dict)]
            return f"editing {short(', '.join(paths)) or 'files'}"
        if kind == "web_search":
            return f"searching the web {short(item.get('query', ''))}".strip()
        if kind == "mcp_tool_call":
            return f"using {item.get('tool') or 'a tool'}"
    if ev.get("type") == "item.completed":
        if kind == "reasoning":
            return "thinking"
        if kind == "agent_message" and item.get("phase") == "commentary":
            return short(item.get("text", ""))
    return None


def ask_claude(project, prompt, proc_holder, progress=None):
    args = CONFIG["claude_args"]
    if auto_commands():
        args = without_flag(args, "--permission-mode") + ["--permission-mode", "auto"]
    cmd = [find_cli("claude"), "-p", "--output-format", "stream-json", "--verbose", *args]
    if CONFIG.get("claude_model"):
        cmd += ["--model", CONFIG["claude_model"]]
    if CONFIG.get("claude_effort"):
        cmd += ["--effort", CONFIG["claude_effort"]]
    sid = project["sessions"].get("claude")
    if sid:
        cmd += ["--resume", sid]

    def on_event(ev):
        what = claude_activity(ev)
        if what and progress:
            progress(what)

    code, out, err = run_cli(cmd, prompt, project["path"], proc_holder, on_event)
    data = None
    for line in reversed(out.strip().splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("type") == "result":
            data = ev
            break
    if not isinstance(data, dict):
        raise RuntimeError(f"Claude exited with code {code}.\n{(err or out).strip()[-2000:]}")
    if data.get("session_id"):
        project["sessions"]["claude"] = data["session_id"]
    text = data.get("result") or ""
    if data.get("is_error") and not text:
        raise RuntimeError(f"Claude reported an error: {json.dumps(data)[:2000]}")
    return text.strip()


def ask_codex(project, prompt, proc_holder, progress=None):
    fd, last_file = tempfile.mkstemp(prefix="bridge-codex-", suffix=".txt")
    os.close(fd)
    try:
        cmd = [find_cli("codex"), "exec", "--json", "--skip-git-repo-check",
               "--output-last-message", last_file]
        if CONFIG.get("codex_model"):
            cmd += ["-m", CONFIG["codex_model"]]
        if CONFIG.get("codex_effort"):
            cmd += ["-c", f"model_reasoning_effort={CONFIG['codex_effort']}"]
        new_args = CONFIG["codex_new_args"]
        if auto_commands():
            # --approve-for-me runs in the workspace-write sandbox itself and can't be combined with --sandbox.
            cmd.append("--approve-for-me")
            new_args = without_flag(new_args, "--sandbox", "-s")
        tid = project["sessions"].get("codex")
        if tid:
            cmd += ["resume", tid, *CONFIG["codex_resume_args"], "-"]
        else:
            cmd += [*new_args, "-"]

        def on_event(ev):
            what = codex_activity(ev)
            if what and progress:
                progress(what)

        code, out, err = run_cli(cmd, prompt, project["path"], proc_holder, on_event)
        last_text = ""
        for line in out.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            new_id = ev.get("thread_id") or ev.get("session_id") or (ev.get("msg") or {}).get("session_id")
            if new_id and not project["sessions"].get("codex"):
                project["sessions"]["codex"] = new_id
            item = ev.get("item") or {}
            if ev.get("type") == "item.completed" and item.get("type") in ("agent_message", "assistant_message"):
                last_text = item.get("text") or last_text
        try:
            file_text = Path(last_file).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            file_text = ""
        text = file_text or last_text
        if code != 0 and not text:
            raise RuntimeError(f"Codex exited with code {code}.\n{(err or out).strip()[-2000:]}")
        return text.strip()
    finally:
        try:
            os.remove(last_file)
        except OSError:
            pass


ASK = {"claude": ask_claude, "codex": ask_codex}


# ---------------------------------------------------------------- relay worker

class ProjectWorker:
    def __init__(self, pid):
        self.pid = pid
        self.jobs = queue.Queue()
        self.status = "idle"
        self.agent = None      # agent working now
        self.started = None    # when it started
        self.activity = []     # recent steps: [{"t": time, "text": ...}]
        self.stop_flag = threading.Event()
        self.proc_holder = {"proc": None}
        threading.Thread(target=self.loop, daemon=True).start()

    def stop(self):
        self.stop_flag.set()
        while not self.jobs.empty():
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                break
        proc = self.proc_holder.get("proc")
        if proc and proc.poll() is None:
            kill_tree(proc)

    def submit(self, target, sender, text, relay, max_hops, mode):
        self.stop_flag.clear()
        self.jobs.put({"target": target, "sender": sender, "text": text,
                       "relay": relay, "hops_left": max_hops, "mode": mode})

    def loop(self):
        while True:
            job = self.jobs.get()
            if self.stop_flag.is_set():
                continue
            try:
                self.handle(job)
            except Exception as e:  # never let the worker die
                if self.stop_flag.is_set():
                    add_message(self.pid, "bridge", "user", "Stopped.", kind="info")
                else:
                    add_message(self.pid, "bridge", "user", f"Error: {e}", kind="error")
            finally:
                if self.jobs.empty():
                    self.status = "idle"

    def handle(self, job):
        target = job["target"]
        p = read_project(self.pid)
        if p is None:
            return
        first = not p["sessions"].get(target)
        mode = job.get("mode") if job.get("mode") in MODES else "build"
        who = "the user" if job["sender"] == "user" else AGENTS[job["sender"]]
        rules = MODE_RULES[mode].format(other=AGENTS[OTHER[target]], done=DONE_MARK, ask=ASK_MARK)
        prompt = f"{rules} {SHORT_RULE}\n\n[From {who}]\n{job['text']}"
        if first:
            pre = PREAMBLE.format(me=AGENTS[target], other=AGENTS[OTHER[target]],
                                  project=p["name"], path=p["path"], done=DONE_MARK)
            prompt = pre + "\n" + prompt
        self.status = f"{AGENTS[target]} is working..."
        self.agent, self.started, self.activity = target, time.time(), []

        def progress(text):
            if self.activity and self.activity[-1]["text"] == text:
                return
            self.activity = (self.activity + [{"t": time.time(), "text": text}])[-8:]

        reply = ASK[target](p, prompt, self.proc_holder, progress)

        def save_sessions(q):
            q["sessions"].update({k: v for k, v in p["sessions"].items() if v})

        update_project(self.pid, save_sessions)
        if self.stop_flag.is_set():
            add_message(self.pid, "bridge", "user", "Stopped.", kind="info")
            return
        other = OTHER[target]
        question, reply = split_ask(reply)
        done = question is None and reply.rstrip().endswith(DONE_MARK)
        # In Build mode one agent's [DONE] is checked by the other before the relay stops.
        confirm = job["relay"] and done and mode == "build" and not job.get("confirming")
        will_relay = job["relay"] and question is None and (not done or confirm) and job["hops_left"] > 0
        add_message(self.pid, target, other if will_relay else "user", reply or "(empty reply)",
                    kind="question" if question else "message")
        if question:
            add_message(self.pid, "bridge", "user",
                        f"{AGENTS[target]} is waiting for your answer. Reply below to continue.", kind="info")
            return
        if will_relay:
            text = reply
            if confirm:
                text = reply + "\n\n" + CONFIRM_DONE.format(who=AGENTS[target], done=DONE_MARK)
            self.jobs.put({"target": other, "sender": target, "text": text, "relay": True,
                           "hops_left": job["hops_left"] - 1, "mode": mode, "confirming": confirm})
        elif job["relay"] and not done:
            add_message(self.pid, "bridge", "user",
                        "Hop limit reached, so the relay paused. Send a message to continue.", kind="info")


WORKERS = {}
WORKERS_LOCK = threading.Lock()


def worker_for(pid):
    with WORKERS_LOCK:
        if pid not in WORKERS:
            WORKERS[pid] = ProjectWorker(pid)
        return WORKERS[pid]


# ---------------------------------------------------------------- web server

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def check_origin(self):
        # Only accept requests from this app's own page.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        return origin is None or urlparse(origin).netloc == host

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            html = (APP_DIR / "ui.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif path == "/api/projects":
            self.send_json({"projects": list_projects(),
                            "clis": {k: bool(shutil.which(k)) for k in AGENTS},
                            "settings": {k: CONFIG.get(k, "") for k in SETTING_KEYS},
                            "efforts": EFFORTS,
                            "version": VERSION})
        elif path.startswith("/api/projects/"):
            pid = path.split("/")[3]
            p = read_project(pid)
            if p is None:
                return self.send_json({"error": "not found"}, 404)
            w = WORKERS.get(pid)
            p["status"] = w.status if w else "idle"
            busy = w is not None and w.status != "idle"
            p["working"] = {"agent": w.agent, "started": w.started, "now": time.time(),
                            "activity": w.activity} if busy else None
            self.send_json(p)
        else:
            self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.check_origin():
            return self.send_json({"error": "forbidden"}, 403)
        parts = urlparse(self.path).path.strip("/").split("/")
        try:
            data = self.body()
        except ValueError:
            return self.send_json({"error": "bad json"}, 400)

        if parts == ["api", "quit"]:
            # A newer copy of Agent Bridge asks this one to close so it can take over.
            if any(w.status != "idle" for w in list(WORKERS.values())):
                return self.send_json({"error": "An agent is working."}, 409)
            self.send_json({"ok": True})
            threading.Thread(target=quit_app, daemon=True).start()
            return

        if parts == ["api", "settings"]:
            new = {}
            for k in SETTING_KEYS:
                v = str(data.get(k) or "").strip()
                if k == "commands":
                    if v not in COMMANDS:
                        return self.send_json({"error": "Commands must be auto or blocked."}, 400)
                    new[k] = v
                    continue
                agent, what = k.split("_")
                if what == "effort" and v and v not in EFFORTS[agent]:
                    return self.send_json({"error": f"Unknown effort level: {v}"}, 400)
                if what == "model" and (len(v) > 80 or any(c.isspace() for c in v)):
                    return self.send_json({"error": "A model name can't contain spaces."}, 400)
                new[k] = v
            CONFIG.update(new)
            saved = {}
            if CONFIG_FILE.exists():
                try:
                    saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                except ValueError:
                    saved = {}
            saved.update(new)
            CONFIG_FILE.write_text(json.dumps(saved, indent=2), encoding="utf-8")
            return self.send_json({"ok": True, "settings": new})

        if parts == ["api", "projects"]:
            name = (data.get("name") or "").strip()
            # Windows "Copy as path" wraps the path in quotes; drop them.
            raw = (data.get("path") or "").strip().strip('"').strip("'").strip()
            path = os.path.abspath(os.path.expanduser(raw))
            if not name or not os.path.isdir(path):
                return self.send_json({"error": "Give a name and a folder that exists (no quotes needed)."}, 400)
            p = {"id": uuid.uuid4().hex[:12], "name": name, "path": path,
                 "sessions": {"claude": None, "codex": None}, "messages": []}
            with STORE_LOCK:
                write_project(p)
            return self.send_json(p)

        if len(parts) == 4 and parts[:2] == ["api", "projects"]:
            pid, action = parts[2], parts[3]
            if read_project(pid) is None:
                return self.send_json({"error": "not found"}, 404)
            if action == "send":
                target = data.get("to")
                text = (data.get("text") or "").strip()
                if target not in AGENTS or not text:
                    return self.send_json({"error": "Pick Claude or Codex and write a message."}, 400)
                relay = bool(data.get("relay", True))
                hops = int(data.get("max_hops") or CONFIG["default_max_hops"])
                mode = data.get("mode") if data.get("mode") in MODES else "build"
                update_project(pid, lambda p: p.update({"mode": mode}))
                add_message(pid, "user", target, text)
                worker_for(pid).submit(target, "user", text, relay, max(0, min(hops, 50)), mode)
                return self.send_json({"ok": True})
            if action == "stop":
                worker_for(pid).stop()
                add_message(pid, "bridge", "user", "Stop requested.", kind="info")
                return self.send_json({"ok": True})
            if action == "reset":
                agent = data.get("agent")
                if agent not in AGENTS:
                    return self.send_json({"error": "bad agent"}, 400)
                update_project(pid, lambda p: p["sessions"].update({agent: None}))
                add_message(pid, "bridge", "user",
                            f"{AGENTS[agent]} will start a fresh session next time.", kind="info")
                return self.send_json({"ok": True})
            if action == "session":
                agent, sid = data.get("agent"), (data.get("session_id") or "").strip()
                if agent not in AGENTS or not sid:
                    return self.send_json({"error": "bad request"}, 400)
                update_project(pid, lambda p: p["sessions"].update({agent: sid}))
                add_message(pid, "bridge", "user",
                            f"{AGENTS[agent]} will continue session {sid}.", kind="info")
                return self.send_json({"ok": True})
            if action == "delete":
                with STORE_LOCK:
                    project_file(pid).unlink(missing_ok=True)
                return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


class Server(ThreadingHTTPServer):
    # On Windows, address reuse lets a second server bind a port that is already in use.
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


def stop_all_agents():
    with WORKERS_LOCK:
        workers = list(WORKERS.values())
    for w in workers:
        w.stop()


RUNNING = {"server": None}  # the server main() is running, so quit_app() can stop it


def quit_app():
    time.sleep(0.3)  # let the reply reach the newer copy first
    try:
        import webview
        windows = list(webview.windows)
    except ImportError:
        windows = []
    if windows:
        for w in windows:
            w.destroy()  # main() then stops the agents and the server
    elif RUNNING["server"]:
        stop_all_agents()
        RUNNING["server"].shutdown()


def running_version(url):
    """The version of the Agent Bridge running at url: "" if it is older than 1.2.0
    (those don't report one), None if no Agent Bridge is running there."""
    from urllib.request import urlopen
    try:
        with urlopen(url + "/api/projects", timeout=2) as r:
            j = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return str(j.get("version", "")) if "projects" in j else None


def take_over(url, host, port):
    """Ask the older Agent Bridge at url to close, then start on its port.
    Returns the new server, or None if it can't be closed (an agent is working)."""
    from urllib.request import Request, urlopen
    try:
        req = Request(url + "/api/quit", data=b"{}", headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as r:
            r.read()
    except Exception:
        return None
    for _ in range(50):  # wait up to 10 seconds for it to let go of the port
        try:
            return Server((host, port), Handler)
        except OSError:
            time.sleep(0.2)
    return None


def notice_page(text, url):
    return ("<!DOCTYPE html><meta charset='utf-8'><body style=\"font:15px/1.6 system-ui,'Segoe UI',sans-serif;"
            "background:#191918;color:#ececea;display:grid;place-items:center;height:100vh;margin:0\">"
            f"<div style='max-width:480px;padding:24px'><h2 style='margin-top:0'>Agent Bridge {VERSION}</h2>"
            f"<p>{text}</p><p><a style='color:#6fa0ef' href='{url}'>Open the running Agent Bridge</a></p></div>")


def open_window(url=None, html=None):
    """Show the app (or a notice page) in its own desktop window.
    Returns False if pywebview isn't available."""
    try:
        import webview
    except ImportError:
        return False
    storage = HOME / "window"
    storage.mkdir(parents=True, exist_ok=True)
    webview.create_window("Agent Bridge", url, html=html, width=1280, height=860, min_size=(760, 520))
    # private_mode=False keeps the last opened project between launches.
    webview.start(private_mode=False, storage_path=str(storage))
    return True  # the window was closed


def main():
    """Usage: bridge.py [--browser | --no-browser]
    Default: open the app in its own window (needs pywebview), else in the browser.
    --browser: always use the browser.  --no-browser: run the server only."""
    host, port = CONFIG["host"], int(CONFIG["port"])
    headless = "--no-browser" in sys.argv
    window = not headless and "--browser" not in sys.argv
    try:
        server = Server((host, port), Handler)
    except OSError:
        if not window:
            raise
        url = f"http://{host}:{port}"
        running = running_version(url)
        newer = running is not None and version_key(VERSION) > version_key(running)
        taken = take_over(url, host, port) if newer and running else None
        if taken:
            server = taken  # the older copy closed and handed us its port
        elif running is None:
            server = Server((host, 0), Handler)  # port used by something else: pick a free one
            port = server.server_address[1]
        else:
            # Agent Bridge is already open. Never start a second server that would run
            # agents on the same projects; show the running one instead.
            notice = None
            if newer:
                notice = (f"An agent is still working in the older Agent Bridge {running} that's open. "
                          "Wait for it to finish, close that window, then open this app again."
                          if running else
                          "An older Agent Bridge is still running, so this version can't start. "
                          "Close it (in Task Manager, end <b>agent-bridge-windows</b>), then open this app again.")
            if open_window(html=notice_page(notice, url)) if notice else open_window(url):
                return
            webbrowser.open(url)
            return
    RUNNING["server"] = server
    url = f"http://{host}:{port}"
    print(f"Agent Bridge is running at {url}  (data in {HOME})")
    for k in AGENTS:
        if not shutil.which(k):
            print(f"Note: `{k}` command not found yet. See README.md to install it.")

    if window:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        if open_window(url):
            stop_all_agents()
            server.shutdown()
            server.server_close()  # free the port at once, for a newer copy taking over
            return
        print("Tip: run `pip install pywebview` to use Agent Bridge in its own window.")
        server.shutdown()
        server = Server((host, port), Handler)  # serve again in the foreground below
        RUNNING["server"] = server

    print("Press Ctrl+C to stop.")
    if not headless:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop_all_agents()
        print("\nBye.")


if __name__ == "__main__":
    main()
