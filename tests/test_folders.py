"""Working and installing where the user says. The AIs are stand-ins.
Run: python tests/test_folders.py"""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_research as t  # noqa: E402
import folders  # noqa: E402
import made  # noqa: E402

b = t.b
WIN = sys.platform == "win32"


class Names(unittest.TestCase):
    def test_marks(self):
        found, rest = folders.marks("Moving.\n[WORK IN E:\\My Shop]\n`[INSTALL IN \"E:\\tools\"]`\nok")
        self.assertEqual(found, [("work", "E:\\My Shop"), ("install", "E:\\tools")])
        self.assertEqual(rest, "Moving.\nok")
        self.assertEqual(folders.marks("Write [WORK IN x] to move.")[0], [])

    def test_only_what_the_user_named(self):
        top = Path(tempfile.mkdtemp()).resolve() / "Shop Site"
        for said, path, good in (
                (f"build it in {top}", top, True), (f"build it in {top}", top / "web", True),
                ("use the shop site folder", top, True), (f"build it in {top}", top.parent / "Shopping", False),
                (f"build it in {top}2", top, False), ("build a shop", top, False)):
            self.assertEqual(folders.allowed(path, [said]), good, (said, path))
        self.assertTrue(folders.allowed(top, ["hi"], [str(top.parent)]))

    @unittest.skipUnless(WIN, "drives")
    def test_drives(self):
        path = Path("E:/Shop")
        for said in ("work in E:", "use the e drive", "E-drive please", "on drive E", "keep everything in E, not c", "in E:\\"):
            self.assertTrue(folders.allowed(path, [said]), said)
        for said in ("not on C:", "the drive is full", "make an app", "https://x.y/e/z", "I drive", "see E:\\x\\y.txt"):
            self.assertFalse(folders.allowed(path, [said]), said)

    def test_not_a_whole_drive_or_system_folder(self):
        home = Path.home()
        for bad in (home.anchor, home, home.parent, home / ".ssh", home / ".codex/x", b.HOME, b.HOME / "projects", "shop",
                    __file__, "C:\\Windows\\x" if WIN else "/etc/x"):
            with self.assertRaises(ValueError, msg=bad):
                folders.full(str(bad), [b.HOME.resolve()])
        folders.full(str(home / "Desktop/new thing"))

    def test_a_link_to_a_closed_folder(self):
        real = Path(tempfile.mkdtemp()).resolve()
        with mock.patch.object(folders.os.path, "realpath", lambda p, **k: str(real) if Path(p).name == ".ssh" else str(p)):
            self.assertTrue(folders.off_limits(real / "x"))
            self.assertIn(real, folders.credentials())
        self.assertFalse(folders.off_limits(real / "x"))

    def test_codex_arguments(self):
        self.assertEqual(folders.codex_args({"path": "x"}), [])
        self.assertEqual(folders.codex_args({"also_in": ["E:\\a b"], "installs": "E:\\it's"}),
                         ["-c", "sandbox_workspace_write.writable_roots=['E:\\a b', \"E:\\\\it's\"]"])

    def test_installs(self):
        self.assertIsNone(folders.env({}))
        top = Path(tempfile.mkdtemp())
        got = folders.env({"installs": str(top)}, {"Path": "old", "temp": "C:/t", "KEEP": "1"})
        self.assertEqual((got["KEEP"], got["PIP_CACHE_DIR"]), ("1", str(top / "cache/pip")))
        out = b.run_command(f'"{sys.executable}" -c "import tempfile; print(tempfile.gettempdir())"', str(top), {"proc": None},
                            env=folders.env({"installs": str(top)}))
        self.assertIn(str(top / "temp").lower(), out.lower())
        if WIN:
            self.assertNotIn("temp", got)
            self.assertEqual(got["Path"], f"{top / 'npm'};old")


class Moving(t.Team):
    good = None

    def finish(self, pid):
        w = b.worker_for(pid)
        self.until(lambda: w.status == "idle")
        return b.read_project(pid)

    def play(self, agent, project, system, message, holder, progress, mode):
        with self.lock:
            self.log.append({"agent": agent, "path": project["path"], "system": system, "message": message, "holder": holder})
        project["sessions"][agent] = f"{agent}-new"
        return self.act[agent](project, message, holder)

    def test_goes_where_the_user_says_and_stays(self):
        new = Path(tempfile.mkdtemp()).resolve() / "Shop"

        def claude(project, message, holder):
            if Path(project["path"]) != new:
                return f"[WORK IN {new}]"
            (new / "plan.pdf").write_text("x")
            return "Made plan.pdf. [ANSWER]"
        self.act = {"claude": claude, "codex": lambda *a: "ok [ANSWER]"}
        pid = self.project()
        (self.dir / "old.pdf").write_text("old")
        b.update_project(pid, lambda p: p["messages"].append(
            {"n": 1, "from": "claude", "to": "user", "text": "x", "kind": "message", "made": [{"path": "old.pdf", "name": "old.pdf"}]}))
        t.post(pid, "send", to="team", text=f"make a plan in {new}")
        p = self.finish(pid)
        self.assertEqual([x["path"] for x in self.log], [str(self.dir), str(new)])
        self.assertIn(f"make a plan in {new}", self.log[1]["message"])
        self.assertEqual((p["path"], p["sessions"]["claude"]), (str(new), "claude-new"))
        self.assertIn(f"The team now works in {new}.", [m["text"] for m in p["messages"]])
        last = p["messages"][-1]
        self.assertTrue(last["final"])
        self.assertEqual([f["name"] for f in last["made"]], ["plan.pdf"])
        self.assertEqual(made.locate(p["path"], p["messages"], 1, 0), (self.dir / "old.pdf").resolve())  # still opens
        self.assertEqual(made.locate(p["path"], p["messages"], last["n"], 0), new / "plan.pdf")
        t.post(pid, "send", to="codex", text="and you?")
        self.finish(pid)
        self.assertEqual(self.log[-1]["path"], str(new))
        self.assertIn(f"You work in {new} now", self.log[-1]["system"])

    def test_the_ai_cannot_choose_by_itself(self):
        away = Path(tempfile.mkdtemp()).resolve() / "elsewhere"
        self.act = {"claude": lambda project, message, holder: "Which folder?\n[ASK USER] Which folder?"
                    if "hasn't named" in message else f"[ALSO WORK IN {away}]"}
        pid = self.project(("claude",))
        t.post(pid, "send", to="team", text="build it")
        p = self.finish(pid)
        self.assertEqual((p["path"], p.get("also_in"), away.exists()), (str(self.dir), None, False))
        self.assertEqual(len(self.log), 2)

    def test_does_not_go_round_in_circles(self):
        self.act = {"claude": lambda *a: f"[WORK IN {self.dir}]"}
        pid = self.project(("claude",))
        t.post(pid, "send", to="team", text="build it")
        self.finish(pid)
        self.assertEqual(len(self.log), 4)

    def test_also_and_installs(self):
        top = Path(tempfile.mkdtemp()).resolve()
        also, tools = top / "api", top / "tools"

        def claude(project, message, holder):
            if not project.get("installs"):
                return f"[ALSO WORK IN {also}]\n[INSTALL IN {tools}]"
            (also / "r.pdf").write_text("x")
            return "Done, see r.pdf [ANSWER]"
        self.act = {"claude": claude}
        pid = self.project(("claude",))
        t.post(pid, "send", to="team", text=f"change {also} too, and keep installs in {tools}")
        p = self.finish(pid)
        self.assertEqual((p["path"], p["also_in"], p["installs"]), (str(self.dir), [str(also)], str(tools)))
        self.assertIn(f"Everything you install or download goes in {tools}", self.log[-1]["system"])
        self.assertEqual(made.locate(p["path"], p["messages"], p["messages"][-1]["n"], 0), also / "r.pdf")

    def test_a_teammate_at_work_is_told(self):
        new, go, told = Path(tempfile.mkdtemp()).resolve(), threading.Event(), []

        def codex(project, message, holder):
            holder["steer"] = lambda text, job: told.append(text) or True
            go.wait(10)
            return "ok [ANSWER]"

        def claude(project, message, holder):
            if Path(project["path"]) != new:
                return f"[WORK IN {new}]"
            go.set()
            return "ok [ANSWER]"
        self.act = {"claude": claude, "codex": codex}
        pid = self.project()
        t.post(pid, "send", to="codex", text="start", relay=False)
        while not any(x["agent"] == "codex" and x["holder"].get("steer") for x in self.log):
            pass
        t.post(pid, "send", to="claude", text=f"go to {new}", relay=False)
        self.finish(pid)
        self.assertEqual([x for x in told if "Agent Bridge" in x and str(new) in x], told)
        self.assertEqual(len(told), 1)

    def test_set_by_the_user(self):
        self.act = {"claude": lambda *a: "ok [ANSWER]"}
        pid, top = self.project(("claude",)), Path(tempfile.mkdtemp()).resolve()
        code, out = t.post(pid, "folders", path=str(top / "a"), also=f"{top / 'b'}\n\n{top / 'a'}", installs=str(top / "c"))
        self.assertEqual((code, out), (200, {"ok": True}))
        p = b.read_project(pid)
        self.assertEqual((p["path"], p["also_in"], p["installs"]), (str(top / "a"), [str(top / "b")], str(top / "c")))
        self.assertTrue(all((top / x).is_dir() for x in "abc"))
        for bad in ({"path": "shop"}, {"path": str(top), "also": str(Path.home())}, {"path": str(top), "installs": Path(top).anchor}):
            self.assertEqual(t.post(pid, "folders", **bad)[0], 400, bad)
        self.assertEqual(b.read_project(pid)["path"], str(top / "a"))
        t.post(pid, "folders", path=str(top / "a"), also="", installs="")
        p = b.read_project(pid)
        self.assertEqual((p["also_in"], p["installs"]), ([], ""))

    def test_an_unused_new_folder_goes_away(self):
        self.act = {"claude": lambda *a: "ok [ANSWER]"}
        for used in (False, True):
            old, new = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()).resolve()
            pid = self.project(("claude",), path=str(old), made_folder=True)
            if used:
                (old / "a.txt").write_text("keep")
            t.post(pid, "folders", path=str(new))
            self.assertEqual(old.exists(), used)

    def test_the_real_programs_get_the_folders(self):
        seen = []

        def run(cmd, prompt, cwd, holder, on_event=None, keep_open=False, env=None):
            seen.append((cmd, cwd, env))
            return 0, json.dumps({"type": "result", "result": "ok", "session_id": "s"}), ""
        top = Path(tempfile.mkdtemp())
        (top / "also").mkdir()
        (top / "in").mkdir()
        p = {"id": "x", "path": str(top), "sessions": {}, "also_in": [str(top / "also")], "installs": str(top / "in")}
        with mock.patch.object(b, "run_cli", run), mock.patch.object(b, "find_cli", lambda n: n):
            b.ask_claude(p, "hi", {})
            try:
                b.ask_codex_live(p, "hi", {})
            except b.CodexNotStarted:
                pass
        (claude, cwd, env), (codex, _, env2) = seen
        dirs = [claude[i + 1] for i, x in enumerate(claude) if x == "--add-dir"]
        self.assertEqual((cwd, dirs[1:]), (str(top), [str(top / "also"), str(top / "in")]))
        self.assertIn("Read", claude)
        self.assertIn("also", next(x for x in codex if "writable_roots" in x))
        self.assertEqual(env["npm_config_cache"], env2["npm_config_cache"])


for name in [n for n in dir(t.Team) if n.startswith("test_")]:
    setattr(Moving, name, None)

if __name__ == "__main__":
    unittest.main()
