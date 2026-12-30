"""Skills: which guides the AIs hear of, and the user's own. No network, no real models.
Run: python tests/test_skills.py"""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

os.environ["AGENT_BRIDGE_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge as b  # noqa: E402
import llm  # noqa: E402
import skills  # noqa: E402

SERVER = ThreadingHTTPServer(("127.0.0.1", 0), b.Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()


def call(path, data=None):
    c = http.client.HTTPConnection("127.0.0.1", SERVER.server_address[1], timeout=20)
    c.request("GET" if data is None else "POST", path, None if data is None else json.dumps(data))
    r = c.getresponse()
    out = r.status, json.loads(r.read())
    c.close()
    return out


def names(**want):
    return [s["name"] for s in call("/api/skills")[1]["skills"] if all(s[k] == v for k, v in want.items())]


class Skills(unittest.TestCase):
    def setUp(self):
        self.addCleanup(b.CONFIG.update, skills_off=[])
        self.addCleanup(lambda: [f.unlink() for f in b.SKILLS.own.glob("*.md")])

    def test_the_built_in_ones(self):
        files = sorted((Path(b.__file__).parent / "skills").glob("*.md"))
        self.assertGreaterEqual(len(files), 8)
        for f in files:
            s = skills.parse(f.read_text(encoding="utf-8"))
            self.assertEqual((s["name"], skills.slug(s["name"])), (f.stem, f.stem))
            self.assertTrue(20 < len(s["description"]) < 160, f.stem)
            self.assertLess(len(s["text"]), skills.MOST_ALWAYS if s["always"] else skills.MOST)
        self.assertEqual(names(own=False), [f.stem for f in files])
        self.assertEqual(names(always=True), ["save-tokens"])
        self.assertLess(len(b.SKILLS.rule()), 4500)  # it goes along with every message

    def test_the_copy_follows_the_version(self):
        with tempfile.TemporaryDirectory() as d:
            new, home = Path(d, "app"), Path(d, "home")
            new.mkdir()
            (new / "a.md").write_text("---\nname: a\ndescription: x\n---\none")
            s = skills.Skills(new, home, lambda: [])
            s.install()
            s.save({"name": "mine", "description": "x", "text": "y"})
            (home / "built-in" / "a.md").write_text("changed")
            (home / "built-in" / "gone.md").write_text("old")
            s.install()
            self.assertEqual([(x["name"], x["text"]) for x in s.all()], [("a", "one"), ("mine", "y")])

    def test_what_the_ais_hear(self):
        rule = b.SKILLS.rule()
        self.assertIn("[Skill save-tokens] Work with as few tokens", rule)
        self.assertIn(str(b.SKILLS.built_in / "fix-bugs.md"), rule)
        self.assertNotIn("See it fail", rule)  # only the list
        self.assertNotIn("fix-bugs", b.SKILLS.rule(reads=False))
        self.assertEqual(call("/api/skills", {"action": "off", "name": "fix-bugs"})[0], 200)
        self.assertNotIn("fix-bugs", b.SKILLS.rule())
        self.assertIn("fix-bugs", json.loads(b.CONFIG_FILE.read_text())["skills_off"])
        self.assertIn("fix-bugs.md", b.SKILLS.asked("/fix-bugs it crashes"))  # asked for by name: also when it is off
        call("/api/skills", {"action": "on", "name": "fix-bugs"})
        self.assertIn("fix-bugs", b.SKILLS.rule())
        for text in ("see /home/fix-bugs", "https://x.y/fix-bugs", "a/fix-bugs", "/fix-bugs/x", "/fix-bugs.md", "/nothing", ""):
            self.assertEqual(b.SKILLS.asked(text), "", text)
        for text in ("Use /fix-bugs.", "(/fix-bugs)", "first\n/Fix-Bugs, then go on"):
            self.assertIn("fix-bugs.md", b.SKILLS.asked(text), text)
        self.assertIn("See it fail", b.SKILLS.asked("/fix-bugs", reads=False))
        self.assertEqual(call("/api/skills", {"action": "off", "name": "nothing"})[0], 400)

    def test_your_own(self):
        ok = {"action": "save", "name": "Shop texts!", "description": "Writing for  my shop", "text": "Be kind."}
        self.assertEqual(call("/api/skills", ok), (200, {"ok": True, "name": "shop-texts"}))
        self.assertEqual(names(own=True), ["shop-texts"])
        self.assertIn("shop-texts.md: Writing for my shop", b.SKILLS.rule())
        for change, why in (({}, "already used"), ({"name": "fix-bugs"}, "already used"), ({"name": "..", "text": "x"}, "letters"),
                            ({"name": "x1", "text": " "}, "Write what"), ({"name": "x1", "description": ""}, "when"),
                            ({"name": "x1", "text": "x" * 20001}, "too long"), ({"name": "x1", "text": "x" * 3001, "always": True}, "every message"),
                            ({"old": "../built-in/fix-bugs"}, "doesn't exist"), ({"old": "fix-bugs"}, "doesn't exist")):
            status, said = call("/api/skills", {**ok, **change})
            self.assertEqual(status, 400, change)
            self.assertIn(why, said["error"])
        # Change it, with another name.
        call("/api/skills", {**ok, "old": "shop-texts", "name": "shop", "always": True, "text": "Be short."})
        self.assertEqual(names(own=True), ["shop"])
        self.assertIn("[Skill shop] Be short.", b.SKILLS.rule())
        # A pasted SKILL.md brings its own name.
        pasted = "---\r\nname: my-pdf\r\ndescription: \"Use for PDFs: all\"\r\nlicense: x\r\n---\r\n# PDF\r\nDo it."
        self.assertEqual(call("/api/skills", {"action": "save", "text": pasted})[1]["name"], "my-pdf")
        s = next(x for x in b.SKILLS.all() if x["name"] == "my-pdf")
        self.assertEqual((s["description"], s["text"], s["always"]), ("Use for PDFs: all", "# PDF\nDo it.", False))
        # Remove: only your own.
        for name in ("fix-bugs", "../../config", "shop-texts"):
            self.assertEqual(call("/api/skills", {"action": "remove", "name": name})[0], 400, name)
        call("/api/skills", {"action": "remove", "name": "shop"})
        self.assertEqual(names(own=True), ["my-pdf"])
        self.assertNotIn("path", call("/api/skills")[1]["skills"][0])

    def test_a_message_brings_them_along(self):
        got = []

        def play(agent, project, system, message, holder, progress, mode):
            got.append((agent, system, message))
            return "ok [DONE]"
        b.CONFIG["ais"].update(cloud={"name": "Cloud", "kind": "llm", "service": "openai", "url": "https://x", "model": "m", "access": "read"},
                               small={"name": "Small", "kind": "llm", "service": "ollama", "url": "http://x", "model": "m", "access": "read"})
        self.addCleanup(lambda: (b.CONFIG["ais"].clear(), b.load_agents()))
        b.load_agents()
        with mock.patch.object(b, "run_agent", play):
            for agent, listed, inline in (("claude", True, False), ("cloud", True, False), ("small", False, True)):
                for text in ("hello", "/fix-bugs it crashes"):
                    got.clear()
                    pid = os.urandom(4).hex()
                    b.write_project({"id": pid, "name": "t", "path": tempfile.mkdtemp(), "messages": [], "team": [agent], "sessions": {}})
                    call(f"/api/projects/{pid}/send", {"to": agent, "text": text})
                    end = time.time() + 10
                    while (not got or call(f"/api/projects/{pid}")[1]["status"] != "idle") and time.time() < end:
                        time.sleep(0.02)
                    _, system, message = got[0]
                    self.assertEqual("[Skills]" in system, listed, agent)
                    self.assertEqual("[Skill save-tokens]" in system, listed, agent)
                    self.assertEqual("The user wants you to use" in message, text != "hello", agent)
                    self.assertEqual("See it fail" in message, inline and text != "hello", agent)

    def test_a_cloud_model_may_read_them(self):
        root = tempfile.mkdtemp()
        box = llm.Tools(root, closed=[b.HOME])
        guide = b.SKILLS.built_in / "fix-bugs.md"
        with self.assertRaises(llm.ToolError):
            box.read_file(str(guide))
        box.extra.add(guide.resolve())
        self.assertIn("See it fail", box.read_file(str(guide)))
        with self.assertRaises(llm.ToolError):
            box.find(str(guide), change=True)


if __name__ == "__main__":
    unittest.main()
