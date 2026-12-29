"""Files the AIs make: finding them, showing them in the chat, opening and saving them.
Run: python tests/test_made.py"""
import json
import os
import threading
import time
import unittest
import zipfile

import test_attach as a  # its web server and picture

b, made, PNG = a.b, a.b.made, a.PNG


class Made(a.t.Base):
    setUpClass = classmethod(a.Attach.setUpClass.__func__)
    tearDownClass = classmethod(a.Attach.tearDownClass.__func__)
    ask = a.Attach.ask

    def agents(self, work):
        """Replace the AIs by work(agent, mode, message, system) -> reply."""
        real, b.run_agent = b.run_agent, lambda agent, p, system, message, holder, progress, mode: work(agent, system)
        self.addCleanup(setattr, b, "run_agent", real)

    def write(self, name, data=b"data"):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_new_files_are_shown_once(self):
        old = self.write("old.png", PNG)
        os.utime(old, (1, 1))
        time.sleep(1.2)

        def work(agent, system):
            self.write("art/bike.png", PNG)
            for name in ("report.pdf", "clip.mp4", "page.html", "notes.md", "code.py", "empty.pdf", ".hidden.png",
                         "node_modules/x/logo.png", ".git/y.png", "~$report.docx"):
                self.write(name, b"" if name.startswith("empty") else b"data")
            return "I made bike.png and page.html."
        self.agents(work)
        w = self.project("claude")
        self.say(w, "claude", "go")
        got = self.wait(w)["messages"][-1]["made"]
        self.assertEqual({(f["path"], f["kind"]) for f in got}, {("art/bike.png", "image"), ("page.html", "file"),
                                                                ("report.pdf", "file"), ("clip.mp4", "video")})
        self.assertEqual({f["name"] for f in got[:2]}, {"bike.png", "page.html"})  # the ones the reply names come first
        self.agents(lambda agent, system: "Nothing new, bike.png is still there.")
        self.say(w, "claude", "and?")
        self.assertNotIn("made", self.wait(w)["messages"][-1])
        self.agents(lambda agent, system: str(self.write("art/bike.png", PNG + b"2")))
        self.say(w, "claude", "make it blue")
        self.assertEqual([f["name"] for f in self.wait(w)["messages"][-1]["made"]], ["bike.png"])

    def apk(self, name, signed=True):
        """A file like an Android app. The signature block sits between the files and their list."""
        path = self.write(name)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("AndroidManifest.xml", name.split("/")[-1])
            if signed:
                z.fp.seek(z.start_dir)
                z.fp.write(b"APK Sig Block 42")
                z.start_dir = z.fp.tell()
        return path

    def test_android_apps(self):
        def work(agent, system):
            self.assertIn("Install button", system)
            self.write("app/src/main/res/icon.png")
            self.apk("build/aligned.apk", signed=False)
            for name in ("build/app/outputs/flutter-apk/app-debug.apk", "build/app/outputs/apk/debug/app-debug.apk",
                         "build/app/intermediates/apk/app-debug.apk",
                         "app/build/outputs/apk/shop-debug-androidTest.apk"):
                self.apk(name)
            return "The app is ready."
        self.agents(work)
        w = self.project("claude")
        self.say(w, "claude", "build it")
        got = self.wait(w)["messages"][-1]["made"]
        self.assertEqual([(f["name"], f["kind"]) for f in got], [("app-debug.apk", "app"), ("icon.png", "image")])
        n = len(b.read_project(w.pid)["messages"])
        status, headers, body = self.ask("GET", f"{w.pid}/made/{n}/0/app-debug.apk?save&install")
        self.assertEqual((status, body[:2], headers["Content-Type"]), (200, b"PK", "application/vnd.android.package-archive"))
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_an_app_built_earlier_is_shown_when_it_is_named(self):
        for path in (self.apk("shop.apk"), self.apk("other.apk"), self.write("report.pdf")):
            os.utime(path, (1, 1))
        time.sleep(1.2)
        self.apk("steps/base.apk")
        self.agents(lambda agent, system: str(self.apk("steps/base.apk")) and "Here is shop.apk. The text is in report.pdf.")
        w = self.project("claude")
        self.say(w, "claude", "give me the app")
        self.assertEqual([f["name"] for f in self.wait(w)["messages"][-1]["made"]], ["shop.apk"])

    def test_the_final_answer_shows_what_a_teammate_made(self):
        def work(agent, system):
            if agent == "codex":
                self.write("bike.png", PNG)
                return "Made it. [DONE]"
            return "Looks good. [DONE]"
        self.agents(work)
        w = self.project("claude", "codex")
        self.say(w, "codex", "draw", relay=True)
        messages = self.wait(w)["messages"]
        self.assertEqual([[f["name"] for f in m.get("made", [])] for m in messages if m["from"] != "bridge"], [[], [], ["bike.png"]])

    def test_a_busy_teammate_keeps_its_unfinished_files(self):
        half, go = threading.Event(), threading.Event()

        def work(agent, system):
            if agent == "codex":
                self.write("clip.mp4")
                half.set()
                go.wait(10)
                return "The video is ready."
            half.wait(10)
            self.write("report.pdf")
            return "See report.pdf."
        self.agents(work)
        w = self.project("claude", "codex")
        self.say(w, "all", "go")
        for _ in range(500):
            if len(b.read_project(w.pid)["messages"]) > 1:
                break
            time.sleep(0.01)
        go.set()
        shown = {m["from"]: [f["name"] for f in m.get("made", [])] for m in self.wait(w)["messages"]}
        self.assertEqual((shown["claude"], shown["codex"]), (["report.pdf"], ["clip.mp4"]))

    def test_many_files_and_links_out_of_the_project(self):
        for i in range(20):
            self.write(f"shot{i}.png", PNG)
        got, more = made.find(self.dir, 0, {}, "")
        self.assertEqual((len(got), more), (made.MAX_SHOWN, 8))
        secret = b.HOME / "secret.pdf"
        secret.write_bytes(b"secret")
        try:
            (self.dir / "link.pdf").symlink_to(secret)
        except OSError:
            self.skipTest("links need extra rights here")
        self.assertEqual(made.find(self.dir, 0, {}, "link.pdf")[0][0]["kind"], "image")
        self.assertIsNone(made.locate(self.dir, [{"made": [{"path": "link.pdf"}]}], 1, 0))

    def test_show_save_and_open(self):
        w = self.project("claude")
        names = {"bike.png": PNG, "clip.mp4": b"0123456789", "my ünï.html": b"<script>1</script>", "run.exe": b"x"}
        for name, data in names.items():
            self.write(name, data)
        files = [{"path": n, "name": n, "size": 1, "kind": "file", "time": 1} for n in (*names, "../out.pdf", "gone.pdf")]
        b.add_message(w.pid, "claude", "user", "here", made=(files, 0))
        url = f"{w.pid}/made/1/"
        status, head, data = self.ask("GET", url + "0/bike.png?v=1")
        self.assertEqual((status, head["Content-Type"], data), (200, "image/png", PNG))
        self.assertNotIn("Content-Disposition", head)
        self.assertIn("sandbox", head["Content-Security-Policy"])
        self.assertIn("attachment", self.ask("GET", url + "0/bike.png?save")[1]["Content-Disposition"])
        head = self.ask("GET", url + "2")[1]  # never shown as a page of this app
        self.assertEqual(head["Content-Disposition"], "attachment; filename*=UTF-8''my%20%C3%BCn%C3%AF.html")
        for ask, want in (("bytes=2-4", (206, b"234", "bytes 2-4/10")), ("bytes=7-", (206, b"789", "bytes 7-9/10")),
                          ("bytes=-2", (206, b"89", "bytes 8-9/10")), ("bytes=5-99", (206, b"56789", "bytes 5-9/10")),
                          ("bytes=10-", (416, b"", "bytes */10")), ("bytes=x", (200, b"0123456789", None)),
                          ("bytes=1-2,4-5", (200, b"0123456789", None))):
            status, head, data = self.ask("GET", url + "1", Range=ask)
            self.assertEqual((status, data, head.get("Content-Range")), want, ask)
        # The phone puts a download together from parts, which must be of the same file.
        tags = [self.ask("GET", url + "1", Range=r)[1]["ETag"] for r in ("bytes=0-4", "bytes=5-9")]
        self.write("clip.mp4", b"9876543210x")
        self.assertEqual(tags[0], tags[1])
        self.assertNotEqual(tags[0], self.ask("GET", url + "1", Range="bytes=5-9")[1]["ETag"])
        for bad in ("3", "4", "5", "9", "-1", "x", "0/a/b"):
            self.assertEqual(self.ask("GET", url + bad)[0], 404, bad)
        self.assertEqual(self.ask("GET", f"{w.pid}/made/0/0")[0], 404)

        opened = []
        real, made.open_file = made.open_file, lambda path: opened.append(path.name)
        self.addCleanup(setattr, made, "open_file", real)
        for i, want in ((0, 200), (3, 400), (4, 400), (5, 400), (None, 400), ([], 400)):
            self.assertEqual(self.ask("POST", f"{w.pid}/open", json.dumps({"n": 1, "i": i}))[0], want, i)
        self.assertEqual(self.ask("POST", f"{w.pid}/open", '{"n": 1, "i": 0}', Origin="http://evil.example")[0], 403)
        b.Handler.on_phone = True
        self.addCleanup(setattr, b.Handler, "on_phone", False)
        self.assertEqual(self.ask("POST", f"{w.pid}/open", '{"n": 1, "i": 0}')[0], 403)
        self.assertEqual(opened, ["bike.png"])

    def test_the_ais_know_about_it(self):
        w = self.project("claude", "codex")
        rules = {x: w.lane(x).rules("build") for x in ("claude", "codex")}
        self.assertIn("Codex can create pictures", rules["claude"])
        self.assertIn("You can create pictures", rules["codex"])
        self.assertNotIn("{", rules["claude"] + rules["codex"])
        self.assertNotIn("make the real file", w.lane("claude").rules("discuss"))


if __name__ == "__main__":
    unittest.main()
