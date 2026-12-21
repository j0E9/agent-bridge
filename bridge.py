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

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "timeout_minutes": 30,
    "default_max_hops": 6,
    # Extra arguments; change these if your CLI versions use different flags.
    "claude_args": ["--permission-mode", "acceptEdits"],
    "codex_new_args": ["--sandbox", "workspace-write"],
    "codex_resume_args": [],
}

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
- Keep replies focused: say what you did or propose, which files you changed, and what you need from {other}.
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


def run_cli(cmd, prompt, cwd, proc_holder):
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", **kwargs,
    )
    proc_holder["proc"] = proc
    try:
        out, err = proc.communicate(prompt, timeout=CONFIG["timeout_minutes"] * 60)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        raise RuntimeError(f"Timed out after {CONFIG['timeout_minutes']} minutes.")
    finally:
        proc_holder["proc"] = None
    return proc.returncode, out, err


def ask_claude(project, prompt, proc_holder):
    cmd = [find_cli("claude"), "-p", "--output-format", "json", *CONFIG["claude_args"]]
    sid = project["sessions"].get("claude")
    if sid:
        cmd += ["--resume", sid]
    code, out, err = run_cli(cmd, prompt, project["path"], proc_holder)
    data = None
    for line in reversed(out.strip().splitlines()):
        try:
            data = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(data, dict):
        raise RuntimeError(f"Claude exited with code {code}.\n{(err or out).strip()[-2000:]}")
    if data.get("session_id"):
        project["sessions"]["claude"] = data["session_id"]
    text = data.get("result") or ""
    if data.get("is_error") and not text:
        raise RuntimeError(f"Claude reported an error: {json.dumps(data)[:2000]}")
    return text.strip()


def ask_codex(project, prompt, proc_holder):
    fd, last_file = tempfile.mkstemp(prefix="bridge-codex-", suffix=".txt")
    os.close(fd)
    try:
        cmd = [find_cli("codex"), "exec", "--json", "--skip-git-repo-check",
               "--output-last-message", last_file]
        tid = project["sessions"].get("codex")
        if tid:
            cmd += ["resume", tid, *CONFIG["codex_resume_args"], "-"]
        else:
            cmd += [*CONFIG["codex_new_args"], "-"]
        code, out, err = run_cli(cmd, prompt, project["path"], proc_holder)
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
            proc.kill()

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
        prompt = f"{rules}\n\n[From {who}]\n{job['text']}"
        if first:
            pre = PREAMBLE.format(me=AGENTS[target], other=AGENTS[OTHER[target]],
                                  project=p["name"], path=p["path"], done=DONE_MARK)
            prompt = pre + "\n" + prompt
        self.status = f"{AGENTS[target]} is working..."
        reply = ASK[target](p, prompt, self.proc_holder)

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
                            "clis": {k: bool(shutil.which(k)) for k in AGENTS}})
        elif path.startswith("/api/projects/"):
            pid = path.split("/")[3]
            p = read_project(pid)
            if p is None:
                return self.send_json({"error": "not found"}, 404)
            w = WORKERS.get(pid)
            p["status"] = w.status if w else "idle"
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


def main():
    host, port = CONFIG["host"], int(CONFIG["port"])
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}"
    print(f"Agent Bridge is running at {url}  (data in {HOME})")
    print("Press Ctrl+C to stop.")
    for k in AGENTS:
        if not shutil.which(k):
            print(f"Note: `{k}` command not found yet. See README.md to install it.")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye.")


if __name__ == "__main__":
    main()
