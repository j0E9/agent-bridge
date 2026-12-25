"""Installing Claude Code and Codex and signing in. No network: the install scripts and the AIs are stand-ins.
Run: python tests/test_clis.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HOME = Path(tempfile.mkdtemp())
os.environ["AGENT_BRIDGE_HOME"] = str(HOME / "data")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge as b  # noqa: E402
import clis  # noqa: E402

WINDOWS = sys.platform == "win32"
BIN = HOME / "it's & bin"  # a path that needs care


def fake(name, folder=BIN):
    """A stand-in for claude or codex. It is signed in once the file <name>.in exists."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / f"{name}.py"
    script.write_text(f"""import json, pathlib, sys
a, mark = sys.argv[1:], pathlib.Path(__file__).with_name("{name}.in")
if a == ["--version"]: print("1.0")
elif a in (["auth", "login"], ["login"]): mark.write_text((mark.parent / "next").read_text() if (mark.parent / "next").exists() else "")
elif a in (["auth", "logout"], ["logout"]): mark.unlink()
elif a == ["app-server"]:
    for line in sys.stdin:
        if json.loads(line).get("id") == 2: print(json.dumps({{"id": 2, "result": {{"account": {{"email": mark.read_text()}}}}}}), flush=True)
elif a == ["auth", "status"]: print(json.dumps({{"loggedIn": mark.exists(), "email": mark.exists() and mark.read_text()}})); sys.exit(not mark.exists())
elif a == ["login", "status"]: print("Logged in using ChatGPT" if mark.exists() else "Not logged in"); sys.exit(not mark.exists())
""", encoding="utf-8")
    if WINDOWS:
        (folder / f"{name}.cmd").write_text(f'@"{sys.executable}" "%~dp0{name}.py" %*\n')
    else:
        exe = folder / name
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/{name}.py" "$@"\n')
        exe.chmod(0o755)


def wait(s, name, seconds=60):
    end = time.time() + seconds
    while s.status()[name]["doing"] and time.time() < end:
        time.sleep(0.05)
    return s.status()[name]


class Clis(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(BIN, ignore_errors=True)
        system = [str(Path(os.environ["SystemRoot"]) / d) for d in ("System32", "System32/WindowsPowerShell/v1.0")] if WINDOWS \
            else ["/usr/bin", "/bin"]
        p = mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(BIN), *system])})
        p.start()
        self.addCleanup(p.stop)
        self.s = clis.Setup(HOME / "data")

    def test_installs_with_the_makers_script(self):
        real = HOME / "made"
        fake("codex", real)
        # What the makers' scripts do: put the command in a folder, and say things on the way.
        if WINDOWS:
            script = f"Write-Host 'Getting codex'\nNew-Item -ItemType Directory -Force '{str(BIN).replace(chr(39), chr(39) * 2)}' | Out-Null\n" \
                     f"Copy-Item '{real}\\codex.*' '{str(BIN).replace(chr(39), chr(39) * 2)}'\nif ($env:CODEX_NON_INTERACTIVE -ne '1') {{ throw 'asks' }}"
        else:
            script = f'echo Getting codex\nmkdir -p "{BIN}"\ncp "{real}"/codex* "{BIN}"\n[ "$CODEX_NON_INTERACTIVE" = 1 ]'
        with mock.patch.object(clis, "download", return_value=script.encode()) as d:
            self.assertTrue(self.s.install("codex"))
            self.assertFalse(self.s.install("codex"))  # already doing it
            t = wait(self.s, "codex")
        self.assertEqual((t["installed"], t["signed_in"], t["error"]), (True, False, ""))
        self.assertEqual(d.call_args[0][0], "https://chatgpt.com/codex/install" + (".ps1" if WINDOWS else ".sh"))

    @unittest.skipUnless(WINDOWS, "only Windows has two kinds of tar")
    def test_uses_the_tar_of_windows(self):
        BIN.mkdir(parents=True)
        (BIN / "tar.exe").write_bytes(b"")  # such as Git's
        self.assertNotIn(str(BIN).lower(), shutil.which("tar", path=clis.install_env()["PATH"]).lower())

    def test_says_why_installing_failed(self):
        script = b"Write-Host 'No room left'; exit 3" if WINDOWS else b"echo No room left; exit 3"
        with mock.patch.object(clis, "download", return_value=script):
            self.s.install("claude")
            t = wait(self.s, "claude")
        self.assertFalse(t["installed"])
        self.assertIn("No room left", t["error"])
        with mock.patch.object(clis, "download", side_effect=OSError("no route")):
            self.s.install("claude")
            self.assertIn("internet", wait(self.s, "claude")["error"])

    def test_sees_who_is_signed_in(self):
        for name in clis.TOOLS:
            fake(name)
            self.s.check(name)
            self.assertIs(self.s.status()[name]["signed_in"], False)
            (BIN / f"{name}.in").touch()
            self.s.check(name)
            self.assertIs(self.s.status()[name]["signed_in"], True)

    def test_sign_in_runs_the_command_in_a_terminal(self):
        for name in clis.TOOLS:
            fake(name)
            if not WINDOWS:  # a stand-in terminal: a test computer has no desktop
                (BIN / "xterm").write_text('#!/bin/sh\nshift\nexec "$@"\n')
                (BIN / "xterm").chmod(0o755)
            cmd, how = clis.terminal_command(name, shutil.which(name), HOME)
            if WINDOWS:
                self.assertEqual(how, {"creationflags": subprocess.CREATE_NEW_CONSOLE})
                run = lambda *a: subprocess.run(cmd, creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, timeout=30)
            else:
                script = [str(HOME / f"sign-in-{name}.command")]
                run = lambda *a: subprocess.run(script if sys.platform == "darwin" else cmd, stdin=subprocess.DEVNULL, timeout=30)
            run()
            self.assertTrue((BIN / f"{name}.in").exists())

    def test_sign_in_is_noticed_and_can_be_cancelled(self):
        fake("claude")
        quiet = ([sys.executable, "-c", "import time; time.sleep(60)"], {})
        with mock.patch.object(clis, "terminal_command", return_value=quiet), mock.patch.object(clis.time, "sleep", lambda s, z=time.sleep: z(0.05)):
            self.s.sign_in("claude")
            self.s.cancel("claude")
            self.assertFalse(wait(self.s, "claude")["signed_in"])
            self.s.sign_in("claude")
            (BIN / "claude.in").touch()
            self.assertTrue(wait(self.s, "claude")["signed_in"])
        self.s.sign_in("codex")
        self.assertIn("Install Codex first", wait(self.s, "codex")["error"])

    def test_changes_the_account_and_signs_out(self):
        def window(name, exe, folder):  # signs in without opening a window
            after = f"import subprocess, pathlib; subprocess.run({[exe, *clis.TOOLS[name]['login']]!r}, shell={WINDOWS}); " \
                    f"pathlib.Path({str(clis.done_file(name, folder))!r}).touch()"
            return [sys.executable, "-c", after], {}
        with mock.patch.object(clis, "terminal_command", window), mock.patch.object(clis.time, "sleep", lambda s, z=time.sleep: z(0.05)):
            for name in clis.TOOLS:
                fake(name)
                (BIN / f"{name}.in").write_text("old@example.com")
                self.s.check(name)
                self.assertEqual(self.s.status()[name]["account"], "old@example.com")
                (BIN / "next").write_text("new@example.com")
                self.s.change_account(name)
                t = wait(self.s, name)
                self.assertEqual((t["account"], t["error"]), ("new@example.com", ""))
                self.s.change_account(name)  # the browser picked the same account
                self.assertIn("still new@example.com", wait(self.s, name)["error"])
                self.s.sign_out(name)
                t = wait(self.s, name)
                self.assertEqual((t["signed_in"], t["account"], t["error"]), (False, "", ""))

    def test_no_change_while_that_ai_works(self):
        from http.client import HTTPConnection
        from http.server import ThreadingHTTPServer
        import threading
        server = ThreadingHTTPServer(("127.0.0.1", 0), b.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(name, action):
            c = HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            c.request("POST", "/api/setup", json.dumps({"name": name, "action": action}))
            r = c.getresponse()
            r.read()
            c.close()
            return r.status
        s = mock.Mock(**{"status.return_value": {}})
        working = mock.Mock(lanes={"claude": mock.Mock(busy=True), "codex": mock.Mock(busy=False)})
        with mock.patch.object(b, "SETUP", s), mock.patch.dict(b.WORKERS, {"p": working}):
            self.assertEqual([ask("claude", "sign_out"), ask("claude", "change"), ask("codex", "sign_out")], [409, 409, 200])
        s.sign_out.assert_called_once_with("codex")
        s.change_account.assert_not_called()

    def test_installs_by_itself_only_once(self):
        fake("claude")
        s = mock.Mock()
        with mock.patch.object(b, "SETUP", s):
            b.CONFIG["auto_installed"] = []
            b.set_up_ais()
            s.install.assert_called_once_with("codex")
            b.set_up_ais()
            s.install.assert_called_once()
            self.assertEqual(json.loads(b.CONFIG_FILE.read_text())["auto_installed"], ["claude", "codex"])
            b.CONFIG.update(auto_install=False, auto_installed=[])
            b.set_up_ais()
            s.install.assert_called_once()

    def test_a_refused_ai_points_to_the_button(self):
        self.assertIn("Sign in to Claude", self.s.refused("claude", "Not logged in · Please run /login"))
        self.assertIn("Sign in to Codex", self.s.refused("codex", "unexpected status 401 Unauthorized"))
        self.assertIs(self.s.status()["codex"]["signed_in"], False)
        for other in ("Stopped.", "Timed out: no activity for 30 minutes.", "rate limit reached"):
            self.assertEqual(self.s.refused("claude", other), "")


if __name__ == "__main__":
    unittest.main()
