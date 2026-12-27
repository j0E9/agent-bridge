"""Pictures and files in a message: storing them, showing them and giving them to every kind of AI.
Run: python tests/test_attach.py"""
import base64
import http.client
import json
import struct
import threading
import unittest
import zlib
from pathlib import Path
from urllib.parse import quote

import test_team as t  # its pretend model service, and a data folder of its own

b, llm = t.b, t.llm


def png(width=2, height=2):
    def part(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * width) * height)) + part(b"IEND", b""))


PNG, JPG = png(), b"\xff\xd8\xff\xe0small copy"


class Attach(t.Base):
    @classmethod
    def setUpClass(cls):
        cls.server = b.Server(("127.0.0.1", 0), b.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def ask(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        c.request(method, "/api/projects/" + path, body, headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, dict(r.getheaders()), data

    def upload(self, w, name, data, small=None):
        status, _, body = self.ask("POST", f"{w.pid}/files?name={quote(name)}", data)
        self.assertEqual(status, 200, body)
        f = json.loads(body)
        if small:
            self.assertEqual(self.ask("POST", f"{w.pid}/files?small={f['id']}", small)[0], 200)
        return f

    def post(self, w, files, text="look", to=None):
        return self.ask("POST", f"{w.pid}/send", json.dumps({"to": to or b.team_of(b.read_project(w.pid))[0], "text": text,
                                                             "relay": False, "files": files}))

    def test_store_and_show(self):
        w = self.project("claude")
        pic = self.upload(w, "my shot.png", PNG, JPG)
        self.assertEqual((pic["name"], pic["size"], pic["image"]), ("my shot.png", len(PNG), True))
        status, head, data = self.ask("GET", f"{w.pid}/files/{pic['id']}")
        self.assertEqual((status, data, head["Content-Type"], head["X-Content-Type-Options"]), (200, JPG, "image/jpeg", "nosniff"))
        self.assertEqual(self.ask("GET", f"{w.pid}/files/{pic['id']}?full")[2], PNG)
        page = self.upload(w, "fake.png", b"<script>alert(1)</script>")  # its name doesn't make it a picture
        self.assertFalse(page["image"])
        self.assertEqual(self.ask("GET", f"{w.pid}/files/{page['id']}")[0], 404)
        other = self.project("claude")
        for path in (f"{other.pid}/files/{pic['id']}", f"{w.pid}/files/..", f"{w.pid}/files/" + "0" * 12):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
        self.assertEqual(self.post(other, [pic["id"]])[0], 400)
        self.assertEqual(self.ask("POST", f"{w.pid}/delete", "{}")[0], 200)
        self.assertFalse((b.HOME / "files" / w.pid).exists())
        self.assertTrue(self.dir.exists())

    def test_names_and_limits(self):
        w = self.project("claude")
        for name, want in (("../../evil.txt", "_.._evil.txt"), ("C:\\x\\a.txt", "C__x_a.txt"), ("a\nb\u202e.txt", "a_b_.txt"), ("con.txt", "_con.txt"),
                           ("...", "file"), ("a:b.txt", "a_b.txt"), ("x" * 300 + ".jpeg", "x" * 95 + ".jpeg"), ("தமிழ் 写真.txt", "தமிழ் 写真.txt")):
            f = self.upload(w, name, b"x")
            self.assertEqual(f["name"], want)
            path = b.FILES.path(w.pid, f["id"])
            self.assertEqual(path.parent, b.HOME / "files" / w.pid / f["id"])
        for body, length in ((b"", "0"), (b"x", str(26 * 1024 * 1024)), (b"x", "-1"), (b"x", "abc")):
            self.assertEqual(self.ask("POST", f"{w.pid}/files?name=a", body, **{"Content-Length": length})[0], 400, length)
        self.assertEqual(self.ask("POST", "nope/files?name=a", b"x")[0], 400)
        self.assertEqual(self.ask("POST", f"{w.pid}/files?name=a", b"x", Origin="http://evil.example")[0], 403)
        self.assertEqual(self.ask("POST", f"{w.pid}/files?small=../../x", b"x")[0], 400)
        self.assertEqual(self.ask("POST", f"{w.pid}/files?small={f['id']}", b"<html>")[0], 400)
        self.assertEqual(list((b.HOME / "files" / w.pid).glob("*.part")), [])
        for bad in ("x", ["x"], [None], [f["id"]] * 11):
            self.assertEqual(self.post(w, bad)[0], 400, bad)
        self.assertEqual(self.post(w, [], text=" ")[0], 400)

    def test_other_models_get_pictures_and_texts(self):
        for service in ("custom", "ollama"):
            with self.subTest(service):
                t.SEEN.clear()
                a = t.add("M " + service, service)
                w = self.project(a)
                files = [self.upload(w, "pic.png", PNG, JPG), self.upload(w, "plan.txt", b"secret plan 42"), self.upload(w, "x.bin", b"\0\1")]
                if service == "ollama":  # the pretend one says what it can do
                    real, llm.ollama_model = llm.ollama_model, lambda *x: (8192, True, True)
                    self.addCleanup(setattr, llm, "ollama_model", real)
                t.ANSWERS[:] = [{"calls": [("read_file", {"path": str(b.FILES.path(w.pid, files[1]["id"]))}),
                                           ("write_file", {"path": str(b.FILES.path(w.pid, files[1]["id"])), "content": "x"}),
                                           ("read_file", {"path": str(b.CONFIG_FILE)})]}, {"content": "Seen."}]
                self.assertEqual(self.post(w, [f["id"] for f in files], text="")[0], 200)
                p = self.wait(w)
                self.assertEqual([f["name"] for f in p["messages"][0]["files"]], ["pic.png", "plan.txt", "x.bin"])
                chats = [x[2]["messages"] for x in t.SEEN if x[2] and "messages" in x[2]]
                said, data = chats[0][-1], base64.b64encode(JPG).decode()
                if service == "ollama":
                    self.assertEqual(said["images"], [data])
                    text = said["content"]
                else:
                    self.assertEqual(said["content"][1], {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}})
                    text = said["content"][0]["text"]
                self.assertIn("secret plan 42", text)
                self.assertIn("isn't a text file", text)
                results = [m["content"] for m in chats[1] if m["role"] == "tool"]
                self.assertEqual(results[0], "secret plan 42")  # it may read the attached file, but not change it or read others there
                self.assertIn("can read files there, but not change", results[1])
                self.assertIn("off limits", results[2])

    def test_model_that_cannot_see(self):
        a = t.add("Blind")
        w = self.project(a)
        t.ANSWERS[:] = [("status", 400, "unknown variant image_url"), {"content": "I can't see it."}]
        self.post(w, [self.upload(w, "pic.png", PNG)["id"]])
        self.assertEqual(self.wait(w)["messages"][-1]["text"], "I can't see it.")
        self.assertIn("You can't see the attached pictures", t.SEEN[-1][2]["messages"][-1]["content"])
        w = self.project(t.add("Blind too", "ollama"))  # the pretend Ollama doesn't list "vision"
        t.ANSWERS[:] = [{"content": "No eyes."}]
        self.post(w, [self.upload(w, "pic.png", PNG)["id"]])
        self.wait(w)
        self.assertNotIn("images", t.SEEN[-1][2]["messages"][-1])

    def test_teammates_and_the_command_line_ais(self):
        got = {}

        def run(agent, project, system, message, holder, progress, mode):
            got[agent] = (message, holder["files"])
            return "ok"
        real, b.run_agent = b.run_agent, run
        self.addCleanup(setattr, b, "run_agent", real)
        w = self.project("claude", "codex")
        f = self.upload(w, "pic.png", PNG)
        path = str(b.FILES.path(w.pid, f["id"]))
        self.assertEqual(self.post(w, [f["id"]], to=["claude"])[0], 200)
        self.wait(w)
        self.assertIn(path, got["claude"][0])
        self.assertEqual(self.post(w, [], text="and you?", to=["codex"])[0], 200)
        self.wait(w)
        self.assertIn(path, got["codex"][0])  # it wasn't sent to Codex, but Codex should know about it
        self.assertEqual([x["path"] for x in got["codex"][1]], [path])

    def test_only_the_newest_pictures_are_sent(self):
        path = self.dir / "p.png"
        path.write_bytes(PNG)
        old = [{"role": "user", "content": f"m{i}", "images": [str(path)] * 4} for i in range(3)]
        sent = llm.clean(old, "openai")
        self.assertEqual([len(m["content"]) - 1 if isinstance(m["content"], list) else 0 for m in sent], [0, 2, 4])
        self.assertEqual(old[0]["images"], [str(path)] * 4)
        self.assertGreater(llm.size(old[0]), 4 * llm.PICTURE_SIZE)
        path.unlink()
        self.assertEqual(llm.clean(old, "openai")[2]["content"], "m2")


if __name__ == "__main__":
    unittest.main()
