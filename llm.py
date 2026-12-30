"""AIs that are plain models behind a web address: local (Ollama, LM Studio, ...) or cloud.

Claude Code and Codex are complete agents. A plain model can only write text, so this
file gives it what an agent needs: a memory of the conversation, tools to work in the
project folder, and a loop that runs the tools it asks for until it has an answer.

Ollama is used through its own API, because only there the memory size can be set.
Everything else is used through the "OpenAI-compatible" API that nearly all services offer.
Python standard library only (certifi is used if it is installed).
"""
import base64
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import folders
from attach import image_type

# "context" is how many tokens of the conversation are sent to the model at most.
SERVICES = {
    "ollama": {"name": "Ollama", "local": True, "url": "http://127.0.0.1:11434", "context": 16384,
               "get": "https://ollama.com/download"},
    "lmstudio": {"name": "LM Studio", "local": True, "url": "http://127.0.0.1:1234/v1", "context": 8192,
                 "get": "https://lmstudio.ai/download"},
    "openai": {"name": "OpenAI", "url": "https://api.openai.com/v1", "context": 128000,
               "get": "https://platform.openai.com/api-keys"},
    "gemini": {"name": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "context": 128000, "get": "https://aistudio.google.com/apikey"},
    "openrouter": {"name": "OpenRouter", "url": "https://openrouter.ai/api/v1", "context": 128000,
                   "get": "https://openrouter.ai/keys"},
    "deepseek": {"name": "DeepSeek", "url": "https://api.deepseek.com/v1", "context": 64000,
                 "get": "https://platform.deepseek.com/api_keys"},
    "groq": {"name": "Groq", "url": "https://api.groq.com/openai/v1", "context": 64000,
             "get": "https://console.groq.com/keys"},
    "mistral": {"name": "Mistral", "url": "https://api.mistral.ai/v1", "context": 64000,
                "get": "https://console.mistral.ai/api-keys"},
    "xai": {"name": "xAI Grok", "url": "https://api.x.ai/v1", "context": 128000,
            "get": "https://console.x.ai"},
    "custom": {"name": "Other (OpenAI-compatible)", "url": "", "context": 16384},
}
NUDGE = ("(From Agent Bridge, not from the user) You used no tool, so you haven't seen any file and nothing was changed. "
         "If this needs the project's files, use your tools now. If it doesn't, write your reply again without "
         "claiming any work you didn't do.")
NUDGE_FAILED = ("(From Agent Bridge, not from the user) Your last change failed, so no file was changed. Fix the tool call and "
                "make the change now. Code that is only in your reply isn't saved anywhere.")
BLIND = "(You can't see the attached pictures. Say so, and ask a teammate who can see them to describe them.)"
MAX_PICTURES = 6     # of the conversation, the newest ones; each is sent again with every call
PICTURE_SIZE = 4500  # characters of text that take about as much room as a picture
MAX_STEPS = 60       # model calls for one message
CHARS_PER_TOKEN = 3  # a careful guess, so the real count stays under the limit
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".gradle", ".idea", "dist", "build", "target"}


class ServiceError(RuntimeError):
    def __init__(self, text, status=0):
        super().__init__(text)
        self.status = status


# ---------------------------------------------------------------- web requests

def check_url(url):
    """The cleaned-up address, or ValueError. Plain http is only for this computer and private networks:
    elsewhere anyone on the way could read the project files and the key."""
    url = url.strip().rstrip("/")
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.query or u.fragment:
        raise ValueError("Give the address of the service, for example http://127.0.0.1:8080/v1")
    if u.scheme == "http" and not is_private(u.hostname):
        raise ValueError("Use https for a service on the internet.")
    return url


def is_private(host):
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".localhost", ".internal"))


def tls_context():
    if sys.platform != "win32":  # a packed app may not find the system's certificates
        try:
            import certifi
            return ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass
    return ssl.create_default_context()


def send(url, key, body=None, timeout=15, holder=None):
    """Start a request and return the open response. holder["cancel"] ends it from another thread.
    Redirects are not followed, so the key only ever goes to the address the user gave."""
    u = urlparse(url)
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=15, context=tls_context())
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=15)

    headers = {"Accept": "application/json, text/event-stream", "User-Agent": "agent-bridge"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.connect()
        sock = conn.sock
        sock.settimeout(timeout)

        def cancel():
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)  # wakes up a read that is waiting
                if sys.platform == "win32":  # there only closing it does
                    socket.close(sock.detach())
            except OSError:
                pass

        if holder is not None:
            holder["cancel"] = cancel
            if holder.get("stopped"):
                raise ServiceError("Stopped.")
        conn.request("GET" if body is None else "POST", u.path or "/", data, headers)
        r = conn.getresponse()
        r.owner = conn  # keeps the connection open as long as the response is used
        if r.status != 200:
            raise ServiceError(error_text(r), r.status)
        return r
    except (ServiceError, OSError, http.client.HTTPException) as e:
        conn.close()
        if isinstance(e, ServiceError):
            raise
        if isinstance(e, ssl.SSLError):
            raise ServiceError(f"No secure connection to {u.hostname}: {e}")
        if isinstance(e, TimeoutError):
            raise ServiceError(f"{u.hostname} didn't answer in time.")
        raise ServiceError(f"Can't reach {u.netloc}. Is it running, and is the address right?")


def error_text(r):
    raw = r.read(20000).decode("utf-8", "replace")
    try:
        j = json.loads(raw)
        j = j[0] if isinstance(j, list) and j else j
        e = j.get("error", j) if isinstance(j, dict) else j
        detail = (e.get("message") or json.dumps(e)) if isinstance(e, dict) else str(e)
    except ValueError:
        detail = re.sub(r"<[^>]+>|\s+", " ", raw)
    hint = {401: "The key was refused. ", 403: "The key isn't allowed to do this. ", 402: "The account needs credit. ",
            404: "The model or address wasn't found. ", 429: "The service's usage limit was reached. "}.get(r.status, "")
    return f"{hint}{detail.strip()[:600]} (code {r.status})"


def read_json(r):
    try:
        return json.loads(r.read().decode("utf-8"))
    except (ValueError, OSError, http.client.HTTPException):
        raise ServiceError("The answer wasn't in the expected format. Is the address right?")
    finally:
        r.owner.close()


def list_models(service, url, key):
    """Names of the models the service offers."""
    if service == "ollama":
        found = [m.get("name") for m in read_json(send(url + "/api/tags", key)).get("models") or []]
        found = [m for m in found if m and "embed" not in m]  # those can't chat
    else:
        j = read_json(send(url + "/models", key))
        rows = j.get("data") if isinstance(j, dict) else j
        found = [m.get("id") for m in rows or [] if isinstance(m, dict)]
    return sorted((m[len("models/"):] if m.startswith("models/") else m for m in found if m), key=str.lower)


# ---------------------------------------------------------------- one call to the model

def call_model(spec, key, messages, tools, context, timeout, holder, on_part):
    """Send the conversation and return the model's message: {"content", "tool_calls", ...}.
    on_part("thinking" or "writing") is called while the answer comes in."""
    native = spec["service"] == "ollama"
    body = {"model": spec["model"], "messages": [to_ollama(m) for m in messages] if native else messages,
            "stream": True}
    if tools:
        body["tools"] = tools
    if native:
        # Without num_predict a small model that gets stuck would write forever.
        body["options"] = {"num_ctx": context, "num_predict": max(1024, min(8192, context // 4))}
    url = spec["url"] + ("/api/chat" if native else "/chat/completions")
    for attempt in range(4):
        try:
            r = send(url, key, body, timeout, holder)
            break
        except ServiceError as e:
            busy = e.status in (429, 500, 502, 503, 504, 529)
            if not busy or attempt == 3 or holder.get("stopped"):
                raise
            on_part("waiting: the service is busy")
            for _ in range(20 * 2 ** attempt):  # 2, 4, then 8 seconds
                if holder.get("stopped"):
                    raise
                time.sleep(0.1)
    out = {"role": "assistant", "content": ""}
    calls = []
    ended = cut = False
    try:
        streaming = native or "json" not in (r.getheader("Content-Type") or "")
        for part in (stream(r) if streaming else [json.loads(r.read().decode("utf-8"))]):
            if part is None:
                ended = True
                break
            if part.get("error"):
                e = part["error"]
                raise ServiceError(str(e.get("message") or e) if isinstance(e, dict) else str(e))
            if native:
                delta = part.get("message") or {}
                ended = ended or bool(part.get("done"))
                cut = cut or part.get("done_reason") == "length"
            else:
                choice = (part.get("choices") or [{}])[0]
                delta = choice.get("delta") or choice.get("message") or {}
                ended = ended or bool(choice.get("finish_reason")) or not streaming
                cut = cut or choice.get("finish_reason") == "length"
            thought = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking")
            if thought:
                on_part("thinking")
                if delta.get("reasoning_content"):  # some services want it back while tools are used
                    out["reasoning_content"] = out.get("reasoning_content", "") + delta["reasoning_content"]
            if isinstance(delta.get("content"), str) and delta["content"]:
                on_part("writing its reply")
                before = len(out["content"]) // 200
                out["content"] += delta["content"]
                if len(out["content"]) // 200 > before and repeating(out["content"]):
                    ended = cut = True
                    break
            for c in delta.get("tool_calls") or []:
                add_call(calls, c)
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise ServiceError("Stopped." if holder.get("stopped") else f"The connection was lost: {e}")
    finally:
        r.owner.close()
    if holder.get("stopped"):
        raise ServiceError("Stopped.")
    if not ended:
        raise ServiceError("The connection was lost in the middle of the reply.")
    n = repeating(out["content"])
    if n:
        out["content"] = out["content"].rstrip()[:-5 * n]
    if cut and not calls:
        out["content"] += "\n\n(Agent Bridge cut this reply off: it was too long or kept repeating itself.)"
    out["content"] = re.sub(r"^\s*<think>.*?</think>\s*", "", out["content"], flags=re.S)
    if not calls and tools:
        calls = written_calls(out["content"], {t["function"]["name"] for t in tools})
        if calls:
            out["content"] = ""
    if calls:
        out["tool_calls"] = calls
    return out


def repeating(text):
    """The length of the piece that a stuck model writes again and again at the end, or 0."""
    t = text.rstrip()[-3000:]
    return next((n for n in range(8, len(t) // 6 + 1) if t.endswith(t[-n:] * 6) and len(set(t[-n:])) > 3), 0)


def stream(r):
    """The JSON parts of a streamed answer; None at the end marker. Ollama sends bare lines, others "data: ..."."""
    for raw in r:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if line == "[DONE]":
            yield None
            return
        if line.startswith("{"):
            yield json.loads(line)


def add_call(calls, c):
    """Add a (piece of a) tool call. Pieces of one call share an index."""
    fn = c.get("function") or {}
    args = fn.get("arguments")
    if isinstance(args, dict):  # Ollama
        args = json.dumps(args)
    index = c.get("index")
    known = None
    if isinstance(args, str) and index is not None:
        known = next((x for x in calls if x.get("_i") == index and (not c.get("id") or c["id"] == x["id"])), None)
    if index is None and not fn.get("name") and calls:
        known = calls[-1]
    if known:
        known["function"]["name"] += fn.get("name") or ""
        known["function"]["arguments"] += args or ""
        return
    extra = {k: v for k, v in c.items() if k not in ("index", "id", "type", "function")}
    calls.append({**extra, "_i": index, "id": c.get("id") or "call_" + uuid.uuid4().hex[:12], "type": "function",
                  "function": {"name": fn.get("name") or "", "arguments": args or ""}})


def written_calls(text, names):
    """Small models sometimes write a tool call as text: {"name": "read_file", "arguments": {...}}."""
    t = re.sub(r"^```\w*\s*|\s*```$|</?tool_call>", "", text.strip()).strip()
    if not t.startswith("{"):
        return []
    try:
        j = json.loads(t)
    except ValueError:
        return []
    if j.get("name") not in names or not isinstance(j.get("arguments"), dict):
        return []
    calls = []
    add_call(calls, {"function": j})
    return calls


def to_ollama(m):
    """Our messages are in the OpenAI form; Ollama wants arguments as objects."""
    out = {"role": m["role"], "content": m.get("content") or ""}
    if m.get("tool_calls"):
        out["tool_calls"] = [{"function": {"name": c["function"]["name"], "arguments": arguments(c) or {}}}
                             for c in m["tool_calls"]]
    if m.get("name"):
        out["tool_name"] = m["name"]
    if m.get("images"):
        out["images"] = [data for _, data in m["images"]]
    return out


def arguments(call):
    try:
        a = json.loads(call["function"]["arguments"] or "{}")
    except ValueError:
        return None
    return a if isinstance(a, dict) else None


def ollama_model(url, model):
    """(context length the model was made for, whether it can use tools, whether it can see); None where unknown."""
    try:
        j = read_json(send(url + "/api/show", None, {"model": model}))
    except ServiceError as e:
        if e.status == 404:
            raise ServiceError(f"Ollama doesn't have the model {model}. Get it with: ollama pull {model}")
        raise
    size = next((v for k, v in (j.get("model_info") or {}).items() if k.endswith(".context_length")), None)
    caps = j.get("capabilities")
    known = isinstance(caps, list)
    return size if isinstance(size, int) else None, "tools" in caps if known else None, "vision" in caps if known else None


# ---------------------------------------------------------------- tools

def tool(name, about, **params):
    need = [k for k, v in params.items() if not v.startswith("Optional")]
    kinds = {"start_line": "integer", "end_line": "integer"}
    return {"type": "function", "function": {"name": name, "description": about, "parameters": {
        "type": "object", "required": need,
        "properties": {k: {"type": kinds.get(k, "string"), "description": v} for k, v in params.items()}}}}


READ_TOOLS = [
    tool("list_files", "List the files in the project folder, in a folder inside it, or in any other folder on this computer.",
         path="Optional. Folder, relative to the project, or a full path. Default: the whole project."),
    tool("read_file", "Read a text file of the project, or anywhere on this computer.", path="File, relative to the project, or a full path",
         start_line="Optional. First line to read", end_line="Optional. Last line to read"),
    tool("search", "Find a piece of text in the project's files, or in another folder (not case-sensitive).", text="The text to find",
         path="Optional. Folder to search in, relative to the project, or a full path"),
]
WRITE_TOOLS = [
    tool("write_file", "Create a file, or replace a whole file. To change part of a file use edit_file.",
         path="File, relative to the project", content="The complete new content"),
    tool("edit_file", "Replace one piece of text in a file.", path="File, relative to the project",
         old_text="The exact text to replace. It must be in the file exactly once", new_text="The new text"),
]
RUN_TOOLS = [
    tool("run_command", "Run a command in the project folder, for example the tests. Stops after 10 minutes. "
         + ("Windows cmd.exe syntax." if sys.platform == "win32" else "sh syntax."), command="The command"),
]


class ToolError(Exception):
    pass


class Tools:
    """The model may read files anywhere except where sign-ins and keys are kept (closed), and change them in the project
    folder and the other folders the user named (also)."""

    def __init__(self, root, run=None, limit=20000, also=(), closed=()):
        self.extra = set()  # attached files: it may read them, though they are in a closed folder
        self.also, self.closed = [Path(p).resolve() for p in also], [*folders.credentials(), *(Path(p).resolve() for p in closed)]
        self.root, self.run, self.limit = Path(root).resolve(), run, limit
        self.seen = {}  # file -> its content when the model last saw or wrote all of it
        self.used, self.changed, self.failed = 0, [], False  # what was really done, whatever the model says about it

    def find(self, path, change=False):
        try:
            p = (self.root / str(path or ".")).resolve()  # also follows links, so they can't lead outside
        except (OSError, ValueError):
            raise ToolError("That path isn't valid.")
        if p in self.extra and not change:
            return p
        top = next((t for t in (self.root, *self.also) if folders.inside(p, t)), None)
        if sys.platform == "win32" and any(":" in x for x in p.parts[1:]):
            raise ToolError("That path isn't valid.")
        if change and not top:
            raise ToolError("You can read files there, but not change them. You can change files in: "
                            + ", ".join(str(t) for t in (self.root, *self.also)))
        if not top and self.shut(p):
            raise ToolError("Sign-ins and keys are kept there, so it is off limits.")
        parts = [x.lower().rstrip(". ") for x in (p.relative_to(top).parts if top else p.parts)]
        if change and ".git" in parts:
            raise ToolError("Files in .git can't be changed.")
        if any(self.secret(x) for x in parts):
            raise ToolError("This file usually holds passwords or keys, so it is off limits. Ask the user if you need it.")
        return p

    @staticmethod
    def secret(name):
        if name.endswith((".example", ".sample", ".template")):
            return False
        return (name == ".env" or name.startswith((".env.", ".env:", "id_rsa", "id_ed25519"))
                or name.endswith((".pem", ".key", ".pfx", ".p12", ".jks", ".keystore")))

    def shut(self, p):
        """Outside the project: where sign-ins and keys are kept."""
        return any(folders.inside(p, c) for c in self.closed) or p.name.lower() in (
            ".npmrc", ".netrc", "_netrc", ".pypirc", ".git-credentials", "credentials", "credentials.json")

    def files(self, folder, seconds=20):
        stop, own = time.monotonic() + seconds, any(folders.inside(folder, t) for t in (self.root, *self.also))
        for base, dirs, names in os.walk(folder):
            if not own and time.monotonic() > stop:  # such as a whole drive
                return
            dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and (own or not self.shut(Path(base) / d)))
            for n in sorted(names):
                if not self.secret(n.lower()) and (own or not self.shut(Path(base) / n)):
                    yield Path(base) / n

    def name(self, p):
        return (p.relative_to(self.root) if folders.inside(p, self.root) else p).as_posix()

    def text(self, p):
        if not p.is_file():
            raise ToolError(self.not_there("file"))
        if p.stat().st_size > 5_000_000:
            raise ToolError("The file is too large.")
        raw = p.read_bytes()
        if b"\0" in raw[:8000]:
            raise ToolError("This isn't a text file.")
        return raw.decode("utf-8", "replace")

    def not_there(self, what):
        some = [self.name(p) for p, _ in zip(self.files(self.root), range(40))]
        return f"There is no such {what}. The project has: {', '.join(some) or 'no files yet'}"

    def list_files(self, path=None):
        folder = self.find(path)
        if not folder.is_dir():
            raise ToolError(self.not_there("folder"))
        out, size = [], 0
        for p in self.files(folder):
            out.append(self.name(p))
            size += len(out[-1]) + 1
            if len(out) >= 500 or size > self.limit:
                out.append("... and more. Give a folder to see its files.")
                break
        return "\n".join(out) or "(empty)"

    def read_file(self, path, start_line=None, end_line=None):
        p = self.find(path)
        lines = self.text(p).splitlines()
        a = max(1, int(start_line or 1))
        b = min(len(lines), int(end_line or len(lines)))
        out = "\n".join(lines[a - 1:b])
        if len(out) > self.limit:
            out = out[:self.limit]
            b = a + out.count("\n")
            return f"{out}\n... cut at line {b} of {len(lines)}. Read on with start_line."
        if a == 1 and b == len(lines):
            self.seen[p] = p.read_bytes()
        return out or "(empty)"

    def search(self, text, path=None):
        if not text:
            raise ToolError("Give the text to find.")
        hits = []
        for p in self.files(self.find(path)):
            try:
                self.find(p)  # a link may lead to a closed folder
                if p.stat().st_size > 1_000_000:
                    continue
                lines = self.text(p).splitlines()
            except (ToolError, OSError):
                continue
            for i, line in enumerate(lines, 1):
                if text.lower() in line.lower():
                    hits.append(f"{self.name(p)}:{i}: {line.strip()[:200]}")
                    if len(hits) >= 60:
                        return "\n".join(hits) + "\n... and more."
        return "\n".join(hits) or "Not found."

    def write_file(self, path, content):
        p = self.find(path, change=True)
        if p == self.root or p.is_dir():
            raise ToolError("That is a folder.")
        new = not p.exists()
        # Replacing a file unseen would lose what is in it, or what a teammate just added.
        if not new and p.stat().st_size and self.seen.get(p) != p.read_bytes():
            raise ToolError("This file already has content that you haven't read, or it changed since. "
                            "Read all of it first. To add or change a part, use edit_file.")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(str(content).encode("utf-8"))
        self.note_change(p)
        return "Created." if new else "Replaced."

    def note_change(self, p):
        self.seen[p] = p.read_bytes()
        if self.name(p) not in self.changed:
            self.changed.append(self.name(p))

    def edit_file(self, path, old_text, new_text):
        p = self.find(path, change=True)
        self.text(p)  # checks that it is a text file
        try:
            now = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise ToolError("The file isn't in UTF-8, so it can't be edited safely.")
        if "\r\n" in now:  # the model sees and writes plain line ends
            old_text, new_text = (re.sub(r"\r?\n", "\r\n", x) for x in (old_text, new_text))
        n = now.count(old_text) if old_text else 0
        if n != 1:
            raise ToolError("old_text isn't in the file. Read the file again." if not n else
                            f"old_text is in the file {n} times. Give more of the text around it.")
        p.write_bytes(now.replace(old_text, new_text).encode("utf-8"))
        self.note_change(p)
        return "Changed."

    def run_command(self, command):
        out = self.run(command)
        return out if len(out) <= self.limit else out[:self.limit // 4] + "\n...\n" + out[-self.limit * 3 // 4:]

    def use(self, call, allowed):
        """Run one tool call. Problems come back as text, so the model can correct itself."""
        name, args = call["function"]["name"], arguments(call)
        if name not in allowed:
            return f"Error: there is no tool {name} here."
        if args is None:
            return "Error: the arguments weren't valid JSON."
        self.used += 1
        known = next(t for t in READ_TOOLS + WRITE_TOOLS + RUN_TOOLS if t["function"]["name"] == name)
        wants = known["function"]["parameters"]
        args = {k: v for k, v in args.items() if k in wants["properties"] and v is not None}
        missing = [k for k in wants["required"] if k not in args]
        changes = name in ("write_file", "edit_file")
        try:
            if missing:
                raise ToolError(f"{name} also needs: {', '.join(missing)}. Call it again with everything filled in.")
            for k, v in args.items():
                if wants["properties"][k]["type"] == "string" and not isinstance(v, str):
                    raise ToolError(f"{k} must be text.")
            out = str(getattr(self, name)(**args))
            self.failed = self.failed and not changes
            return out
        except (ToolError, OSError, ValueError, TypeError) as e:
            self.failed = self.failed or changes
            return f"Error: {e}"


def activity(call):
    a = arguments(call) or {}
    name = call["function"]["name"]
    what = " ".join(str(a.get("command") or a.get("text") or a.get("path") or "").split())[:80]
    verb = {"list_files": "looking at the files", "read_file": "reading", "search": "searching for", "write_file": "writing",
            "edit_file": "editing", "run_command": "running"}.get(name, "using " + name)
    return f"{verb} {what}".strip()


# ---------------------------------------------------------------- memory

def size(m):
    return len(m.get("content") or "") + PICTURE_SIZE * len(m.get("images") or []) + sum(len(c["function"]["arguments"]) + 60 for c in m.get("tool_calls") or []) + 20


def fit(messages, limit):
    """The newest part of the conversation that fits in limit characters. What the model has to
    answer now (the last user message and the newest steps) is kept longest."""
    out = [dict(m) for m in messages]

    def total():
        return sum(map(size, out))

    for m in out[:-4]:  # old tool results first
        if total() <= limit:
            return out
        if m["role"] == "tool" and len(m["content"]) > 300:
            m["content"] = m["content"][:200] + "\n... (shortened)"
    while total() > limit:  # then whole old exchanges
        nxt = next((i for i, m in enumerate(out) if i and m["role"] == "user"), None)
        if nxt is None:
            break
        del out[:nxt]
    while total() > limit:  # then old steps of the current one: an assistant message with its tool results
        steps = [i for i, m in enumerate(out) if m["role"] == "assistant"]
        if len(steps) < 2:
            break
        del out[steps[0]:steps[1]]
    if total() > limit:
        share = max(500, limit // max(1, len(out)) - 100)
        for m in out:
            if len(m.get("content") or "") > share:
                m["content"] = m["content"][:share // 2] + "\n... (shortened) ...\n" + m["content"][-share // 2:]
    return out


def load_history(file):
    try:
        got = json.loads(file.read_text(encoding="utf-8"))
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def save_history(file, messages):
    keep = [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, file)


# ---------------------------------------------------------------- the agent

def ask(spec, key, root, system, message, file, holder, progress, write=False, run=None, timeout=1800, files=None, also=(), closed=(), guides=()):
    """Give the model a message and return its reply, after running the tools it asks for.
    file keeps its memory of the conversation; run(command) runs a command, or None if it may not."""
    context = int(spec.get("context") or 0) or SERVICES[spec["service"]]["context"]
    use_tools = sees = True
    if spec["service"] == "ollama":
        most, can, see = ollama_model(spec["url"], spec["model"])
        context = min(context, most or context)
        use_tools, sees = can is not False, see is not False
    lock = threading.Lock()
    new = []  # messages that arrive while it works
    state = {"closed": False}

    def steer(text, job):
        with lock:
            if state["closed"]:
                return False
            new.append((text, job))
            return True

    holder["steer"] = steer
    box = Tools(root, run, limit=max(2000, min(20000, context * CHARS_PER_TOKEN // 5)), also=also, closed=closed)
    box.extra.update(Path(g).resolve() for g in guides)  # skills it may read
    messages = load_history(file)
    messages.append(with_files(message, files, box))
    holder["changed"] = box.changed
    last, repeats, nudges = None, 0, 0
    try:
        for _ in range(MAX_STEPS):
            tools = (READ_TOOLS + (WRITE_TOOLS if write else []) + (RUN_TOOLS if run else [])) if use_tools else []
            intro = system + "\n\n" + abilities(tools)
            room = context * CHARS_PER_TOKEN * 3 // 4 - len(intro) - len(json.dumps(tools))  # a quarter is for the reply
            sent = [{"role": "system", "content": intro}] + clean(fit(messages, max(2000, room)), spec["service"], sees)
            try:
                got = call_model(spec, key, sent, tools, context, timeout, holder, progress)
            except ServiceError as e:
                if tools and e.status in (400, 404, 422) and re.search(r"tool|function.?call", str(e), re.I):
                    use_tools = False  # this model can't use tools: it can still take part in the talk
                    continue
                if sees and e.status in (400, 404, 415, 422) and any(m.get("images") for m in messages):
                    sees = False  # most likely a model for text only
                    continue
                raise
            messages.append(got)
            calls = got.get("tool_calls")
            if calls:
                if got["content"] and holder.get("notes"):
                    holder["notes"](got["content"])
                allowed = {t["function"]["name"] for t in tools}
                for c in calls:
                    if holder.get("stopped"):
                        raise ServiceError("Stopped.")
                    progress(activity(c))
                    same = (c["function"]["name"], c["function"]["arguments"])
                    repeats = repeats + 1 if same == last else 0
                    last = same
                    result = box.use(c, allowed) if repeats < 3 else \
                        "Error: you keep making the same call. Do something else, or write your reply."
                    messages.append({"role": "tool", "tool_call_id": c["id"], "name": c["function"]["name"],
                                     "content": result})
                if repeats >= 6:
                    raise ServiceError(f"{spec['name']} got stuck repeating the same step.")
            if write and tools and not calls and nudges < 2 and (box.failed or not (box.used or nudges)):
                nudges += 1  # small models like to say it's done without doing it
                messages.append({"role": "user", "content": NUDGE_FAILED if box.failed else NUDGE})
                continue
            with lock:
                arrived, new[:] = list(new), []
                if not calls and not arrived:
                    state["closed"] = True
            for text, job in arrived:
                progress("read the new message")
                messages.append(with_files(text, (job or {}).get("files"), box))
            save_history(file, messages)
            if state["closed"]:
                return got["content"].strip()
            if not calls and got["content"] and holder.get("interim"):
                holder["interim"](got["content"].strip())  # answered just before the new message came in
        raise ServiceError(f"{spec['name']} stopped after {MAX_STEPS} steps without finishing. Send a message to let it go on.")
    finally:
        with lock:
            state["closed"] = True
            missed, new[:] = [job for _, job in new], []
        if not holder.get("stopped") and holder.get("late"):
            for job in missed:  # it ended before reading these: they are handled as new messages
                holder["late"](job)


def with_files(text, files, box):
    """A message from the user with the attached files: pictures to look at, short texts written out."""
    m = {"role": "user", "content": text}
    for f in files or []:
        box.extra.add(Path(f["path"]).resolve())
        if f["image"]:
            m.setdefault("images", []).append(f["small"])
            continue
        try:
            words = box.text(Path(f["path"]))
        except (ToolError, OSError) as e:
            words = f"(You can't read this file: {e} Ask a teammate who can open it.)"
        cut = len(words) > box.limit
        m["content"] += f"\n\n--- {f['name']} ---\n{words[:box.limit]}" + ("\n... (cut: the file is longer)" if cut else "")
    return m


def pictures(paths):
    """The pictures that still exist, as (type, base64)."""
    out = []
    for path in paths:
        try:
            kind = image_type(path)
            if kind:
                out.append((kind, base64.b64encode(Path(path).read_bytes()).decode("ascii")))
        except OSError:
            pass
    return out


def clean(messages, service, sees=True):
    """Without our own bookkeeping fields. Only Ollama wants the tool's name with its result."""
    out, left = [], MAX_PICTURES
    keep = {}
    for i in range(len(messages) - 1, -1, -1):  # the newest pictures
        paths = (messages[i].get("images") or [])[:left]
        keep[i], left = paths, left - len(paths)
    for i, m in enumerate(messages):
        m = dict(m)
        paths = m.pop("images", None)
        if paths and not sees:
            m["content"] += "\n\n" + BLIND
        elif keep[i]:
            found = pictures(keep[i])
            if found and service == "ollama":
                m["images"] = found
            elif found:
                m["content"] = [{"type": "text", "text": m["content"]}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{kind};base64,{data}"}} for kind, data in found]
        if m.get("tool_calls"):
            m["tool_calls"] = [{k: v for k, v in c.items() if k != "_i"} for c in m["tool_calls"]]
        if service != "ollama":
            m.pop("name", None)
        out.append(m)
    return out


def abilities(tools):
    names = {t["function"]["name"] for t in tools}
    if not names:
        return ("You have no tools in this chat: you can't open or change files or run anything. Work with what the "
                "messages contain, never claim you did more, and ask a teammate to do the rest.")
    text = "Use your tools to look at the real files before you say anything about them. Paths are relative to the project, or full paths for files elsewhere."
    if "write_file" in names:
        text += " Make changes yourself with your tools; don't just show the code."
    else:
        text += " You can't change files right now: describe the change and ask a teammate to make it."
    if "run_command" not in names:
        text += " You can't run commands: ask a teammate to run the tests, and never claim that you ran something."
    return text
