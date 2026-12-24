"""The list of pull requests and who created each. No network: GitHub's tool is replaced.
Run: python tests/test_pulls.py"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["AGENT_BRIDGE_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bridge as b  # noqa: E402
import pulls  # noqa: E402

URL = "https://github.com/me/app/pull/"


def pr(n, body="", branch="fix", login="me", state="OPEN", draft=False):
    return {"number": n, "title": f"PR {n}", "state": state, "isDraft": draft, "url": URL + str(n), "body": body,
            "headRefName": branch, "createdAt": "2026-12-24T07:00:00Z", "author": {"login": login}}


class Pulls(unittest.TestCase):
    def test_notices_when_an_ai_opens_one(self):
        found = []
        w = pulls.Watcher(found.append)

        def claude(command, out, n=[0]):
            n[0] += 1
            w.event({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": n[0], "name": "Bash", "input": {"command": command}}]}})
            w.event({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": n[0], "content": out}]}})

        def codex(command, key, out):
            w.event({"type": "item.started", "item": {"type": "command_execution", "command": command}})
            w.event({"type": "item.completed", "item": {"type": "command_execution", "command": command, key: out}})

        claude("git push && gh pr create --fill", f"see {URL}1\n{URL}2\n")
        claude("gh pr create --fill", [{"type": "text", "text": URL + "3"}])
        codex("bash -lc 'gh pr create -t x'", "aggregatedOutput", URL + "4\n")
        codex(["gh", "pr", "create"], "aggregated_output", URL + "5\n")
        self.assertEqual(found, [URL + n for n in "2345"])
        claude("gh pr view 1", URL + "1")  # only looked at
        claude("gh pr create", f"a pull request for branch x already exists:\n{URL}1")
        codex("gh pr create", "aggregatedOutput", None)
        for odd in ({}, {"type": "user", "message": {"content": "hi"}}, {"message": None}, {"item": None}):
            w.event(odd)
        self.assertEqual(len(found), 4)

    def test_ais_are_told_how_to_open_one(self):
        for agent, team in (("codex", ["claude", "codex"]), ("codex", ["codex"]), ("claude", ["claude", "codex"])):
            b.write_project({"id": "rule", "name": "t", "path": str(b.HOME), "messages": [], "sessions": {}, "team": team})
            lane = b.worker_for("rule").lane(agent)
            self.assertIn(f"'Created by {b.AGENTS[agent]} with Agent Bridge'", lane.rules("build"))
            self.assertNotIn("gh pr create", lane.rules("discuss"))

    def test_signed_creator_beats_branch_guess(self):
        for name, expected in (("Codex", {"ai": "codex"}), ("Qwen", {"name": "Qwen", "you": False})):
            item = pr(1, f"Created by {name} with Agent Bridge", branch="claude/example")
            self.assertEqual(pulls.creator(item, {}, "me"), expected)
            self.assertEqual(pulls.creator(item, {URL + "1": "claude"}, "me"), {"ai": "claude"})

    def test_review_respects_opt_out(self):
        self.assertIn("skip pushing or pull requests", b.CONFIRM_DONE)

    def test_asks_again_when_gh_hangs(self):
        real, times = (pulls.subprocess.run, pulls.shutil.which), []

        def run(cmd, timeout, **more):
            times.append(timeout)
            if len(times) < 2:
                raise pulls.subprocess.TimeoutExpired(cmd, timeout)
            return pulls.subprocess.CompletedProcess(cmd, 0, "fine", "")

        try:
            pulls.subprocess.run, pulls.shutil.which = run, lambda name: "gh"
            self.assertEqual(pulls.gh(["x"], "."), (True, "fine"))
            self.assertEqual(len(times), 2)
            pulls.shutil.which = lambda name: None
            with self.assertRaisesRegex(ValueError, "cli.github.com"):
                pulls.gh(["x"], ".")
        finally:
            pulls.subprocess.run, pulls.shutil.which = real

    def test_list_says_who_created_each(self):
        answers = [pr(1), pr(2, "Text\n\nGenerated with [Claude Code](https://claude.com/claude-code)"),
                   pr(3, branch="codex/x", state="MERGED"), pr(4, login="ann", state="CLOSED"), pr(5, "Claude found this bug.", draft=True),
                   pr(6, "Text\n\nCreated by Codex with Agent Bridge\n"), pr(7, "Text\n\n_Created by Qwen 2 with Agent Bridge_")]
        p = {"id": "abc", "name": "t", "path": str(b.HOME), "messages": [], "sessions": {}}
        b.write_project(p)
        b.note_pull("abc", URL + "1", "codex")
        b.note_pull("abc", URL + "1", "claude")  # the first one opened it
        real, server = pulls.gh, ThreadingHTTPServer(("127.0.0.1", 0), b.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def get():
            c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            c.request("GET", "/api/projects/abc/pulls")
            j = json.loads(c.getresponse().read())
            c.close()
            return j

        try:
            pulls.gh = lambda args, cwd: (True, "me\n" if args[0] == "api" else json.dumps(answers))
            got = get()["pulls"]
            self.assertEqual([x["by"] for x in got], [{"ai": "codex"}, {"ai": "claude"}, {"ai": "codex"},
                                                      {"name": "ann", "you": False}, {"name": "me", "you": True},
                                                      {"ai": "codex"}, {"name": "Qwen 2", "you": False}])
            self.assertEqual([x["state"] for x in got], ["open", "open", "merged", "closed", "draft", "open", "open"])
            for error, says in (("fatal: not a git repository", "isn't on GitHub"), ("run: gh auth login", "signed in"), ("", "unknown")):
                pulls.gh = lambda args, cwd: (False, error)
                self.assertIn(says, get()["why"])
        finally:
            pulls.gh = real
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
