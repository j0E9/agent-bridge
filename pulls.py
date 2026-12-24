"""The pull requests of a project on GitHub, and who created each one.

GitHub shows the user's own account for every pull request an AI opens. So Agent Bridge
notes it when an AI runs `gh pr create`, and else looks at the signature in the text.
"""
import json
import re
import shutil
import subprocess
import sys

FIELDS = "number,title,state,isDraft,url,headRefName,createdAt,author,body"
LINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
CREATE = re.compile(r"\bgh(?:\.exe)?[\"']?\s+pr\s+(?:create|new)\b")


def created(command, output):
    """The link of the pull request that this command created, or None."""
    if not CREATE.search(command or "") or "already exists" in (output or ""):
        return None
    links = LINK.findall(output or "")
    return links[-1] if links else None


class Watcher:
    """Looks for new pull requests in what Claude and Codex report while they work."""

    def __init__(self, found):
        self.found, self.commands = found, {}

    def event(self, ev):
        for command, output in self.results(ev):
            url = created(command, output)
            if url:
                self.found(url)

    def results(self, ev):
        """(command, output) of the commands that ended with this event."""
        item = ev.get("item")
        if isinstance(item, dict):  # Codex
            if item.get("type") == "command_execution" and str(ev.get("type")).endswith("completed"):
                command = item.get("command")
                yield (" ".join(map(str, command)) if isinstance(command, list) else str(command or ""),
                       str(item.get("aggregatedOutput") or item.get("aggregated_output") or ""))
            return
        message = ev.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:  # Claude
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                command = str((block.get("input") or {}).get("command") or "")
                if CREATE.search(command):
                    self.commands[block.get("id")] = command
            elif block.get("type") == "tool_result":
                command = self.commands.pop(block.get("tool_use_id"), None)
                if command:
                    out = block.get("content")
                    yield command, out if isinstance(out, str) else json.dumps(out)


def creator(pr, noted, me):
    """{"ai": id} or {"name": GitHub name, "you": is it the user}."""
    body, branch = pr.get("body") or "", pr.get("headRefName") or ""
    if pr["url"] in noted:
        return {"ai": noted[pr["url"]]}
    signed = re.search(r"(?im)^[ \t*_]*created by ([^\r\n]+?) with agent bridge[ \t*_]*\s*\Z", body)
    if signed:
        agent = signed[1].strip()
        if agent.lower() in ("claude", "codex"):
            return {"ai": agent.lower()}
        return {"name": agent, "you": False}
    if re.search(r"(?i)(?:generated|created|made) (?:with|by) \[?claude\b", body) or branch.startswith("claude/"):
        return {"ai": "claude"}
    if re.search(r"(?i)(?:generated|created|made) (?:with|by) \[?(?:openai )?codex\b", body) or branch.startswith("codex/"):
        return {"ai": "codex"}
    name = (pr.get("author") or {}).get("login") or "unknown"
    return {"name": name, "you": bool(me) and name == me}


TRIES = (4, 6, 15)  # seconds. gh answers in about one, but now and then it hangs, and asking again works


def gh(args, cwd):
    """Run GitHub's command-line tool. Returns (worked, output or error)."""
    exe = shutil.which("gh")
    if not exe:
        raise ValueError("To see pull requests, install GitHub's command-line tool from https://cli.github.com, "
                         "then run `gh auth login` once in a terminal.")
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    for wait in TRIES:
        try:
            r = subprocess.run([exe, *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=wait, **kwargs)
        except subprocess.TimeoutExpired:
            continue
        except OSError as e:
            return False, str(e)
        return r.returncode == 0, r.stdout if r.returncode == 0 else r.stderr.strip()
    return False, "no answer. Try again in a moment."


_me = []  # the user's GitHub name, asked once


def pull_requests(path, noted):
    """The newest pull requests of the project in this folder. ValueError says why there are none to show."""
    ok, out = gh(["pr", "list", "--state", "all", "--limit", "30", "--json", FIELDS], path)
    if not ok:
        low = out.lower()
        if "not a git repository" in low or "no git remotes" in low or "none of the git remotes" in low:
            raise ValueError("This project isn't on GitHub, so it has no pull requests.")
        if "auth login" in low:
            raise ValueError("You aren't signed in to GitHub. Run `gh auth login` once in a terminal.")
        raise ValueError("Couldn't ask GitHub: " + (out.splitlines() or ["unknown error"])[0][:200])
    if not _me:
        ok, name = gh(["api", "user", "--jq", ".login"], path)
        if ok:
            _me.append(name.strip())
    me = _me[0] if _me else ""
    return [{"number": pr["number"], "title": pr["title"], "url": pr["url"], "created": pr["createdAt"],
             "state": "draft" if pr["isDraft"] and pr["state"] == "OPEN" else pr["state"].lower(),
             "by": creator(pr, noted, me)} for pr in json.loads(out)]
