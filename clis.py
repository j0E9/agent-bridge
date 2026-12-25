"""Installs Claude Code and Codex, and signs in to them, so nobody has to type commands.

Installing runs each maker's own install script, downloaded from its official address. The scripts need
no Node.js and no administrator, and check what they download. Signing in opens a terminal window with the
AI's own sign-in command, so Agent Bridge never sees a password.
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
    "claude": {"name": "Claude", "script": "https://claude.ai/install", "shell": "bash",
               "login": ["auth", "login"], "status": ["auth", "status"]},
    "codex": {"name": "Codex", "script": "https://chatgpt.com/codex/install", "shell": "sh",
              "login": ["login"], "status": ["login", "status"]},
}
INSTALL_MINUTES = 20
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


def clean_env():
    """The packed Linux app points programs at its own libraries, which breaks other programs."""
    env = dict(os.environ)
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        before = env.pop(name + "_ORIG", None)
        if getattr(sys, "frozen", False):
            env.pop(name, None)
        if before:
            env[name] = before
    return env


def install_env():
    env = {**clean_env(), "CODEX_NON_INTERACTIVE": "1"}
    if WINDOWS:  # Codex's script needs Windows' own tar; the one that comes with Git can't read C:\\ paths
        system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
        env["PATH"] = system + os.pathsep + env.get("PATH", "")
    return env


def hidden():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}


def signed_in(name, exe):
    """True or False, or None if the command can't tell."""
    try:
        r = subprocess.run([exe, *TOOLS[name]["status"]], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=40, env=clean_env(), **hidden())
    except (OSError, subprocess.SubprocessError):
        return None
    if name == "claude":
        try:
            return bool(json.loads(r.stdout)["loggedIn"])
        except (ValueError, KeyError, TypeError):
            return None
    said = (r.stdout + r.stderr).lower()
    return False if "not logged in" in said else True if r.returncode == 0 and "logged in" in said else None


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


def terminal_command(name, exe, folder):
    """The command that opens a terminal window for signing in, and the keywords to start it with."""
    title, login = f"Sign in to {TOOLS[name]['name']}", TOOLS[name]["login"]
    if WINDOWS:
        # The window closes by itself after signing in, and stays open to show what went wrong.
        line = f'title {title}& call "{exe}" {" ".join(login)} || pause'
        return f'cmd.exe /d /s /c "{line}"', {"creationflags": subprocess.CREATE_NEW_CONSOLE}
    script = Path(folder) / f"sign-in-{name}.command"
    script.write_text(f"#!/bin/sh\necho {shlex.quote(title)}\n{shlex.join([exe, *login])} && echo 'Done. You can close this window.' "
                      "|| echo 'That did not work. See the message above.'\nprintf 'Press Enter to close. '\nread -r _\n",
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
    raise RuntimeError(f"No terminal program was found. Open one and run: {shlex.join([exe, *login])}")


class Setup:
    """What is installed and signed in, and the installing and signing in under way."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.tools = {k: {"doing": "", "note": "", "error": "", "signed_in": None, "checked": False} for k in TOOLS}

    def status(self):
        with self.lock:
            return {k: {**t, "name": TOOLS[k]["name"], "installed": bool(shutil.which(k))} for k, t in self.tools.items()}

    def set(self, name, **new):
        with self.lock:
            self.tools[name].update(new)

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
        exe = shutil.which(name)
        self.set(name, signed_in=signed_in(name, exe) if exe else None, checked=True)

    def check_all(self):
        for name in TOOLS:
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
            ok = exe and subprocess.run([exe, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                                        env=clean_env(), **hidden()).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            raise RuntimeError("The installer didn't finish. " + " ".join(said[-6:]))
        self.check(name)

    def sign_in(self, name):
        return self.begin(name, "signing in", self._sign_in)

    def _sign_in(self, name):
        exe = shutil.which(name)
        if not exe:
            raise RuntimeError(f"Install {TOOLS[name]['name']} first.")
        self.folder.mkdir(parents=True, exist_ok=True)
        cmd, how = terminal_command(name, exe, self.folder)
        self.set(name, note="Finish in the window that opened and in your browser.")
        proc = subprocess.Popen(cmd, env=clean_env(), cwd=str(Path.home()), **how)
        end = time.monotonic() + SIGN_IN_MINUTES * 60
        while time.monotonic() < end:
            closed = WINDOWS and proc.poll() is not None  # elsewhere the starter ends before the window does
            self.check(name)
            if closed or self.status()[name]["signed_in"] or self.status()[name]["doing"] != "signing in":
                return
            time.sleep(3)

    def refused(self, name, text):
        """An AI failed. If that's because it isn't signed in, say which button to press."""
        if not re.search(r"not logged in|please (run|sign|log)[^\n]{0,30}log ?in|/login\b|codex login|sign in again|"
                         r"401 unauthorized|invalid authentication|oauth token has expired", text, re.I):
            return ""
        self.set(name, signed_in=False, checked=True)
        return f"\n\n**{TOOLS[name]['name']} isn't signed in.** On the computer, press *Sign in to {TOOLS[name]['name']}* at the top left."

    def cancel(self, name):
        """Stop waiting for a sign-in. The window is the user's to close."""
        with self.lock:
            if self.tools[name]["doing"] == "signing in":
                self.tools[name]["doing"] = "stopping"
