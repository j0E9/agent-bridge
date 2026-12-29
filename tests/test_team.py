"""Tests for teams of any size and for plain models, against a pretend model service.
Run: python tests/test_team.py"""
import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ["AGENT_BRIDGE_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge as b  # noqa: E402
import llm  # noqa: E402

SEEN = []      # (path, headers, body) of every request
ANSWERS = []   # what to answer next: a dict (message), ("status", code, text), ("hang",) or ("cut",)


class Service(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        SEEN.append((self.path, dict(self.headers), None))
        self.reply({"models": [{"name": "tiny:1b"}]} if self.path == "/api/tags" else {"data": [{"id": "models/big"}]})

    def reply(self, obj, status=200):
        raw = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, dict(self.headers), body))
        if self.path == "/api/show":
            return self.reply({"model_info": {"x.context_length": 8192}, "capabilities": ["completion", "tools"]})
        a = ANSWERS.pop(0)
        if isinstance(a, tuple) and a[0] == "status":
            return self.reply({"error": {"message": a[2]}}, a[1])
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson" if self.path == "/api/chat" else "text/event-stream")
        self.end_headers()
        if isinstance(a, tuple):
            self.wfile.flush()
            if a[0] == "hang":
                time.sleep(20)
            return
        if self.path == "/api/chat":
            for part in ({"message": {"content": a.get("content", ""), "tool_calls": [
                    {"function": {"name": n, "arguments": x}} for n, x in a.get("calls", [])]}}, {"done": True}):
                self.wfile.write(json.dumps(part).encode() + b"\n")
            return
        parts = [{"content": c} for c in a.get("content", "")]  # one letter at a time
        for i, (n, x) in enumerate(a.get("calls", [])):
            x = json.dumps(x)
            parts += [{"tool_calls": [{"index": i, "id": f"c{i}", "function": {"name": n, "arguments": ""}}]},
                      {"tool_calls": [{"index": i, "function": {"arguments": x[:5]}}]},
                      {"tool_calls": [{"index": i, "function": {"arguments": x[5:]}}]}]
        for p in parts:
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": p}]}).encode() + b"\n\n")
        self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')


SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Service)
SERVER.daemon_threads = True
SERVER.handle_error = lambda *a: None  # a cut-off connection is part of the tests
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{SERVER.server_address[1]}"


def add(name, service="custom", **more):
    return b.change_ais({"action": "save", "kind": "llm", "service": service, "url": URL, "model": "m",
                         "access": "edit", "name": name, **more})["id"]


class Base(unittest.TestCase):
    def setUp(self):
        SEEN.clear()
        ANSWERS.clear()
        b.save_config({"ais": {}})
        b.load_agents()
        self.dir = Path(tempfile.mkdtemp())
        self.nudge = False
        real = llm.Tools.__init__

        def init(tools, *a, **k):  # a reply without tools gets one nudge; only one test is about that
            real(tools, *a, **k)
            tools.used = 0 if self.nudge else 1
        llm.Tools.__init__ = init
        self.addCleanup(setattr, llm.Tools, "__init__", real)

    def project(self, *team):
        p = {"id": os.urandom(4).hex(), "name": "t", "path": str(self.dir), "messages": [], "team": list(team),
             "sessions": {"claude": None, "codex": None}}
        b.write_project(p)
        return b.worker_for(p["id"])

    def wait(self, w, seconds=15):
        end = time.time() + seconds
        time.sleep(0.1)
        while w.status != "idle" and time.time() < end:
            time.sleep(0.02)
        time.sleep(0.1)
        self.assertEqual(w.status, "idle")
        return b.read_project(w.pid)

    def say(self, w, to, text, relay=False, hops=9, mode="build"):
        b.add_message(w.pid, "user", to, text)
        return w.submit(to, "user", text, relay, hops, mode)


class PlainModel(Base):
    def test_works_with_files_and_remembers(self):
        for service in ("custom", "ollama"):
            with self.subTest(service):
                SEEN.clear()
                (self.dir / "src/a.py").unlink(missing_ok=True)
                a = add("M " + service, service)
                w = self.project(a)
                ANSWERS[:] = [{"content": "Let me write.", "calls": [("write_file", {"path": "src/a.py", "content": "x = 1\n"})]},
                              {"calls": [("read_file", {"path": "src/a.py"}), ("list_files", {})]},
                              {"content": "Made it."}, {"content": "You said go."}]
                self.say(w, a, "go")
                p = self.wait(w)
                self.assertEqual(p["messages"][-1]["text"], "Made it.")
                self.assertEqual((self.dir / "src/a.py").read_text(), "x = 1\n")
                chats = [x[2] for x in SEEN if x[2] and "messages" in x[2]]
                self.assertEqual([m["content"] for m in chats[2]["messages"][-2:]], ["x = 1", "src/a.py"])
                self.say(w, a, "what did I say?")
                self.wait(w)
                last = [x[2] for x in SEEN if x[2] and "messages" in x[2]][-1]["messages"]
                self.assertIn("go", last[1]["content"])
                self.assertEqual(last[0]["role"], "system")
                self.assertNotIn('"_i"', json.dumps(last))
                if service == "ollama":
                    self.assertEqual(chats[0]["options"]["num_ctx"], 8192)  # no more than the model was made for

    def test_says_what_was_really_changed(self):
        self.nudge = True
        x, y = add("Ann"), add("Bob", access="read")
        w = self.project(x, y)
        ANSWERS[:] = [{"content": "I fixed it."}, {"content": "Really."}, {"content": "I see. [DONE]"}]
        self.say(w, x, "fix it", relay=True, mode="build", hops=1)
        p = self.wait(w)
        self.assertIn("You used no tool", SEEN[1][2]["messages"][-1]["content"])
        self.assertIn("Ann changed no files", SEEN[2][2]["messages"][-1]["content"])
        self.assertEqual([m.get("changed") for m in p["messages"]], [None, [], None])
        ANSWERS[:] = [{"calls": [("write_file", {"path": "a.txt", "content": "x"})]}, {"content": "Done."}]
        self.say(w, x, "fix it")
        self.assertEqual(self.wait(w)["messages"][-1]["changed"], ["a.txt"])
        ANSWERS[:] = [{"calls": [("write_file", {"path": "b.txt"})]}, {"content": "Here is the code."},
                      {"calls": [("write_file", {"path": "b.txt", "content": "x"})]}, {"content": "Done."}]
        self.say(w, x, "again")
        self.assertEqual(self.wait(w)["messages"][-1]["changed"], ["b.txt"])
        told = [m["content"] for m in SEEN[-1][2]["messages"]]
        self.assertTrue(any("write_file also needs: content" in t for t in told))
        self.assertIn(llm.NUDGE_FAILED, told)

    def test_live_message_and_stop(self):
        a = add("M")
        w = self.project(a)
        gate = threading.Event()
        real = llm.Tools.list_files
        llm.Tools.list_files = lambda *x, **k: (gate.wait(5), "files")[1]
        try:
            ANSWERS[:] = [{"calls": [("list_files", {})]}, {"content": "blue it is"}]
            self.say(w, a, "go")
            time.sleep(0.4)
            self.assertEqual(self.say(w, a, "make it blue"), {a: "live"})
            gate.set()
            self.wait(w)
        finally:
            llm.Tools.list_files = real
        self.assertIn("make it blue", SEEN[-1][2]["messages"][-1]["content"])
        ANSWERS[:] = [("hang",)]
        self.say(w, a, "long")
        time.sleep(0.5)
        t = time.time()
        w.stop()
        p = self.wait(w)
        self.assertLess(time.time() - t, 3)
        self.assertEqual(p["messages"][-1]["text"], "M stopped.")

    def test_a_stuck_model_is_cut_off(self):
        a = add("M")
        w = self.project(a)
        ANSWERS[:] = [{"content": "Good start. " + "I will do it now. " * 400}]
        self.say(w, a, "go")
        text = self.wait(w)["messages"][-1]["text"]
        self.assertLess(len(text), 400)
        self.assertIn("kept repeating", text)
        self.assertEqual(llm.repeating("| --- | --- |\n" + "-" * 200 + "a normal text, with words. " * 3), 0)

    def test_stop_kills_a_command(self):
        a = add("M", access="full")
        w = self.project(a)
        ANSWERS[:] = [{"calls": [("run_command", {"command": f'"{sys.executable}" -c "import time; time.sleep(30)"'})]}]
        self.say(w, a, "go")
        time.sleep(1)
        t = time.time()
        w.stop()
        self.wait(w)
        self.assertLess(time.time() - t, 6)

    def test_problems(self):
        real, b.TRY_AGAIN = b.TRY_AGAIN, ()  # test_research.py is about trying again
        self.addCleanup(setattr, b, "TRY_AGAIN", real)
        a = add("M")
        w = self.project(a)
        for answers, want in (([("status", 401, "bad key")], "key was refused"), ([("cut",)], "middle of the reply"),
                              ([("status", 400, "m does not support tools"), {"content": "just talk"}], "just talk"),
                              ([("status", 503, "busy"), {"content": "back"}], "back")):
            ANSWERS[:] = answers
            self.say(w, a, "go")
            self.assertIn(want, self.wait(w)["messages"][-1]["text"])
        ANSWERS[:] = [{"content": '```json\n{"name": "list_files", "arguments": {}}\n```'}, {"content": "ok"}]
        self.say(w, a, "go")
        self.assertEqual(self.wait(w)["messages"][-1]["text"], "ok")

    def test_rights(self):
        def offered(access, mode, commands="auto"):
            b.CONFIG["commands"] = commands
            a = add("M", access=access)
            w = self.project(a)
            ANSWERS[:] = [{"calls": [("run_command", {"command": "echo hi"})]}, {"content": "x"}]
            self.say(w, a, "go", mode=mode)
            self.wait(w)
            b.change_ais({"action": "remove", "id": a})
            result = SEEN[-1][2]["messages"][-1]["content"]
            return {t["function"]["name"] for t in SEEN[-1][2]["tools"]} & {"write_file", "run_command"}, "hi" in result
        try:
            self.assertEqual(offered("read", "build"), (set(), False))
            self.assertEqual(offered("edit", "build"), ({"write_file"}, False))
            self.assertEqual(offered("full", "build"), ({"write_file", "run_command"}, True))
            self.assertEqual(offered("full", "discuss"), (set(), False))
            self.assertEqual(offered("full", "build", "blocked"), ({"write_file"}, False))
        finally:
            b.CONFIG["commands"] = "auto"


class Files(Base):
    def test_reads_everywhere_but_changes_only_its_folders(self):
        away, also, keys = (Path(tempfile.mkdtemp()) for _ in range(3))
        (away / "data.csv").write_text("price,42")
        (away / ".env").write_text("KEY=1")
        (away / ".npmrc").write_text("KEY=2")
        (keys / "note.txt").write_text("KEY=3")
        t = llm.Tools(self.dir, also=[also], closed=[keys])
        self.assertEqual(t.read_file(str(away / "data.csv")), "price,42")
        self.assertEqual(t.list_files(str(away)), (away / "data.csv").resolve().as_posix())
        self.assertIn("data.csv:1: price,42", t.search("PRICE", str(away)))
        self.assertEqual(t.search("KEY", str(away)), "Not found.")
        for shut in (away / ".env", away / ".npmrc", keys / "note.txt", Path.home() / ".ssh/config", Path.home() / ".codex/auth.json"):
            with self.assertRaisesRegex(llm.ToolError, "off limits", msg=shut):
                t.read_file(str(shut))
        with self.assertRaisesRegex(llm.ToolError, "can read files there"):
            t.edit_file(str(away / "data.csv"), "42", "43")
        self.assertEqual(t.write_file(str(also / "new.txt"), "x"), "Created.")
        self.assertEqual((also / "new.txt").read_text(), "x")

    def test_stays_in_the_project(self):
        outside = self.dir.parent / "outside.txt"
        outside.write_text("secret")
        t = llm.Tools(self.dir)
        (self.dir / ".env").write_text("KEY=1")
        for bad in ("../outside.txt", str(outside), ".env", ".ENV", "sub/../../outside.txt", "x/server.pem", ".git/config"):
            with self.assertRaises(llm.ToolError, msg=bad):
                t.write_file(bad, "x")
        try:
            (self.dir / "link").symlink_to(self.dir.parent, target_is_directory=True)
        except OSError:
            pass  # Windows allows links only to some users
        else:
            with self.assertRaises(llm.ToolError):
                t.write_file("link/outside.txt", "x")
        self.assertNotIn("KEY", t.search("KEY"))
        self.assertEqual(outside.read_text(), "secret")

    def test_edit(self):
        t = llm.Tools(self.dir)
        f = self.dir / "a.txt"
        f.write_bytes("één\r\ntwo\r\ntwo\r\n".encode())
        self.assertEqual(t.edit_file("a.txt", "één\ntwo", "1\n2"), "Changed.")
        self.assertEqual(f.read_bytes(), b"1\r\n2\r\ntwo\r\n")
        for old in ("nope", ""):
            with self.assertRaises(llm.ToolError):
                t.edit_file("a.txt", old, "x")

    def test_never_replaces_a_file_unseen(self):
        t = llm.Tools(self.dir)
        f = self.dir / "a.txt"
        f.write_text("one\ntwo")
        with self.assertRaises(llm.ToolError):
            t.write_file("a.txt", "x")
        t.read_file("a.txt", 1, 1)  # only a part
        with self.assertRaises(llm.ToolError):
            t.write_file("a.txt", "x")
        t.read_file("a.txt")
        f.write_text("a teammate was here")
        with self.assertRaises(llm.ToolError):
            t.write_file("a.txt", "x")
        t.read_file("a.txt")
        t.write_file("a.txt", "x")
        t.write_file("a.txt", "y")
        self.assertEqual(f.read_text(), "y")

    def test_fit(self):
        call = {"id": "1", "function": {"name": "x", "arguments": "{}"}}
        m = []
        for i in range(30):
            m += [{"role": "user", "content": f"q{i} " + "u" * 200}, {"role": "assistant", "content": "", "tool_calls": [call]},
                  {"role": "tool", "content": "t" * 5000}, {"role": "assistant", "content": "a" * 300}]
        m.append({"role": "user", "content": "now"})
        for limit in (300, 2000, 20000, 10 ** 6):
            got = llm.fit(m, limit)
            self.assertEqual(got[0]["role"], "user")
            self.assertEqual(got[-1]["content"], "now")
            self.assertLessEqual(sum(map(llm.size, got)), limit)
        one = [m[0]] + m[1:3] * 40  # a single long task
        got = llm.fit(one, 5000)
        self.assertEqual([x["role"] for x in got[:3]], ["user", "assistant", "tool"])


class Team(Base):
    def test_three_take_turns_and_hear_each_other(self):
        x, y, z = add("Ann"), add("Bob"), add("Cy")
        w = self.project(x, y, z)
        ANSWERS[:] = [{"content": "I start."}, {"content": "I go on."}, {"content": "Third."}, {"content": "All built. [DONE]"},
                      {"content": "Checked. [DONE]"}]
        self.say(w, x, "build it", relay=True)
        p = self.wait(w)
        self.assertEqual([(m["from"], m["to"]) for m in p["messages"]],
                         [("user", x), (x, y), (y, z), (z, x), (x, y), (y, "user")])
        third = SEEN[2][2]["messages"][-1]["content"]
        self.assertIn("Ann to Bob: I start.", third)
        self.assertIn("the user to Ann: build it", third)
        self.assertTrue(third.endswith("I go on.\n\n(Agent Bridge checked: Bob changed no files with its tools in this turn.)"))
        self.assertIn("Your teammates: Bob (can read and change files); Cy", SEEN[0][2]["messages"][0]["content"])
        self.assertIn("says the work is finished", SEEN[4][2]["messages"][-1]["content"])

    def test_named_teammate_goes_next(self):
        x, y, z = add("Ann"), add("Bob"), add("Cy Two")
        w = self.project(x, y, z)
        ANSWERS[:] = [{"content": "Plan.\n[TO CY TWO] please check"}, {"content": "Fine. [DONE]"}]
        self.say(w, x, "go", relay=True, mode="discuss")
        self.assertEqual([m["to"] for m in self.wait(w)["messages"]], [x, z, "user"])

    def test_a_request_to_a_teammate_counts_more_than_the_closing_mark(self):
        """"[TO BOB] your view?" with [ANSWER] below it was shown to the user, and Bob never got it."""
        x, y = add("Ann"), add("Bob")
        for mode, mark in (("auto", "[ANSWER]"), ("discuss", "[DONE]")):
            w = self.project(x, y)
            del SEEN[:]
            ANSWERS[:] = [{"content": f"[TO BOB] What is your view?\n\nMy take: yes.\n{mark}"},
                          {"content": "[TO ANN] I agree.\nBoth of us say yes. [DONE]"}]
            self.say(w, x, "discuss my idea", relay=True, mode=mode)
            ms = self.wait(w)["messages"]
            self.assertEqual([(m["from"], m["to"]) for m in ms], [("user", x), (x, y), (y, "user")], mode)
            self.assertEqual(ms[1]["text"], "[TO BOB] What is your view?\n\nMy take: yes.")
            self.assertEqual([m["n"] for m in ms if m.get("final")], [ms[-1]["n"]])
            self.assertIn("one complete answer", SEEN[1][2]["messages"][-1]["content"])
        w = self.project(x, y)  # a plain answer still goes to the user at once
        ANSWERS[:] = [{"content": "It is 4. [ANSWER]"}]
        self.say(w, x, "2 + 2?", relay=True, mode="auto")
        self.assertEqual([m["to"] for m in self.wait(w)["messages"]], [x, "user"])

    def test_a_local_models_question_goes_to_a_teammate(self):
        x, y = add("Ann", "ollama"), add("Bob")
        w = self.project(x, y)
        ANSWERS[:] = [{"content": "Hm. [ASK USER] Which file?"}, {"content": "That one costs money. [ASK USER] Buy it?"}]
        self.say(w, x, "go", relay=True)
        p = self.wait(w)
        self.assertEqual([(m["from"], m["to"], m["kind"]) for m in p["messages"]][1:3],
                         [(x, y, "message"), (y, "user", "question")])
        self.assertIn("Answer it or do what is needed", SEEN[-1][2]["messages"][-1]["content"])

    def test_hands_over_to_several(self):
        x, y, z = add("Ann"), add("Bob"), add("Cy")
        w = self.project(x, y, z)
        ANSWERS[:] = [{"content": "Plan.\n[TO CY] look\n[TO BOB] check"}, {"content": "a [DONE]"}, {"content": "b [DONE]"}]
        self.say(w, x, "go", relay=True, mode="discuss")
        p = self.wait(w)
        self.assertEqual(p["messages"][1]["to"], [z, y])
        self.assertEqual({m["from"] for m in p["messages"][2:]}, {y, z})

    def test_the_team_decides(self):
        x, y, z = add("Tiny", "ollama"), add("Bob"), add("Cy")
        w = self.project(x, y, z)
        ANSWERS[:] = [{"content": "[TO CY] draw the logo", "calls": [("list_files", {})]}, {"content": "My part is done. [DONE]"},
                      {"content": "Logo drawn. [DONE]"}] + [{"content": "ok [DONE]"}] * 4
        self.assertEqual(self.say(w, "team", "make a shop", relay=True, mode="research"), {y: "started"})  # not the small one
        p = self.wait(w)
        self.assertIn("decide with the team", SEEN[0][2]["messages"][0]["content"])
        self.assertIn((y, z, "note"), [(m["from"], m["to"], m["kind"]) for m in p["messages"]])
        cy = next(s[2]["messages"][-1]["content"] for s in SEEN if s[2] and "You are Cy," in str(s[2].get("messages", "")))
        self.assertIn("make a shop", cy)  # hears what the user asked for
        self.assertIn("draw the logo", cy)

    def test_only_the_mentioned_take_part(self):
        x, y, z = add("Ann"), add("Bob"), add("Cy")
        w = self.project(x, y, z)
        b.add_message(w.pid, x, z, "the sky is green")
        ANSWERS[:] = [{"content": "Just me."}]
        self.assertEqual(self.say(w, [y], "@Bob hi", relay=True), {y: "started"})
        self.assertEqual([m["from"] for m in self.wait(w)["messages"]], [x, "user", y])
        self.assertIn("sky is green", SEEN[-1][2]["messages"][-1]["content"])
        self.assertIn("asked only you", SEEN[-1][2]["messages"][0]["content"])
        ANSWERS[:] = [{"content": "a"}] * 20
        self.say(w, [x, z], "@Ann @Cy talk", relay=True, hops=4)
        self.assertEqual({m["from"] for m in self.wait(w)["messages"][3:]}, {"user", x, z, "bridge"})

    def test_new_folder(self):
        b.CONFIG["projects_folder"] = str(self.dir)
        try:
            self.assertEqual([Path(b.new_folder(n)).name for n in ("Water: app?", "Water app", "../../etc", "nul", "...")],
                             ["Water app", "Water app 2", "etc", "Project nul", "New project"])
            self.assertEqual(len(list(self.dir.iterdir())), 5)
        finally:
            b.CONFIG["projects_folder"] = ""

    def finals(self, w):
        return [(m["from"], m["text"]) for m in self.wait(w)["messages"] if m.get("final")]

    def test_marks_the_final_answer(self):
        x, y = add("Ann"), add("Bob")
        w = self.project(x, y)
        ANSWERS[:] = [{"content": "Built it. [DONE]"}, {"content": "Checked, it works. [DONE]"}]
        self.say(w, x, "build", relay=True)
        self.assertEqual(self.finals(w), [(y, "Checked, it works. [DONE]")])  # not the one that still had to be checked
        ANSWERS[:] = [{"content": "one"}, {"content": "two"}]
        self.say(w, "all", "your view?", mode="discuss")
        self.assertEqual(len(self.finals(w)), 3)  # each answered on its own

    def test_no_final_answer_when_cut_short(self):
        x, y = add("Ann"), add("Bob")
        for answers, hops in (([{"content": "part one"}, {"content": "part two"}], 1),  # no messages left
                              ([{"content": "Which color?\n[ASK USER] Red or blue?"}], 9)):
            w = self.project(x, y)
            ANSWERS[:] = answers
            self.say(w, x, "build", relay=True, hops=hops)
            self.assertEqual(self.finals(w), [], answers)
            ANSWERS[:] = [{"content": "All good. [DONE]"}, {"content": "Yes. [DONE]"}]
            self.say(w, x, "continue", relay=True)
            self.assertEqual(self.finals(w), [(y, "Yes. [DONE]")])

    def test_choose_where_new_projects_go(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), b.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def new(folder, **more):
            c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            c.request("POST", "/api/projects", json.dumps({"new": True, "name": "Idea", "folder": folder, **more}))
            r = c.getresponse()
            answer = json.loads(r.read())
            c.close()
            return r.status, answer

        first, second = self.dir / "first", self.dir / "second"  # the default is made when needed
        second.mkdir()
        b.CONFIG["projects_folder"] = str(first)
        try:
            self.assertEqual(new("")[1]["path"], str(first / "Idea"))
            for bad in ("second", str(self.dir / "typo")):
                status, answer = new(bad)
                self.assertEqual(status, 400, answer)
            self.assertEqual(new(str(second), team=["nobody"])[0], 400)
            self.assertEqual((list(second.iterdir()), (self.dir / "typo").exists()), ([], False))
            self.assertEqual(b.CONFIG["projects_folder"], str(first))
            self.assertEqual(new(f'"{second}"')[1]["path"], str(second / "Idea"))  # "Copy as path" adds quotes
            self.assertEqual(json.loads(b.CONFIG_FILE.read_text(encoding="utf-8"))["projects_folder"], str(second))
            self.assertEqual(new("")[1]["path"], str(second / "Idea 2"))  # remembered
        finally:
            b.save_config({"projects_folder": ""})
            server.shutdown()
            server.server_close()

    def test_everyone_at_once(self):
        ids = [add(n) for n in ("Ann", "Bob", "Cy", "Di", "Ed")]
        w = self.project(*ids)
        ANSWERS[:] = [{"content": "hi"}] * 5
        self.assertEqual(set(self.say(w, "all", "hello")), set(ids))
        self.assertEqual({m["from"] for m in self.wait(w)["messages"]}, {"user", *ids})

    def test_the_best_placed_teammate_checks(self):
        x, y, z = add("Ann"), add("Bob", access="read"), add("Cy", access="full")
        w = self.project(x, y, z)
        ANSWERS[:] = [{"content": "Built. [DONE]"}, {"content": "Good. [DONE]"}]
        self.say(w, x, "go", relay=True)
        self.assertEqual([m["from"] for m in self.wait(w)["messages"]], ["user", x, z])

    def test_two_claudes(self):
        a = b.change_ais({"action": "save", "kind": "claude", "model": "opus", "effort": "low", "name": "Claude Two"})["id"]
        got = []
        real, b.run_cli, find, b.find_cli = b.run_cli, None, b.find_cli, lambda n: n

        def cli(cmd, prompt, cwd, holder, on_event=None, keep_open=False, env=None):
            got.append((cmd, prompt))
            holder["close"] = lambda: None
            return 0, json.dumps({"type": "result", "result": "ok", "session_id": f"s{len(got)}"}), ""
        b.run_cli = cli
        try:
            w = self.project("claude", a)
            self.say(w, a, "x")
            self.wait(w)
            self.say(w, "claude", "x")
            p = self.wait(w)
        finally:
            b.run_cli, b.find_cli = real, find
        self.assertIn("opus", got[0][0])
        self.assertNotIn("opus", got[1][0])
        self.assertEqual((p["sessions"][a], p["sessions"]["claude"]), ("s1", "s2"))


class Quality(Base):
    def test_apps_must_be_good_and_not_only_work(self):
        for ids in (["claude"], ["claude", "codex"]):
            lane = self.project(*ids).lane("claude")
            for mode, has in (("build", True), ("auto", True), ("research", False), ("discuss", False)):
                self.assertEqual("not a website in a shell" in lane.rules(mode), has, (ids, mode))
        for check in (b.CONFIRM_DONE, b.CONFIRM_AUTO):
            self.assertIn("strict paying customer", check.format(who="Ann", done=b.DONE_MARK))


class LongJobs(Base):
    """Events as Claude Code 2.1.353 sends them."""

    def test_shows_what_it_waits_for(self):
        def task(*names):
            return {"type": "system", "subtype": "background_tasks_changed", "tasks": [
                {"task_id": n, "description": n, "start_time": 1_800_000_000_000} for n in names]}

        def says(text):
            return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
        seen, real, find = [], b.run_cli, b.find_cli

        def cli(cmd, prompt, cwd, holder, on_event=None, keep_open=False, env=None):
            holder["close"] = lambda: None
            for ev in (says("a"), task("Long count"), says("started"), {"type": "result", "result": "started"}, task(),
                       says("finished"), task("Next"), {"type": "result", "result": "finished", "session_id": "s"}):
                on_event(ev)
                now = b.worker_for(w.pid).working()[0]
                seen.append(([j["name"] for j in now["background"]], now["waits"]))
            seen.append(now["background"][0]["started"])
            return 0, json.dumps({"type": "result", "result": "finished", "session_id": "s"}), ""
        b.run_cli, b.find_cli = cli, lambda n: n
        try:
            w = self.project("claude")
            self.say(w, "claude", "x")
            p = self.wait(w)
            self.assertEqual([m["text"] for m in p["messages"]], ["x", "started", "finished"])  # seen before the job is done
        finally:
            b.run_cli, b.find_cli = real, find
        self.assertEqual(seen, [([], False), (["Long count"], False), (["Long count"], False), (["Long count"], True),
                                ([], False), ([], False), (["Next"], False), (["Next"], True), 1_800_000_000])
        self.assertEqual(w.working(), [])
        lane = w.lane("claude")
        lane.show_background([], True)
        self.assertFalse(lane.background["waits"])

    def run_fake(self, reply):
        """A program that answers like Claude and leaves a server running, which would keep it waiting."""
        fake = self.dir / "fake.py"
        fake.write_text(f"""
import json, subprocess, sys
asked = json.loads(sys.stdin.readline())
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(40)"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
open("pid", "w").write(str(p.pid))
for ev in ({{"type": "user", "isReplay": True, "uuid": asked["uuid"]}},
           {{"type": "system", "subtype": "background_tasks_changed", "tasks": [{{"description": "The server"}}]}},
           {{"type": "result", "result": {reply!r}, "session_id": "s"}}):
    print(json.dumps(ev), flush=True)
p.wait()
""", encoding="utf-8")
        if sys.platform == "win32":
            cli = self.dir / "claude.cmd"
            cli.write_text(f'@"{sys.executable}" "{fake}"\n')
        else:
            cli = self.dir / "claude"
            cli.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}"\n')
            cli.chmod(0o755)
        find, b.find_cli = b.find_cli, lambda n: str(cli)
        try:
            w = self.project("claude")
            start = time.time()
            self.say(w, "claude", "x")
            p = self.wait(w)
        finally:
            b.find_cli = find
        pid = int((Path(p["path"]) / "pid").read_text())
        if sys.platform == "win32":
            alive = str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        else:
            alive = subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0
        if alive:
            os.kill(pid, signal.SIGTERM)
        return p["messages"][1:], alive, time.time() - start

    def test_a_server_does_not_hold_up_the_answer(self):
        for reply in ("Ready.\n[DONE]", "Ready.\n[KEEP RUNNING]"):
            messages, alive, took = self.run_fake(reply)
            self.assertEqual([m["kind"] for m in messages], ["info", "message"], messages)
            self.assertIn("The server", messages[0]["text"])
            self.assertTrue(messages[1]["text"].startswith("Ready."))
            self.assertNotIn("KEEP", messages[1]["text"])
            self.assertTrue(alive, "the server must stay on")
            self.assertLess(took, 20)

    def relay_while_waiting(self, last):
        """Claude hands over while a server runs. Returns what Codex got, what reached Claude, and the messages."""
        real, find, over, got, live = b.run_cli, b.find_cli, b.JOBS_OVER, [], []
        closed = threading.Event()

        def task(*names):
            return {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"description": n} for n in names]}

        def cli(cmd, prompt, cwd, holder, on_event=None, keep_open=False, env=None):
            first = json.loads(prompt)["uuid"]
            wrote = threading.Event()

            def write(text):
                live.append(json.loads(text))
                wrote.set()
                return True
            holder.update(close=closed.set, write=write)
            handover = {"type": "result", "result": "Ready.\n[TO CODEX] Please test it.", "session_id": "s"}
            for ev in ({"type": "user", "isReplay": True, "uuid": first}, task("The server"), handover):
                on_event(ev)
            end = handover
            if last:  # Codex's reply reaches it although the server still runs
                self.assertTrue(wrote.wait(10))
                self.assertFalse(b.worker_for(w.pid).lane("claude").background["waits"])
                on_event({"type": "user", "isReplay": True, "uuid": live[0]["uuid"]})
                end = {"type": "result", "result": last, "session_id": "s"}
                on_event(end)
            else:  # the job ends and Claude has nothing to add
                on_event(task())
            self.assertTrue(closed.wait(10))
            return 0, json.dumps(end), ""

        def codex(project, prompt, holder, progress=None, agent="codex"):
            got.append(prompt)
            return "It works." if last else "It works.\n[ANSWER]"
        ask, b.ask_codex = b.ask_codex, codex
        b.run_cli, b.find_cli, b.JOBS_OVER = cli, lambda n: n, 0.3
        try:
            w = self.project("claude", "codex")
            self.say(w, "claude", "x", relay=True)
            p = self.wait(w)
        finally:
            b.run_cli, b.find_cli, b.JOBS_OVER, b.ask_codex = real, find, over, ask
        return got, live, p["messages"][1:]

    def test_a_handover_does_not_wait_for_a_server(self):
        got, live, messages = self.relay_while_waiting("All done.\n[ANSWER]")
        self.assertEqual(len(got), 1)
        self.assertIn("Please test it.", got[0])
        self.assertIn("It works.", live[0]["message"]["content"][0]["text"])
        self.assertEqual([(m["from"], m["to"]) for m in messages],
                         [("claude", "codex"), ("codex", "claude"), ("bridge", "user"), ("claude", "user")], messages)
        self.assertIn("The server", messages[2]["text"])

    def test_a_handover_is_passed_on_once(self):
        got, live, messages = self.relay_while_waiting(None)
        self.assertEqual(len(got), 1)
        self.assertEqual([(m["from"], m["to"]) for m in messages], [("claude", "codex"), ("codex", "user")], messages)

    def test_what_ends_the_work(self):
        for text, ends in (("a\n[DONE]", True), ("a [ANSWER]\n", True), ("a\n[ASK USER] Which?", True),
                           ("a\n[KEEP RUNNING]\n[WAITING]", True), ("I'll report the result.", False), ("a\n[WAITING]", False)):
            self.assertEqual(b.finished_reply(text), ends, text)


class Settings(Base):
    def test_key_is_kept_apart_and_bound_to_its_address(self):
        a = add("M", key="sk-secret-123")
        self.assertEqual(b.KEYS.get(a, URL), "sk-secret-123")
        self.assertNotIn("sk-secret", b.CONFIG_FILE.read_text() + json.dumps(b.public_ais()))
        if sys.platform == "win32":
            import base64
            self.assertNotIn(b"sk-secret", base64.b64decode(json.loads(b.KEYS.file.read_text())[a]["key"]))
        b.change_ais({"action": "models", "id": a, "kind": "llm", "service": "custom", "url": URL})
        self.assertEqual(SEEN[-1][1]["Authorization"], "Bearer sk-secret-123")
        other = URL.replace("127.0.0.1", "localhost")
        b.change_ais({"action": "models", "id": a, "kind": "llm", "service": "custom", "url": other})
        self.assertNotIn("Authorization", SEEN[-1][1])
        add("M", id=a)  # saving without typing the key again keeps it
        self.assertEqual(b.KEYS.get(a, URL), "sk-secret-123")
        add("M", id=a, url=other)
        self.assertIsNone(b.KEYS.get(a, URL) or b.KEYS.get(a, other))
        b.change_ais({"action": "remove", "id": a})
        self.assertNotIn(a, b.AGENTS)
        self.assertEqual(b.name_of(a), "M")

    def test_a_server_left_running_does_not_hide_the_end(self):
        """Codex ends, but the server it started still holds its output open."""
        code = ("import subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])\n"
                "print('{\"pid\": %d}' % p.pid)\n"
                "print('{\"last\": 1}')\n"
                "print('a warning', file=sys.stderr)\n")
        seen, start = [], time.time()
        try:
            status, out, err = b.run_cli([sys.executable, "-c", code], "", tempfile.gettempdir(), {}, seen.append)
            self.assertLess(time.time() - start, 15)
            self.assertEqual((status, seen[-1], err.strip()), (0, {"last": 1}, "a warning"))
            self.assertIn('"last"', out)
        finally:
            if seen:
                os.kill(seen[0]["pid"], signal.SIGTERM)

    def test_refuses_bad_input(self):
        add("Taken")
        for bad in ({"name": "taken"}, {"name": "Claude"}, {"name": "<b>"}, {"name": ""}, {"url": "http://example.com/v1"},
                    {"url": "file:///etc/passwd"}, {"model": ""}, {"access": "root"}, {"key": "a\nb"}, {"context": 5}):
            with self.assertRaises(ValueError, msg=str(bad)):
                add(**{"name": "New", **bad})
        for ok in ("http://192.168.1.5:8000/v1", "https://example.com/v1", "http://100.100.1.1/v1", "http://mybox:1234"):
            llm.check_url(ok)


if __name__ == "__main__":
    unittest.main()
