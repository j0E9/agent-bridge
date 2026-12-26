"""Finding ideas in steps, and the relay changes that came with it. The AIs are stand-ins: no network, no real models.
Run: python tests/test_research.py"""
import http.client
import json
import os
import re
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
import research  # noqa: E402

KEYS = [s["key"] for s in research.STEPS]
SERVER = ThreadingHTTPServer(("127.0.0.1", 0), b.Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()


def post(pid, action, **data):
    c = http.client.HTTPConnection("127.0.0.1", SERVER.server_address[1], timeout=20)
    c.request("POST", f"/api/projects/{pid}/{action}", json.dumps(data))
    r = c.getresponse()
    out = r.status, json.loads(r.read())
    c.close()
    return out


def get(pid):
    c = http.client.HTTPConnection("127.0.0.1", SERVER.server_address[1], timeout=20)
    c.request("GET", f"/api/projects/{pid}")
    out = json.loads(c.getresponse().read())
    c.close()
    return out


class Team(unittest.TestCase):
    """self.act[agent](step, work, prompt, holder) plays an agent; the default writes a good file."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.log, self.act, self.gate = [], {}, {}
        self.lock = threading.Lock()
        p = mock.patch.object(b, "run_agent", self.play)
        p.start()
        self.addCleanup(p.stop)

    def project(self, team=("claude", "codex"), **more):
        p = {"id": os.urandom(4).hex(), "name": "t", "path": str(self.dir), "messages": [], "team": list(team),
             "sessions": {"claude": "old-claude", "codex": "old-codex"}, "seen": {"claude": 0, "codex": 0}, **more}
        b.write_project(p)
        return p["id"]

    def play(self, agent, project, system, message, holder, progress, mode):
        m = re.search(r"This is step (\d) of", system)
        step = KEYS[int(m[1]) - 1] if m else None
        work = Path(project["path"])
        seen = {str(f.relative_to(work)).replace("\\", "/"): f.read_text(encoding="utf-8") for f in work.rglob("*.md")}
        with self.lock:
            self.log.append({"agent": agent, "step": step, "system": system, "message": message, "files": seen, "work": work,
                             "session": project["sessions"].get(agent), "when": time.time()})
        project["sessions"][agent] = f"{agent}-new"
        gate = self.gate.get((agent, step))
        while gate and not gate.is_set() and not holder.get("stopped"):
            time.sleep(0.01)
        if holder.get("stopped"):
            raise RuntimeError("killed")
        return (self.act.get(agent) or self.good)(step, work, message, holder, agent)

    def good(self, step, work, message, holder, agent):
        text = {"discovery": f"SECRET-{agent} found many problems worth solving.",
                "evidence": f"EVIDENCE-{agent} braille displays cost too much https://example.com/{agent}",
                "review": f"REVIEW-{agent} the price claim is weak, look at rentals too.",
                "shortlist": "## O1: Cheap braille\nText https://example.com\n## **O2** - Farm | sensors\nText",
                "challenge": "VERDICT O1: SUPPORTED | real need | https://example.com/a\n**VERDICT O2: UNVERIFIED** | no numbers yet |",
                "final-report": "# Answer\nO1 is worth a first test, O2 needs evidence."}[step]
        (work / f"{step}.md").write_text(text, encoding="utf-8")
        return f"{agent} did {step}"

    def wait(self, pid, status, seconds=15):
        end = time.time() + seconds
        while time.time() < end:
            p = get(pid)
            if p["research"] and p["research"]["status"] == status and p["status"] == "idle":
                return p
            time.sleep(0.02)
        self.fail(f"{get(pid)['research']} {get(pid)['messages'][-2:]}")

    def until(self, fn, seconds=10):
        end = time.time() + seconds
        while not fn() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(fn())

    def turns(self, step, agent=None):
        return [x for x in list(self.log) if x["step"] == step and agent in (None, x["agent"])]

    def explore(self, text="Find me a startup idea", to="team", **more):
        pid = self.project(**more)
        self.assertEqual(post(pid, "send", to=to, text=text, mode="explore"), (200, {"ok": True}))
        return pid


class Steps(Team):
    def test_the_whole_search(self):
        request = "Find a startup idea. " + "Every detail counts. " * 500 + "THE-END"
        pid = self.explore(request)
        p = self.wait(pid, "done")
        # Everyone gets the full request, a different angle and a fresh session in a folder of its own.
        first = self.turns("discovery")
        self.assertEqual({x["agent"] for x in first}, {"claude", "codex"})
        self.assertTrue(all(request in x["message"] and x["session"] is None for x in first))
        self.assertNotEqual(first[0]["system"], first[1]["system"])
        self.assertIn("market side", next(x for x in first if x["agent"] == "claude")["system"])
        self.assertEqual(len({x["work"] for x in first}), 2)
        self.assertNotIn(str(first[0]["work"]), first[1]["system"])
        # Nobody sees a teammate's result before the step after it.
        for x in self.log:
            other = "codex" if x["agent"] == "claude" else "claude"
            shown = x["system"] + x["message"] + "".join(x["files"].values())
            self.assertNotIn(f"SECRET-{other}", shown)
            self.assertEqual(f"EVIDENCE-{other}" in shown, KEYS.index(x["step"]) >= 2, x["step"])
        self.assertEqual([len(self.turns(k)) for k in KEYS], [2, 2, 2, 1, 2, 1])
        lead = self.turns("shortlist")[0]
        self.assertTrue({"team/2-evidence-codex.md", "team/3-review-claude.md", "team/3-review-codex.md"} <= set(lead["files"]))
        self.assertTrue(all("team/4-shortlist-claude.md" in x["files"] for x in self.turns("challenge")))
        self.assertIn("team/verdicts.md", self.turns("final-report")[0]["files"])
        # The next step starts after the last one has finished the step before.
        for a, z in zip(KEYS, KEYS[1:]):
            self.assertLess(max(x["when"] for x in self.turns(a)), min(x["when"] for x in self.turns(z)))
        # All results are kept, and the answer is marked as final.
        folder = self.dir / p["research"]["folder"]
        self.assertEqual(sorted(f.name for f in folder.iterdir()), [
            "1-discovery-claude.md", "1-discovery-codex.md", "2-evidence-claude.md", "2-evidence-codex.md", "3-review-claude.md",
            "3-review-codex.md", "4-shortlist-claude.md", "5-challenge-claude.md", "5-challenge-codex.md", "final-report.md"])
        finals = [m for m in p["messages"] if m.get("final")]
        self.assertEqual([(m["from"], m["to"]) for m in finals], [("claude", "user")])
        self.assertIn("final-report.md", finals[0]["text"])
        self.assertEqual(finals[0]["made"][0]["name"], "final-report.md")
        # The agents' own sessions stay as they were, and the mode is ready for questions about the result.
        self.assertEqual((p["sessions"], p["mode"]), ({"claude": "old-claude", "codex": "old-codex"}, "research"))

    def test_nobody_moves_on_before_everyone_is_ready(self):
        for key in ("discovery", "challenge"):
            self.gate["codex", key] = threading.Event()
        pid = self.explore()
        self.until(lambda: get(pid)["research"]["done"] == ["claude"])
        time.sleep(0.2)
        self.assertEqual(self.turns("evidence"), [])
        self.assertFalse(list((self.dir / get(pid)["research"]["folder"]).iterdir()))  # Codex could read it there
        self.gate["codex", "discovery"].set()
        self.until(lambda: get(pid)["research"]["step"] == 4 and get(pid)["research"]["done"] == ["claude"])
        self.assertEqual(self.turns("final-report"), [])
        self.assertFalse([m for m in get(pid)["messages"] if m.get("final")])
        self.gate["codex", "challenge"].set()
        self.wait(pid, "done")

    def test_disagreement_and_missing_evidence_stay_visible(self):
        def codex(step, work, message, holder, agent):
            reply = self.good(step, work, message, holder, agent)
            if step == "challenge":
                (work / "challenge.md").write_text("- VERDICT O1: REJECTED | it is sold already | https://example.com/shop\n"
                                                   "VERDICT O2: REJECTED | I found nothing about it")
            return reply
        self.act["codex"] = codex
        p = self.wait(self.explore(), "done")
        report = (self.dir / p["research"]["folder"] / "final-report.md").read_text(encoding="utf-8")
        o1, o2 = [x for x in report.splitlines() if x.startswith("| **O")]
        self.assertIn("DISPUTED | SUPPORTED: real need", o1)
        self.assertIn("REJECTED: it is sold already", o1)
        self.assertIn("**O2: Farm / sensors** | UNVERIFIED | UNVERIFIED", o2)
        self.assertIn("gave no source", o2)
        self.assertNotIn("REJECTED", o2)

    def test_nothing_found_is_allowed(self):
        def none(step, work, message, holder, agent):
            reply = self.good(step, work, message, holder, agent)
            if step == "shortlist":
                (work / "shortlist.md").write_text("Nothing in this field is strong enough to go on with, sorry about that.")
            return reply
        self.act["claude"] = none
        p = self.wait(self.explore(), "done")
        self.assertEqual(len(self.turns("shortlist")), 2)  # asked once more, then accepted
        self.assertTrue([m for m in p["messages"] if m.get("final")])

    def test_stop_and_continue(self):
        self.gate["codex", "evidence"] = threading.Event()
        pid = self.explore()
        self.until(lambda: get(pid)["research"]["step"] == 1 and get(pid)["research"]["done"] == ["claude"])
        self.assertEqual(post(pid, "stop")[0], 200)
        p = self.wait(pid, "stopped")
        self.assertEqual((p["research"]["step"], p["research"]["done"]), (1, ["claude"]))
        self.gate.clear()
        self.assertEqual(post(pid, "continue")[0], 200)
        self.wait(pid, "done")
        self.assertEqual((len(self.turns("evidence", "claude")), len(self.turns("evidence", "codex"))), (1, 2))
        again = self.turns("evidence", "codex")[1]
        self.assertIn("interrupted", again["message"])
        self.assertEqual(again["session"], "codex-new")
        self.assertEqual(post(pid, "continue")[0], 400)

    def test_an_error_pauses_and_keeps_the_rest(self):
        fail = [True]

        def codex(step, *more):
            if step == "review" and fail:
                self.until(lambda: get(pid)["research"]["done"] == ["claude"])  # else Claude may not even have started
                fail.clear()
                raise RuntimeError("usage limit reached")
            return self.good(step, *more)
        self.act["codex"] = codex
        pid = self.explore()
        p = self.wait(pid, "stopped")
        self.assertEqual((p["research"]["step"], p["research"]["done"]), (2, ["claude"]))
        self.assertIn("usage limit", next(m["text"] for m in p["messages"] if m["kind"] == "error"))
        b.WORKERS.pop(pid)  # as after closing and opening the app
        self.assertEqual(post(pid, "send", to="team", text="Continue.", mode="research")[0], 200)
        self.wait(pid, "done")
        self.assertEqual(len(self.turns("review", "claude")), 1)

    def test_closing_the_app_in_the_middle(self):
        self.gate["claude", "discovery"] = self.gate["codex", "discovery"] = threading.Event()
        pid = self.explore()
        self.until(lambda: len(self.log) == 2)
        old = b.WORKERS.pop(pid)
        self.assertEqual(get(pid)["research"]["status"], "stopped")
        self.gate["claude", "discovery"].set()
        self.until(lambda: old.status == "idle")

    def test_a_missing_file(self):
        self.act["codex"] = lambda step, work, message, holder, agent: (
            "word " * 200 if step == "discovery" else self.good(step, work, message, holder, agent) if "isn't in your folder" in message else "Done!")
        pid = self.explore()
        p = self.wait(pid, "done")
        self.assertTrue((self.dir / p["research"]["folder"] / "1-discovery-codex.md").read_text().startswith("word"))
        self.assertEqual(len(self.turns("evidence", "codex")), 2)
        self.act["codex"] = lambda *a: "Done!"
        p = self.wait(self.explore(), "stopped")
        self.assertIn("didn't deliver", [m for m in p["messages"] if m["kind"] == "error"][0]["text"])

    def test_the_user_adds_something(self):
        self.gate["claude", "discovery"], got = threading.Event(), []

        def claude(step, work, message, holder, agent):
            if step == "final-report" and "LAST-WORD" not in message:
                holder["steer"] = None
                self.assertEqual(post(pid, "send", to="team", text="LAST-WORD")[1]["delivery"], {"claude": "queued"})
            return self.good(step, work, message, holder, agent)
        self.act["claude"] = claude
        pid = self.explore()
        self.until(lambda: get(pid)["research"]["done"] == ["codex"])
        b.WORKERS[pid].lanes["claude"].job["holder"]["steer"] = lambda text, job: got.append(text) or True
        self.assertEqual(post(pid, "send", to="codex", text="Only in India", mode="build")[1]["delivery"], {"claude": "live"})
        self.gate["claude", "discovery"].set()
        self.wait(pid, "done")
        self.assertIn("Only in India", got[0])
        self.assertTrue(all("Only in India" in x["message"] for x in self.turns("evidence")))
        self.assertIn("LAST-WORD", self.turns("final-report")[-1]["message"])

    def test_who_can_start(self):
        pid = self.project()
        code, said = post(pid, "send", to="claude", text="x", mode="explore")
        self.assertEqual((code, "at least two" in said["error"]), (400, True))
        self.assertEqual(get(pid)["messages"], [])
        self.gate["claude", None] = threading.Event()
        post(pid, "send", to="claude", text="x", mode="build")
        self.until(lambda: self.log)
        self.assertEqual(post(pid, "send", to="team", text="x", mode="explore")[0], 400)
        self.gate["claude", None].set()
        self.until(lambda: get(pid)["status"] == "idle")

    def test_afterwards_they_know_the_result(self):
        self.act["claude"] = self.act["codex"] = lambda step, *a: self.good(step, *a) if step else "ok"
        pid = self.explore("Find me a startup idea")
        self.wait(pid, "done")
        for a in ("claude", "codex"):
            post(pid, "send", to=a, text="tell me more about O1", mode="research", relay=False)
            self.until(lambda: get(pid)["status"] == "idle" and self.turns(None, a))
            said = self.turns(None, a)[-1]["message"]
            self.assertIn("Find me a startup idea", said)
            self.assertIn("claude did final-report", said)
            self.assertNotIn("did discovery", said)

    def test_deleting_the_project(self):
        pid = self.explore()
        self.wait(pid, "done")
        self.assertTrue(self.log[0]["work"].exists())
        self.assertNotIn("research_dirs", get(pid))
        post(pid, "delete")
        self.assertFalse(self.log[0]["work"].exists())
        self.assertTrue((self.dir / "research").exists())  # the results are the user's


class Parts(unittest.TestCase):
    def test_angles(self):
        got = research.angles({"x": "llm", "codex": "codex", "c2": "codex", "claude": "claude", "y": "llm", "z": "llm"})
        self.assertIn("technical", got["codex"])
        self.assertIn("market", got["claude"])
        self.assertEqual(len({got[k] for k in ("x", "codex", "c2", "claude", "y")}), 5)

    def test_reads_verdicts(self):
        self.assertEqual(research.opportunities("# Top\n## O1: A thing\n### **O2** — B\ntext O3: no"), {"O1": "A thing", "O2": "B"})
        got = research.judge("> **VERDICT O1:** rejected | sold | https://a.b\nVERDICT O2: REJECTED | nothing found\nverdict o3 - Supported")
        self.assertEqual({k: v[0] for k, v in got.items()}, {"O1": "REJECTED", "O2": "UNVERIFIED", "O3": "SUPPORTED"})
        table = research.verdict_table({"O1": "A"}, {"X": got, "Y": {}})
        self.assertIn("| DISPUTED |", table)


class Relay(Team):
    """What changed for Build, Research and Discuss."""

    def relay(self, claude, codex, mode="build", to="team", text="go", pid=None):
        left = {"claude": list(claude), "codex": list(codex)}

        def act(step, work, message, holder, agent):
            a = left[agent].pop(0)
            return a(holder) if callable(a) else a
        self.act = {"claude": act, "codex": act}
        pid = pid or self.project()
        post(pid, "send", to=to, text=text, mode=mode, relay=True, max_hops=9)
        self.until(lambda: self.log and get(pid)["status"] == "idle")
        time.sleep(0.1)
        return get(pid)

    def test_a_teammate_gets_the_whole_request(self):
        text = "Build it. " + "One more detail. " * 600 + "DON'T-PUSH"
        self.relay(["done my part, now you", "ok"], ["good [DONE]"], text=text)
        self.assertIn("DON'T-PUSH", self.turns(None, "codex")[0]["message"])

    def test_waiting_doesnt_disturb_a_teammate(self):
        ready = threading.Event()

        def codex(holder):
            ready.wait(10)
            return "all built [DONE]"
        threading.Timer(0.6, ready.set).start()
        p = self.relay(["Codex is still building.\n[WAITING]", "checked [DONE]"], [codex], to="all")
        self.assertEqual([(m["from"], m["to"], m["text"]) for m in p["messages"][1:]], [
            ("claude", "user", "Codex is still building."), ("codex", "claude", "all built [DONE]"), ("claude", "user", "checked [DONE]")])
        self.assertEqual([m["text"] for m in p["messages"] if m.get("final")], ["checked [DONE]"])
        # Real news still reaches the teammate at work, once.
        ready.clear()
        threading.Timer(0.6, ready.set).start()
        p = self.relay(["[TO CODEX] I fixed the rounding.\n[WAITING]", "checked [DONE]"], [codex, "fine [DONE]"], to="all")
        self.assertEqual([(m["from"], m["to"], m["kind"]) for m in p["messages"] if "rounding" in m["text"]], [("claude", "codex", "note")])
        self.assertTrue(any("I fixed the rounding" in x["message"] for x in self.turns(None, "codex")))
        # Nobody else is at work: then the teammate has to hear it, or both would wait forever.
        p = self.relay(["your turn [WAITING]", "fine [DONE]"], ["did it [DONE]"])
        self.assertEqual([(m["from"], m["to"]) for m in p["messages"][1:]], [("claude", "codex"), ("codex", "claude"), ("claude", "user")])

    def test_reminds_the_first_one_to_share(self):
        def alone(note):
            def act(holder):
                holder["steer"] = lambda text, job: "[From Agent Bridge]" in text and got.append(text) or True
                if note:
                    holder["notes"]("[TO CODEX] take the tests")
                time.sleep(0.5)
                return "done [DONE]"
            return act
        with mock.patch.object(b, "HAND_OVER_AFTER", 0.2):
            for note, mode, want in ((False, "build", 1), (True, "build", 0), (False, "discuss", 0)):
                got = []
                self.relay([alone(note), "ok [DONE]"], ["ok [DONE]", "ok [DONE]"], mode=mode)
                self.assertEqual(len(got), want, (note, mode))
                self.assertTrue(all("[TO CODEX]" in x and "Codex has nothing to do" in x for x in got))

    def test_tries_again_after_a_lost_connection(self):
        def broken(holder):
            raise RuntimeError("API Error: Can't reach the API server (ENOTFOUND)")
        with mock.patch.object(b, "TRY_AGAIN", (0, 0)):
            p = self.relay([broken, broken, "back [DONE]"], ["ok [DONE]"])
            self.assertEqual(p["messages"][-1]["text"], "ok [DONE]")
            self.assertEqual(sum("Trying again" in m["text"] for m in p["messages"]), 2)
            last = self.turns(None, "claude")[-1]
            self.assertEqual((last["message"].count("The connection was lost"), last["session"]), (1, "claude-new"))
            self.log.clear()
            p = self.relay([broken] * 3, [])
            self.assertEqual((len(self.log), p["messages"][-1]["kind"]), (3, "error"))

            def limit(holder):
                raise RuntimeError("You've reached your usage limit")
            self.log.clear()
            self.relay([limit], [])
            self.assertEqual(len(self.log), 1)
        with mock.patch.object(b, "TRY_AGAIN", (30,)):  # Stop also ends the waiting
            pid = self.project()
            self.act["claude"] = lambda step, work, message, holder, agent: broken(holder)
            post(pid, "send", to="claude", text="x", mode="build")
            self.until(lambda: any("Trying again" in m["text"] for m in get(pid)["messages"]))
            post(pid, "stop")
            self.until(lambda: get(pid)["status"] == "idle", 3)

    def test_rules_reach_them(self):
        self.relay(["ok [DONE]"], ["ok [DONE]"])
        said = self.log[0]["system"]
        for part in ("holds for the task it was given with", "point by point", "git worktree", "start the real program", "[WAITING]"):
            self.assertIn(part, said)


if __name__ == "__main__":
    unittest.main()
