"""Installs Claude Code and Codex, and signs in to them, so nobody has to type commands.

Installing runs each maker's own install script, downloaded from its official address. The scripts need
no Node.js and no administrator, and check what they download. Signing in opens a terminal window with the
AI's own sign-in command, so Agent Bridge never sees a password.
An added Claude or Codex can have its own account: it then keeps its sign-in in a folder of its own.
Python standard library only.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

import llm

WINDOWS = sys.platform == "win32"
TOOLS = {
    "claude": {"name": "Claude", "site": "Claude", "script": "https://claude.ai/install", "shell": "bash",
               "login": ["auth", "login"], "status": ["auth", "status"], "logout": ["auth", "logout"],
               "home": "CLAUDE_CONFIG_DIR", "keys": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")},
    "codex": {"name": "Codex", "site": "ChatGPT", "script": "https://chatgpt.com/codex/install", "shell": "sh",
              "login": ["login"], "status": ["login", "status"], "logout": ["logout"],
              "home": "CODEX_HOME", "keys": ("CODEX_API_KEY", "CODEX_ACCESS_TOKEN")},
}
INSTALL_MINUTES = 20
LIMITS_MINUTES = 5  # how old the shown limits may get
SIGN_IN_MINUTES = 15


def folders():
    """Where the install scripts and npm put the commands. An app started from the desktop often
    doesn't get these from the system, and a running one never hears of new ones."""
    home = Path.home()
    if WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        return [home / ".local/bin", local / "Programs/OpenAI/Codex/bin", roaming / "npm"]
    return [home / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), home / ".npm-global/bin"]


def add_folders():
    path = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join([p for p in path if p] + [str(f) for f in folders() if str(f) not in path])


def clean_env(kind=None, home=None):
    """The packed Linux app points programs at its own libraries, which breaks other programs.
    With home, the AI uses the account in that folder, not the computer's, nor a key set on the computer."""
    env = dict(os.environ)
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        before = env.pop(name + "_ORIG", None)
        if getattr(sys, "frozen", False):
            env.pop(name, None)
        if before:
            env[name] = before
    if home:
        for name in TOOLS[kind]["keys"]:
            env.pop(name, None)
        env[TOOLS[kind]["home"]] = str(home)
    return env


def install_env():
    env = {**clean_env(), "CODEX_NON_INTERACTIVE": "1"}
    if WINDOWS:  # Codex's script needs Windows' own tar; the one that comes with Git can't read C: paths
        system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        env["PATH"] = system + os.pathsep + env.get("PATH", "")
    return env


def hidden():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}


def run(cmd, timeout=40, env=None):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env or clean_env(), **hidden())


def signed_in(name, exe, env=None):
    """Whether it's signed in (None if the command can't tell), and the account's email if it says so."""
    try:
        r = run([exe, *TOOLS[name]["status"]], env=env)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    if name == "claude":
        try:
            said = json.loads(r.stdout)
            return bool(said["loggedIn"]), str(said.get("email") or "") if said["loggedIn"] else ""
        except (ValueError, KeyError, TypeError):
            return None, ""
    said = (r.stdout + r.stderr).lower()
    if "not logged in" in said:
        return False, ""
    return (True, codex_account(exe, env)) if r.returncode == 0 and "logged in" in said else (None, "")


def codex_account(exe, env=None):
    """`codex login status` doesn't say whose account it is, but its app server does."""
    return str((codex_ask(exe, env, "account/read", {"refreshToken": False}).get("account") or {}).get("email") or "")


LIMIT = re.compile(r"\blimits?\b|out of credits|credits?[^\n]{0,20}(depleted|used up)|too many requests", re.I)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def reset_time(text, now=None):
    """The time in "resets Dec 26, 9:50pm" or "try again at 9:50 PM", in seconds. 0 if there is none."""
    m = re.search(r"(?:resets|again)(?: at| on)? (?:(" + "|".join(MONTHS) + r")[a-z]* (\d{1,2})(?:st|nd|rd|th)?(?:, (\d{4}))?(?:,| at)* )?"
                  r"(\d{1,2})(?::(\d\d))? ?([ap])m\b", text, re.I)
    if not m:
        return 0
    now = now or time.time()
    today = time.localtime(now)
    hour = int(m[4]) % 12 + (12 if m[6].lower() == "p" else 0)
    month = MONTHS.index(m[1].lower()) + 1 if m[1] else today.tm_mon
    year, day = int(m[3] or today.tm_year), int(m[2] or today.tm_mday)

    def at(year, day):
        return time.mktime((year, month, day, hour, int(m[5] or 0), 0, 0, 0, -1))
    try:
        found = at(year, day)
        if found < now and not m[1]:
            found = at(year, day + 1)  # mktime knows how long each month is
        elif found < now - 86400 * 30 and not m[3]:
            found = at(year + 1, day)
        return found
    except (ValueError, OverflowError):
        return 0


def limits(kind, exe, env=None):
    """How much of its limits an account has left: [{"name": "Week", "left": 94, "resets": "Jan 1, 7:30pm"}].
    Both only tell percentages, not tokens. Asking is free. Empty if it doesn't say, for example with an API key."""
    try:
        if kind == "claude":
            r = run([exe, "-p", "/usage", "--output-format", "json", "--no-session-persistence"], env=env)
            return claude_limits(json.loads(r.stdout)["result"])
        return codex_limits(codex_ask(exe, env, "account/rateLimits/read", {"excludeResetCreditDetails": True}))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return []


def claude_limits(text):
    out = []
    for what, which, used, rest in re.findall(r"(?m)^Current (session|week)(?: \(([^)]*)\))?: (\d+)% used(.*)$", text):
        name = "Week" if what == "week" else "5 hours"
        if which and which != "all models":
            name += f" ({which})"
        resets = re.search(r"resets ([^(\n]+)", rest)
        out.append({"name": name, "left": max(0, 100 - int(used)), "resets": resets[1].strip() if resets else "",
                    "at": reset_time(rest)})
    return out


def codex_limits(said):
    out = []
    for w in (said["rateLimits"].get("primary"), said["rateLimits"].get("secondary")):
        if not w or w.get("usedPercent") is None:
            continue
        minutes = w.get("windowDurationMins") or 0
        name = {1440: "Day", 10080: "Week"}.get(minutes) or (f"{round(minutes / 60)} hours" if 0 < minutes < 1440 else
                                                              f"{round(minutes / 1440)} days" if minutes else "Limit")
        t = time.localtime(w["resetsAt"]) if w.get("resetsAt") else None
        out.append({"name": name, "left": max(0, 100 - round(w["usedPercent"])), "resets": t and (
            time.strftime("%b ", t) + f"{t.tm_mday}, {t.tm_hour % 12 or 12}:{t.tm_min:02}{'pm' if t.tm_hour > 11 else 'am'}") or "",
            "at": w.get("resetsAt") or 0})
    return out


def codex_ask(exe, env, method, params):
    """One question to Codex's app server. {} if there is no answer."""
    proc = None
    try:
        proc = subprocess.Popen([exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace", env=env or clean_env(), **hidden())
        timer = threading.Timer(20, stop, (proc,))
        timer.start()
        try:
            for m in ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "agent_bridge", "version": "1"}}},
                      {"method": "initialized"}, {"id": 2, "method": method, "params": params}):
                proc.stdin.write(json.dumps(m) + "\n")
            proc.stdin.flush()
            for line in proc.stdout:
                said = json.loads(line)
                if said.get("id") == 2:
                    return said.get("result") or {}
        finally:
            timer.cancel()
    except (OSError, ValueError, AttributeError):
        pass
    finally:
        if proc:
            stop(proc)
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass
    return {}


def stop(proc):
    """Ends a command of ours. On Windows `codex` can be a small launcher, so end what it started too."""
    try:
        if WINDOWS and proc.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15, **hidden())
        if proc.poll() is None:
            proc.kill()
        proc.wait(5)
    except (OSError, subprocess.SubprocessError):
        pass


def download(url):
    with urlopen(Request(url, headers={"User-Agent": "AgentBridge"}), timeout=60, context=llm.tls_context()) as r:
        data = r.read(2_000_000)
        kind = r.headers.get("Content-Type", "")
    if "html" in kind or data.lstrip()[:1] == b"<":  # such as "not available in your country"
        raise RuntimeError("The download page didn't send the installer. It may not be available in your region.")
    return data


def install_command(name, script):
    if not WINDOWS:
        return [TOOLS[name]["shell"], str(script)]
    # Without UseBasicParsing, newer Windows updates stop to ask a question nobody would see.
    run = ("$PSDefaultParameterValues['Invoke-WebRequest:UseBasicParsing']=$true; & '%s'" % str(script).replace("'", "''"))
    return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", run]


def done_file(name, folder):
    """Mac and Linux: the window makes this file when the sign-in command has ended."""
    return Path(folder) / f"sign-in-{name}.done"


def terminal_command(name, exe, folder, kind=None, title=None, home=None):
    """The command that opens a terminal window for signing in, and the keywords to start it with.
    On Windows the window gets the environment it is started with; elsewhere the script sets it."""
    tool = TOOLS[kind or name]
    title, login = f"Sign in to {title or tool['name']}", tool["login"]
    if WINDOWS:
        # The window closes by itself after signing in, and stays open to show what went wrong.
        line = f'title {title}& call "{exe}" {" ".join(login)} || pause'
        return f'cmd.exe /d /s /c "{line}"', {"creationflags": subprocess.CREATE_NEW_CONSOLE}
    script, done = Path(folder) / f"sign-in-{name}.command", done_file(name, folder)
    own = f"unset {' '.join(tool['keys'])}\nexport {tool['home']}={shlex.quote(str(home))}\n" if home else ""
    script.write_text(f"#!/bin/sh\n{own}echo {shlex.quote(title)}\n{shlex.join([exe, *login])} && echo 'Done. You can close this window.' "
                      "|| echo 'That did not work. See the message above.'\n"
                      f"touch {shlex.quote(str(done))}\nprintf 'Press Enter to close. '\nread -r _\n",
                      encoding="utf-8")
    script.chmod(0o700)
    if sys.platform == "darwin":
        return ["open", "-a", "Terminal", str(script)], {}
    for term, args in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("kgx", ["--"]), ("konsole", ["-e"]),
                       ("xfce4-terminal", ["-x"]), ("mate-terminal", ["-x"]), ("kitty", []), ("alacritty", ["-e"]),
                       ("foot", []), ("xterm", ["-e"])):
        found = shutil.which(term)
        if found:
            return [found, *args, str(script)], {}
    raise RuntimeError(f"No terminal program was found. Open one and run: "
                       + (f"{tool['home']}={shlex.quote(str(home))} " if home else "") + shlex.join([exe, *login]))


class Setup:
    """What is installed and signed in, and the installing and signing in under way."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.tools = {k: self.new(k, v["name"]) for k, v in TOOLS.items()}  # the computer's accounts, then the added ones

    @staticmethod
    def new(kind, name, home=None):
        return {"kind": kind, "name": name, "home": home, "doing": "", "note": "", "error": "", "signed_in": None,
                "account": "", "checked": False, "limits": None, "asked": 0}

    def status(self):
        with self.lock:
            tools = {k: dict(t) for k, t in self.tools.items()}
        out, seen = {}, {}
        for k, t in tools.items():
            t["own"] = bool(t.pop("home"))
            t.pop("asked")
            t["installed"] = bool(shutil.which(t["kind"]))
            who = (t["kind"], t["account"].lower())
            t["same_as"] = seen.get(who, "") if t["account"] else ""
            seen.setdefault(who, t["name"])
            out[k] = t
        return out

    def set(self, name, **new):
        with self.lock:
            if name in self.tools:  # it may have been removed meanwhile
                self.tools[name].update(new)

    def home(self, name):
        return self.folder / "accounts" / name

    def env(self, name):
        with self.lock:
            t = self.tools[name]
        return clean_env(t["kind"], t["home"])

    def own(self, ais):
        """The added AIs that have their own account: {id: {"kind", "name"}}."""
        new = []
        with self.lock:
            for k, a in ais.items():
                if k in self.tools:
                    self.tools[k]["name"] = a["name"]
                    continue
                home = self.home(k)
                home.mkdir(parents=True, exist_ok=True)
                home.chmod(0o700)  # the sign-in is kept here
                self.tools[k] = self.new(a["kind"], a["name"], home)
                new.append(k)
            for k in [k for k in self.tools if k not in TOOLS and k not in ais]:
                del self.tools[k]
        return new

    def forget(self, name):
        """An AI with its own account is removed: sign out and delete its folder."""
        t = self.status()[name]
        if t["doing"]:
            raise ValueError(f"{t['name']} is {t['doing']}. Finish or cancel that first.")
        exe = shutil.which(t["kind"])
        if exe:
            try:
                run([exe, *TOOLS[t["kind"]]["logout"]], env=self.env(name))
            except (OSError, subprocess.SubprocessError):
                pass  # deleting the folder removes the sign-in too
        with self.lock:
            self.tools.pop(name, None)
        shutil.rmtree(self.home(name), ignore_errors=True)

    def begin(self, name, doing, work):
        """Runs work in the background, one thing at a time for each AI."""
        with self.lock:
            t = self.tools[name]
            if t["doing"]:
                return False
            t.update(doing=doing, note="", error="")

        def run():
            error = ""
            try:
                work(name)
            except Exception as e:
                error = str(e) or type(e).__name__
            self.set(name, doing="", note="", error=error[-600:])
        threading.Thread(target=run, daemon=True).start()
        return True

    def check(self, name):
        kind = self.status()[name]["kind"]
        exe = shutil.which(kind)
        ok, account = signed_in(kind, exe, self.env(name)) if exe else (None, "")
        with self.lock:
            same = name in self.tools and self.tools[name]["account"] == account
        self.set(name, signed_in=ok, account=account, checked=True, **({} if same and ok else {"limits": None, "asked": 0}))

    def refresh_limits(self):
        """Look again at what is left, in the background, for those signed in. Called when the page asks."""
        for name in list(self.tools):
            with self.lock:
                t = self.tools.get(name)
                if not t or not t["signed_in"] or t["doing"] or time.time() - t["asked"] < LIMITS_MINUTES * 60:
                    continue
                t["asked"] = time.time()
                kind, account = t["kind"], t["account"]

            def look(name=name, kind=kind, account=account):
                exe = shutil.which(kind)
                found = limits(kind, exe, self.env(name)) if exe else []
                with self.lock:
                    if name in self.tools and self.tools[name]["account"] == account:  # not of the account before
                        self.tools[name]["limits"] = found
            threading.Thread(target=look, daemon=True).start()

    def used_up(self, name, text):
        """An AI failed with this text. If a limit is used up: (which one, when it starts again), else None."""
        if not LIMIT.search(text):
            return None
        now = time.time()
        t = self.status().get(name) or {}
        exe = shutil.which(t["kind"]) if t.get("signed_in") else None
        if exe:
            # What an AI says can mislead: Codex says "out of credits" when the limit for 5 hours is used up.
            found = limits(t["kind"], exe, self.env(name))
            if found:
                self.set(name, limits=found, asked=now)
            gone = [x for x in found if x["left"] <= 2 and x["at"] > now]
            gone = [x for x in gone if "(" not in x["name"]] or gone  # one for a single model counts least
            if gone:
                last = max(gone, key=lambda x: x["at"])
                return last["name"], last["at"]
        at = reset_time(text)
        return ("", at) if now < at < now + 8 * 86400 else None

    def check_all(self):
        for name in list(self.tools):
            threading.Thread(target=self.check, args=(name,), daemon=True).start()

    def install(self, name):
        return self.begin(name, "installing", self._install)

    def _install(self, name):
        if shutil.which(name):
            return self.check(name)
        self.set(name, note="Downloading...")
        try:
            data = download(TOOLS[name]["script"] + (".ps1" if WINDOWS else ".sh"))
        except OSError as e:
            raise RuntimeError(f"Couldn't download it. Check the internet connection. ({e})")
        tmp = tempfile.mkdtemp()
        try:
            script = Path(tmp) / ("install.ps1" if WINDOWS else "install.sh")
            # The BOM makes Windows PowerShell read it as UTF-8.
            script.write_bytes((b"\xef\xbb\xbf" if WINDOWS and not data.startswith(b"\xef\xbb\xbf") else b"") + data)
            proc = subprocess.Popen(install_command(name, script), cwd=tmp, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace", env=install_env(),
                                    **(hidden() if WINDOWS else {"start_new_session": True}))
            timer = threading.Timer(INSTALL_MINUTES * 60, proc.kill)
            timer.start()
            said = []
            try:
                for line in proc.stdout:
                    line = line.strip()
                    if line:
                        said.append(line)
                        self.set(name, note=line[:160])
                proc.wait()
            finally:
                timer.cancel()
                proc.stdout.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # The scripts' exit codes don't always tell. Whether the command works does.
        exe = shutil.which(name)
        try:
            ok = exe and run([exe, "--version"], 60).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            raise RuntimeError("The installer didn't finish. " + " ".join(said[-6:]))
        self.check(name)

    def sign_in(self, name):
        return self.begin(name, "signing in", self._sign_in)

    def change_account(self, name):
        """Runs the sign-in command without signing out first, so giving up doesn't have to lose the old account."""
        return self.begin(name, "signing in", lambda n: self._sign_in(n, change=True))

    def sign_out(self, name):
        return self.begin(name, "signing out", self._sign_out)

    def _sign_out(self, name):
        t = self.status()[name]
        exe = shutil.which(t["kind"])
        r = run([exe, *TOOLS[t["kind"]]["logout"]], env=self.env(name)) if exe else None
        self.check(name)
        if r and self.status()[name]["signed_in"]:
            raise RuntimeError(f"Still signed in. If {t['name']} uses an API key set on this computer, remove it there. "
                               + (r.stderr or r.stdout).strip()[-300:])

    def _sign_in(self, name, change=False):
        all_ = self.status()
        me = all_[name]
        kind, home = me["kind"], self.home(name) if me["own"] else None
        exe = shutil.which(kind)
        if not exe:
            raise RuntimeError(f"Install {TOOLS[kind]['name']} first.")
        for k, t in all_.items():  # two at once would get in each other's way in the browser
            if k != name and t["kind"] == kind and t["doing"] == "signing in":
                raise RuntimeError(f"Finish or cancel signing in to {t['name']} first.")
        self.folder.mkdir(parents=True, exist_ok=True)
        before, done = me["account"], done_file(name, self.folder)
        done.unlink(missing_ok=True)
        cmd, how = terminal_command(name, exe, self.folder, kind, me["name"], home)
        self.set(name, note="Finish in the window that opened and in your browser.")
        proc = subprocess.Popen(cmd, env=self.env(name), cwd=str(Path.home()), **how)
        end = time.monotonic() + SIGN_IN_MINUTES * 60
        while time.monotonic() < end:
            closed = proc.poll() is not None if WINDOWS else done.exists()  # elsewhere the starter ends before the window
            if closed or not change:  # while changing, the old account is still signed in
                self.check(name)
            now = self.status()[name]
            if closed and change and before and now["account"] == before:
                raise RuntimeError(f"It is still {before}. To use another account, first sign out on the {TOOLS[kind]['site']} "
                                   "website in your browser, then try again.")
            if closed or now["doing"] != "signing in" or now["signed_in"] and not change:
                return
            time.sleep(3)

    def refused(self, name, text):
        """An AI failed. If that's because it isn't signed in, say which button to press."""
        if not re.search(r"not logged in|please (run|sign|log)[^\n]{0,30}log ?in|/login\b|codex login|sign in again|"
                         r"401 unauthorized|invalid authentication|oauth token has expired", text, re.I):
            return ""
        self.set(name, signed_in=False, checked=True)
        who = self.status()[name]["name"]
        return f"\n\n**{who} isn't signed in.** On the computer, press *Sign in to {who}* at the top left."

    def cancel(self, name):
        """Stop waiting for a sign-in. The window is the user's to close."""
        with self.lock:
            if self.tools[name]["doing"] == "signing in":
                self.tools[name]["doing"] = "stopping"
