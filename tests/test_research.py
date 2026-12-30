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
        self.assertEqual((p["sessions"], p["mode"]), ({"claude": "old-claude", "codex": "old-codex"}, "auto"))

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

    def relay(self, claude, codex, mode="build", to="team", text="go", pid=None, limit=9):
        left = {"claude": list(claude), "codex": list(codex)}

        def act(step, work, message, holder, agent):
            a = left[agent].pop(0)
            return a(holder) if callable(a) else a
        self.act = {"claude": act, "codex": act}
        pid = pid or self.project()
        post(pid, "send", to=to, text=text, mode=mode, relay=True, max_hops=limit)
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
            p = self.relay([broken] * 3, [], to=["claude"])
            self.assertEqual((len(self.log), p["messages"][-1]["kind"]), (3, "error"))

            def limit(holder):
                raise RuntimeError("You've reached your usage limit")
            self.log.clear()
            self.relay([limit], [], to=["claude"])
            self.assertEqual(len(self.log), 1)
        with mock.patch.object(b, "TRY_AGAIN", (30,)):  # Stop also ends the waiting
            pid = self.project()
            self.act["claude"] = lambda step, work, message, holder, agent: broken(holder)
            post(pid, "send", to="claude", text="x", mode="build")
            self.until(lambda: any("Trying again" in m["text"] for m in get(pid)["messages"]))
            post(pid, "stop")
            self.until(lambda: get(pid)["status"] == "idle", 3)

    def test_goes_on_without_the_user(self):
        chat = [f"part {i}" for i in range(9)]
        with mock.patch.dict(b.ROUND, build=4), mock.patch.object(b, "ROUNDS", 2):
            # No limit: after a round the app has them check what is missing, and they go on.
            p = self.relay([*chat[:4], "all done [DONE]"], [*chat[:4], "right [DONE]"], limit=None)
            self.assertEqual([m["from"] for m in p["messages"] if m["kind"] == "info"], [])
            self.assertEqual(sum("exchanged many messages" in x["message"] for x in self.log), 2)
            self.assertFalse(any("exchanged many messages" in m["text"] for m in p["messages"]))
            self.assertEqual([m["text"] for m in p["messages"] if m.get("final")], ["right [DONE]"])
            # They never finish: it ends with a report, not with a question.
            self.log.clear()
            p = self.relay(["talk"] * 7 + ["Here is what works."], ["talk"] * 6, limit="")
            self.assertIn("this is the last turn", self.log[-1]["message"])
        self.assertEqual((len(self.log), p["messages"][-1]["text"], p["messages"][-1].get("final")), (14, "Here is what works.", True))
        self.log.clear()
        p = self.relay(["one", "three", "report"], ["two"], limit=2)  # the user's own limit still counts
        self.assertEqual((len(self.log), p["messages"][-1]["text"]), (4, "report"))
        self.log.clear()
        p = self.relay(["just me"], [], limit=0)
        self.assertEqual((len(self.log), p["messages"][-1]["text"]), (1, "just me"))

    def test_a_teammate_takes_over(self):
        def limit(holder):
            raise RuntimeError("You've reached your usage limit")
        p = self.relay(["Part one is ready, now you.", "I finished it. [DONE]"], [limit], text="Build the shop")
        last = self.log[-1]
        self.assertEqual(last["agent"], "claude")
        self.assertIn("Codex can't go on right now", last["message"])
        self.assertIn("Part one is ready", last["message"])
        self.assertEqual([m["kind"] for m in p["messages"][-3:]], ["error", "info", "message"])
        self.assertTrue(p["messages"][-1]["final"])
        # Nobody left: it stops. With the user's next message everyone may try again.
        self.log.clear()
        p = self.relay([limit], [limit])
        self.assertEqual((len(self.log), p["messages"][-1]["kind"]), (2, "error"))
        self.assertFalse(any("takes over" in m["text"] for m in p["messages"][-1:]))
        self.log.clear()
        self.relay(["your turn", "ok [DONE]"], ["did it [DONE]"], pid=p["id"])
        self.assertEqual([x["agent"] for x in self.log], ["claude", "codex", "claude"])

    def tired(self, until):
        """An agent whose limit is used up until then."""
        def act(holder):
            raise RuntimeError("Codex: Your workspace is out of credits.")
        p = mock.patch.object(b.SETUP, "used_up", lambda account, text: ("5 hours", until) if "credits" in text else None)
        p.start()
        self.addCleanup(p.stop)

        def clean():
            b.RESTING.clear()
            b.KEPT.clear()
            for x in b.list_projects():
                b.update_project(x["id"], lambda p: p.pop("resting", None))
        self.addCleanup(clean)
        return act

    def test_a_used_up_limit_rests_and_comes_back(self):
        tired = self.tired(time.time() + 3600)
        p = self.relay(["Part one, now you.", "I finished it. [DONE]"], [tired], text="Build the shop")
        said = [m["text"] for m in p["messages"] if m["from"] == "bridge"]
        self.assertEqual(len(said), 1)
        self.assertRegex(said[0], r"^Codex is resting until .*\d:\d\d [AP]M\. Its usage limit \(5 hours\) is used up\. Claude takes over")
        self.assertTrue(p["messages"][-1]["final"])
        self.assertEqual((list(p["resting"]), p["resting"]["codex"]["waits"]), (["codex"], False))
        # Nobody waits for it: not in this project, and not in another one.
        for to in ("team", "all"):
            self.log.clear()
            p2 = self.relay(["alone"], [], to=to)
            self.assertEqual([x["agent"] for x in self.log], ["claude"], to)
        b.wake_rested()
        self.assertIn("codex", get(p["id"])["resting"])  # too early
        b.RESTING["codex"]["until"] = time.time() - 60
        b.wake_rested()
        p = get(p["id"])
        self.assertEqual((p["messages"][-1]["text"], p["resting"]), ("Codex is back.", {}))
        self.assertEqual(p["messages"][-1]["from"], "bridge")
        self.assertNotEqual(get(p2["id"])["messages"][-1]["text"], "Codex is back.")  # it wasn't missed there

    def test_the_work_waits_for_a_resting_ai(self):
        tired = self.tired(time.time() + 3600)
        p = self.relay([], [tired], to=["codex"], text="Draw the logo")
        self.assertIn("It goes on by itself then.", p["messages"][-1]["text"])
        self.assertTrue(p["resting"]["codex"]["waits"])
        self.assertNotIn("Draw the logo", json.dumps(p["resting"]))
        # The app is closed and opened again, and the time is over.
        b.WORKERS.pop(p["id"])
        b.RESTING.clear()
        b.KEPT.clear()
        with mock.patch.object(b.threading, "Thread"):
            b.watch_resting()
        self.assertTrue(b.resting("codex"))
        self.log.clear()
        self.act["codex"] = lambda *a: "Drawn. [DONE]"
        b.RESTING["codex"]["until"] = 1
        b.wake_rested()
        self.until(lambda: get(p["id"])["messages"][-1]["text"] == "Drawn. [DONE]" and get(p["id"])["status"] == "idle")
        self.assertEqual(len(self.log), 1)
        self.assertIn("Draw the logo", self.log[0]["message"])
        self.assertIn("waited until you could work again", self.log[0]["message"])
        b.wake_rested()
        self.assertEqual(len(self.log), 1)
        # Stop: it doesn't come back to this work.
        p = self.relay([], [tired], to=["codex"], text="Draw another")
        post(p["id"], "stop")
        self.assertFalse(get(p["id"])["resting"]["codex"]["waits"])
        self.log.clear()
        b.RESTING["codex"]["until"] = 1
        b.wake_rested()
        time.sleep(0.2)
        self.assertEqual(self.log, [])

    def test_both_rest(self):
        for first, other in (("codex", "claude"), ("claude", "codex")):  # Claude's limit is used up first, then Codex's
            times = {first: time.time() + 3600, other: time.time() + 7200}
            tired = self.tired(0)
            with mock.patch.object(b.SETUP, "used_up", lambda account, text: ("5 hours", times[account])):
                p = self.relay([tired], [tired], text="Build the shop")
            self.assertIn("It goes on by itself then." if first == "codex" else "Claude goes on by itself at", p["messages"][-1]["text"])
            self.assertEqual({a: r["waits"] for a, r in p["resting"].items()}, {first: True, other: False})
            self.log.clear()
            self.act[first] = lambda *a: "Built. [DONE]"
            b.RESTING[first]["until"] = 1
            b.wake_rested()
            self.until(lambda: self.log and get(p["id"])["status"] == "idle")
            self.assertEqual([x["agent"] for x in self.log], [first])
            self.assertIn("Build the shop", self.log[0]["message"])
            self.log.clear()
            b.RESTING.clear()
            b.KEPT.clear()

    def test_who_is_back_early_checks_the_result(self):
        tired = self.tired(time.time() + 3600)

        def claude(holder):
            b.RESTING["codex"]["until"] = 1  # while Claude finishes the work
            return "All built."
        p = self.relay(["Now you.", claude], [tired, "I tested it. [DONE]"])
        self.assertEqual([x["agent"] for x in self.log], ["claude", "codex", "claude", "codex"])
        self.assertEqual(p["messages"][-1]["text"], "I tested it. [DONE]")
        # Asked directly it tries, and if it works again it isn't resting any more.
        b.RESTING["codex"].update(until=time.time() + 3600, since=time.time())
        time.sleep(0.05)
        p = self.relay([], ["Here I am. [DONE]"], to=["codex"])
        self.assertEqual((p["messages"][-1]["text"], p["resting"]), ("Here I am. [DONE]", {}))

    def test_a_search_goes_on_after_the_rest(self):
        tired, state = self.tired(time.time() + 3600), {"tired": True}

        def codex(step, work, message, holder, agent):
            return tired(holder) if state["tired"] else self.good(step, work, message, holder, agent)
        self.act["codex"] = codex
        pid = self.project()
        post(pid, "send", to="team", text="Find an idea", mode="explore")
        self.until(lambda: self.log and get(pid)["status"] == "idle")
        self.assertTrue(get(pid)["resting"]["codex"]["waits"])
        state["tired"] = False
        b.RESTING["codex"]["until"] = 1
        b.wake_rested()
        self.until(lambda: get(pid)["research"]["status"] == "done", 20)

    def test_the_team_decides(self):
        pid = self.project()
        p = self.relay(["It is blue.\n[ANSWER]"], [], mode="auto", pid=pid)  # a question: nobody has to check it
        self.assertEqual((len(self.log), p["messages"][-1]["final"], p["picked"]), (1, True, "auto"))
        self.assertNotIn("[ANSWER]", p["messages"][-1]["text"])
        said = self.log[0]["system"]
        for part in ("The team decides", "finished, working code", "give the link of each source", "[FIND IDEAS]", "gh pr create"):
            self.assertIn(part, said)
        self.log.clear()
        p = self.relay(["Built and tested. [DONE]"], ["I checked it. [DONE]"], mode="auto")
        self.assertIn("open the important sources", self.log[-1]["message"])

    def test_the_team_starts_the_search_and_builds_the_result(self):
        did = []

        def claude(step, work, message, holder, agent):
            if step == "final-report":
                return self.good(step, work, message, holder, agent) + "\n[GO ON]"
            if step:
                return self.good(step, work, message, holder, agent)
            did.append(message)
            return ["We search first.\n[FIND IDEAS] An idea for India, low cost.", "Built O1. [DONE]"][len(did) - 1]
        self.act["claude"] = claude
        self.act["codex"] = lambda step, *a: self.good(step, *a) if step else "Checked. [DONE]"
        pid = self.project()
        post(pid, "send", to="team", text="Find an idea and build it", mode="auto")
        self.until(lambda: len(did) == 2 and get(pid)["status"] == "idle", 20)
        first = self.turns("discovery")
        self.assertEqual(len(first), 2)
        self.assertTrue(all("Find an idea and build it" in x["message"] and "low cost" in x["message"] for x in first))
        self.assertIn("final-report.md", did[1])
        p = get(pid)
        self.assertEqual((p["research"]["status"], p["mode"], p["messages"][-1]["text"]), ("done", "auto", "Checked. [DONE]"))
        self.assertFalse(any("[FIND" in m["text"] or "[GO ON]" in m["text"] for m in p["messages"]))
        # It can't start: they research in the normal way, and don't ask again in circles.
        self.log.clear()
        one = self.project()
        self.act["claude"] = lambda *a: "[FIND IDEAS] x" if len(self.log) < 3 else "ok [DONE]"
        with mock.patch.object(research.Steps, "check_start", side_effect=ValueError("no.")):
            post(one, "send", to="team", text="ideas", mode="auto")
            self.until(lambda: len(self.log) > 3 and get(one)["status"] == "idle")
        self.assertIn("can't start now", self.log[1]["message"])

    def test_the_queue(self):
        go, got = threading.Event(), []

        def claude(step, work, message, holder, agent):
            if "FIRST" in message:
                holder["steer"] = lambda text, job: got.append(text) or True
                go.wait(10)
                n = re.search(r"\[TOOK (\d+)\]", got[0])[1]
                return f"First is ready, in blue.\n[TOOK {n}]\n[DONE]"
            return "Ready too. [DONE]"
        self.act = {"claude": claude, "codex": lambda *a: "Checked. [DONE]"}
        pid = self.project()
        post(pid, "send", to="team", text="FIRST", mode="build")
        self.until(lambda: b.WORKERS[pid].lanes["claude"].job and b.WORKERS[pid].lanes["claude"].job["holder"].get("steer"))
        for text in ("make it blue", "then a second page", "not this", "and a third page"):
            self.assertEqual(post(pid, "send", to="team", text=text, mode="auto")[1]["delivery"], {"claude": "live"})
        self.assertEqual(len(got), 4)  # it read all of them at once
        q = get(pid)["queue"]
        self.assertEqual([x["text"] for x in q], ["make it blue", "then a second page", "not this", "and a third page"])
        post(pid, "queue", remove=q[2]["n"])
        go.set()
        self.until(lambda: get(pid)["status"] == "idle" and not get(pid)["queue"])
        p = get(pid)
        self.assertEqual([m["text"] for m in p["messages"] if m["kind"] == "info"], ["Next step: then a second page", "Next step: and a third page"])
        started = [x["message"] for x in self.turns(None, "claude") if "Now it is its turn" in x["message"]]
        self.assertEqual(len(started), 2)
        self.assertEqual(sum(bool(m.get("final")) for m in p["messages"]), 3)
        self.assertFalse(any("[TOOK" in m["text"] for m in p["messages"]))

    def test_a_free_teammate_takes_a_waiting_task(self):
        go = threading.Event()

        def claude(step, work, message, holder, agent):
            if "FIRST" in message:
                holder["steer"] = lambda text, job: True
                go.wait(10)
                holder["steer"] = None
                holder["notes"]("[TO CODEX] please check")
                self.until(lambda: self.turns(None, "codex"))
                time.sleep(0.2)
            return "Ready. [DONE]"

        def codex(step, work, message, holder, agent):
            n = re.search(r"SECOND.*?\[TOOK (\d+)\]", message, re.S)
            return f"I did the second one.\n[TOOK {n[1]}]" if n else "Checked. [DONE]"
        self.act = {"claude": claude, "codex": codex}
        pid = self.project()
        post(pid, "send", to="team", text="FIRST", mode="build")
        self.until(lambda: b.WORKERS[pid].lanes["claude"].job and b.WORKERS[pid].lanes["claude"].job["holder"].get("steer"))
        post(pid, "send", to="team", text="SECOND", mode="build")
        go.set()
        self.until(lambda: get(pid)["status"] == "idle")
        p = get(pid)
        self.assertEqual((p["queue"], [m["text"] for m in p["messages"] if "Next step" in m["text"]]), ([], []))

    def test_the_queue_waits_after_stop_and_restart(self):
        self.gate["claude", None] = threading.Event()  # can't take messages while it works
        self.act = {"claude": lambda *a: "ok [DONE]", "codex": lambda *a: "ok [DONE]"}
        pid = self.project()
        post(pid, "send", to="claude", text="one", mode="build")
        self.until(lambda: self.log)
        self.assertEqual(post(pid, "send", to="claude", text="two", mode="build")[1]["delivery"], {"claude": "queued"})
        post(pid, "stop")
        self.until(lambda: get(pid)["status"] == "idle")
        time.sleep(0.2)
        self.assertEqual((len(self.log), len(get(pid)["queue"])), (1, 1))
        b.WORKERS.pop(pid)  # the app was closed and opened again
        self.gate.clear()
        post(pid, "queue")
        self.until(lambda: get(pid)["status"] == "idle" and len(self.log) > 1)
        self.assertIn("two", self.log[1]["message"])
        self.assertEqual(get(pid)["queue"], [])

    def test_rules_reach_them(self):
        self.relay(["ok [DONE]"], ["ok [DONE]"])
        said = self.log[0]["system"]
        for part in ("holds for the task it was given with", "point by point", "git worktree", "start the real program", "[WAITING]"):
            self.assertIn(part, said)


if __name__ == "__main__":
    unittest.main()
