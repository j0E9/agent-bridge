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
    """A stand-in for claude or codex. It is signed in once the file <name>.in exists, in its own folder if it's given one."""
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / f"{name}.py"
    script.write_text(f"""import json, os, pathlib, sys
here = pathlib.Path(__file__).parent
a, mark = sys.argv[1:], pathlib.Path(os.environ.get("{clis.TOOLS[name]['home']}") or here) / "{name}.in"
if a == ["--version"]: print("1.0")
elif a in (["auth", "login"], ["login"]): mark.write_text((here / "next").read_text() if (here / "next").exists() else "")
elif a in (["auth", "logout"], ["logout"]): mark.unlink()
elif a[:2] == ["-p", "/usage"]: print(json.dumps({{"result": "Current session: 97% used · 1h of 5h · resets Dec 26, 9:50pm (Asia/Kolkata)\\nCurrent week (all models): 6% used · resets Jan 1, 2027, 7:30pm (X)\\nCurrent week (Opus): 100% used"}}))
elif a == ["app-server"]:
    for line in sys.stdin:
        if json.loads(line).get("id") == 2: print(json.dumps({{"id": 2, "result": {{"account": {{"email": mark.read_text()}}, "rateLimits": {{
            "primary": {{"usedPercent": 24.4, "windowDurationMins": 300, "resetsAt": 1798300000}}, "secondary": {{"usedPercent": 11, "windowDurationMins": 10080}}}}}}}}), flush=True)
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


def window(name, exe, folder, kind=None, *more):
    """Signs in without opening a window."""
    after = f"import subprocess, pathlib; subprocess.run({[exe, *clis.TOOLS[kind or name]['login']]!r}, shell={WINDOWS}); " \
            f"pathlib.Path({str(clis.done_file(name, folder))!r}).touch()"
    return [sys.executable, "-c", after], {}


class Clis(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(BIN, ignore_errors=True)
        system = [str(Path(os.environ["SystemRoot"]) / d) for d in ("System32", "System32/WindowsPowerShell/v1.0")] if WINDOWS \
            else ["/usr/bin", "/bin"]
        p = mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(BIN), *system])})
        p.start()
        for tool in clis.TOOLS.values():
            os.environ.pop(tool["home"], None)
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

    def test_how_much_is_left(self):
        def look(name):
            end = time.time() + 30
            while self.s.status()[name]["limits"] is None and time.time() < end:
                self.s.refresh_limits()
                time.sleep(0.05)
            return [(x["name"], x["left"]) for x in self.s.status()[name]["limits"]]
        for name in ("claude", "codex"):
            fake(name)
            (BIN / f"{name}.in").unlink(missing_ok=True)
            self.s.check(name)
        self.s.refresh_limits()
        self.assertEqual({t["asked"] for t in self.s.tools.values()}, {0})  # not signed in, so nothing to ask
        for name in ("claude", "codex"):
            (BIN / f"{name}.in").write_text("a@b.c")
            self.s.check(name)
        self.assertEqual(look("claude"), [("5 hours", 3), ("Week", 94), ("Week (Opus)", 0)])
        self.assertEqual(self.s.status()["claude"]["limits"][1]["resets"], "Jan 1, 2027, 7:30pm")
        self.assertEqual(look("codex"), [("5 hours", 76), ("Week", 89)])
        self.assertRegex(self.s.status()["codex"]["limits"][0]["resets"], r"^\w+ \d+, \d+:\d\d[ap]m$")
        self.assertNotIn("asked", self.s.status()["codex"])
        (BIN / "claude.in").write_text("other@b.c")  # another account: the old numbers go
        self.s.check("claude")
        self.assertIsNone(self.s.status()["claude"]["limits"])
        self.assertEqual((clis.claude_limits("You use an API key"), clis.codex_limits({"rateLimits": {}})), ([], []))

    def test_when_a_limit_starts_again(self):
        now = time.mktime((2026, 12, 30, 17, 46, 0, 0, 0, -1))
        for text, want in (("resets 9:50pm (Asia/Kolkata)", (2026, 12, 30, 21, 50)), ("Try again at 9:24 PM.", (2026, 12, 30, 21, 24)),
                           ("resets 12am", (2026, 12, 31, 0, 0)), ("resets 3am", (2026, 12, 31, 3, 0)),
                           ("resets Jan 6 at 9:58am", (2027, 1, 6, 9, 58)), ("resets Jan 1, 2027, 7:30pm (X)", (2027, 1, 1, 19, 30)),
                           ("try again at Jan 6th, 2027 9:58 AM", (2027, 1, 6, 9, 58))):
            self.assertEqual(time.localtime(clis.reset_time(text, now))[:5], want, text)
        self.assertEqual(clis.reset_time("limit reached, try again later", now), 0)

        soon, later = time.time() + 3600, time.time() + 90000
        week = {"name": "Week", "left": 81, "resets": "", "at": later}
        full = {"name": "5 hours", "left": 1, "resets": "", "at": soon}
        self.s.set("codex", signed_in=True)
        said = "Codex: Your workspace is out of credits. Ask your workspace owner to refill in order to continue."
        with mock.patch.object(clis.shutil, "which", return_value="codex"), mock.patch.object(clis, "limits") as limits:
            limits.return_value = [full, week]
            self.assertEqual(self.s.used_up("codex", said), ("5 hours", soon))
            limits.return_value = [full, {**week, "left": 0}]
            self.assertEqual(self.s.used_up("codex", said), ("Week", later))
            limits.return_value = [{**full, "left": 60}, week]  # there really are no credits: nothing to wait for
            self.assertIsNone(self.s.used_up("codex", said))
            limits.reset_mock()
            self.assertIsNone(self.s.used_up("codex", "Timed out: no activity for 30 minutes."))
            limits.assert_not_called()
        self.s.set("codex", signed_in=False)
        self.assertIsNone(self.s.used_up("codex", "rate limit reached"))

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

    def test_the_window_uses_the_own_account(self):
        home = HOME / "it's its own"
        for name in clis.TOOLS:
            fake(name)
            shutil.rmtree(home, ignore_errors=True)
            home.mkdir()
            if not WINDOWS:
                (BIN / "xterm").write_text('#!/bin/sh\nshift\nexec "$@"\n')
                (BIN / "xterm").chmod(0o755)
            cmd, _ = clis.terminal_command("ai-1", shutil.which(name), HOME, name, "Second & 2", home)
            if WINDOWS:
                subprocess.run(cmd, env=clis.clean_env(name, home), creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL, timeout=30)
            else:  # without the environment: a Mac's Terminal doesn't get it
                subprocess.run([str(HOME / "sign-in-ai-1.command")] if sys.platform == "darwin" else cmd, stdin=subprocess.DEVNULL, timeout=30)
            self.assertTrue((home / f"{name}.in").exists())
            self.assertFalse((BIN / f"{name}.in").exists())

    def test_each_has_its_own_account(self):
        with mock.patch.object(b, "SETUP", self.s), mock.patch.object(clis, "terminal_command", window), \
                mock.patch.object(clis.time, "sleep", lambda s, z=time.sleep: z(0.05)):
            for kind in clis.TOOLS:
                fake(kind)
                (BIN / f"{kind}.in").write_text("one@example.com")
                self.s.check(kind)
                add = lambda name, own: b.change_ais({"action": "save", "kind": kind, "name": name, "own_account": own})["id"]
                a, same = add(kind + " 2", True), add(kind + " 3", False)
                self.assertEqual((b.account_of(a), b.account_of(same), b.account_of(kind)), (a, kind, kind))
                self.assertNotIn(same, self.s.status())
                self.s.check(a)
                self.assertIs(self.s.status()[a]["signed_in"], False)
                self.assertIn(f"Sign in to {kind} 2", self.s.refused(a, "Not logged in"))
                self.assertTrue(self.s.status()[kind]["signed_in"])
                for email, same_as in (("two@example.com", ""), ("One@example.com", clis.TOOLS[kind]["name"])):
                    (BIN / "next").write_text(email)
                    self.s.change_account(a)
                    t = wait(self.s, a)
                    self.assertEqual((t["account"], t["same_as"], t["error"]), (email, same_as, ""))
                    self.assertEqual(self.s.status()[kind]["account"], "one@example.com")
                # A key set on the computer must not take the place of the account.
                key, home = clis.TOOLS[kind]["keys"][0], clis.TOOLS[kind]["home"]
                with mock.patch.dict(os.environ, {key: "k"}):
                    self.assertEqual((self.s.env(a).get(key), self.s.env(kind).get(key)), (None, "k"))
                self.assertEqual((self.s.env(a)[home], self.s.env(kind).get(home)), (str(self.s.home(a)), None))
                b.change_ais({"action": "save", "id": a, "kind": kind, "name": kind + " new", "own_account": False})
                self.assertEqual((b.account_of(a), self.s.status()[a]["name"]), (a, kind + " new"))
                b.change_ais({"action": "remove", "id": a})
                self.assertNotIn(a, self.s.status())
                self.assertFalse(self.s.home(a).exists())
                self.assertTrue((BIN / f"{kind}.in").exists())

    def test_the_agent_runs_with_its_account(self):
        with mock.patch.object(b, "SETUP", self.s), mock.patch.object(b, "find_cli", lambda n: n):
            for kind, ask in (("claude", b.ask_claude), ("codex", b.ask_codex_live), ("codex", b.ask_codex_exec)):
                a = b.change_ais({"action": "save", "kind": kind, "name": "Second", "own_account": True})["id"]
                envs = []

                def cli(*args, env=None, **more):
                    envs.append(env.get(clis.TOOLS[kind]["home"]))
                    raise InterruptedError
                with mock.patch.object(b, "run_cli", cli):
                    for who in (a, kind):
                        with self.assertRaises(InterruptedError):
                            ask({"id": "p", "path": str(HOME), "sessions": {}}, "x", {}, agent=who)
                self.assertEqual(envs, [str(self.s.home(a)), None])
                b.change_ais({"action": "remove", "id": a})

    def test_a_failed_claude_is_an_error_not_a_reply(self):
        said = json.dumps({"type": "result", "is_error": True, "session_id": "s1", "result": "Not logged in \u00b7 Please run /login"})
        p = {"id": "p", "path": str(HOME), "sessions": {}}
        with mock.patch.object(b, "find_cli", lambda n: n), mock.patch.object(b, "run_cli", return_value=(1, said, "")):
            with self.assertRaisesRegex(RuntimeError, "^Not logged in"):
                b.ask_claude(p, "x", {})
        self.assertEqual(p["sessions"], {"claude": "s1"})  # what it did before the error isn't lost

    def test_one_sign_in_at_a_time(self):
        fake("codex")
        self.s.own({"ai-1": {"kind": "codex", "name": "Codex 2"}})
        self.s.set("codex", doing="signing in")
        self.s.sign_in("ai-1")
        self.assertIn("signing in to Codex first", wait(self.s, "ai-1")["error"])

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
        # One Codex at work doesn't keep you from changing the account of another.
        two = {"ai-1": {"kind": "codex", "name": "Codex 2", "own_account": True}}
        working = mock.Mock(lanes={"codex": mock.Mock(busy=True), "ai-1": mock.Mock(busy=False)})
        with mock.patch.object(b, "SETUP", s), mock.patch.dict(b.WORKERS, {"p": working}), mock.patch.dict(b.CONFIG, {"ais": two}):
            self.assertEqual([ask("codex", "sign_out"), ask("ai-1", "sign_out"), ask("ai-1", "install"), ask("ai-9", "sign_out")],
                             [409, 200, 400, 400])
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
