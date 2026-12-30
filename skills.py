"""Skills: short guides for certain kinds of work, such as finding a bug or building an Android app.

Each one is a Markdown file that starts with its name and when to use it. The AIs get only that list with a message and
read the guide itself when their work needs it, so many skills cost few tokens. A skill marked "always" is sent along.
Agent Bridge brings some; the user's own are kept next to them. The files use the same form as Claude's SKILL.md.
Python standard library only.
"""
import re
import threading
from pathlib import Path

MOST = 20000  # characters of one skill
MOST_ALWAYS = 3000  # it is sent with every message
MOST_OWN = 50
RULE = ("[Skills] Guides for certain kinds of work. If one fits what you do now, read its file before you start and follow it; "
        "once in this chat is enough. Leave the others unread. What the user asks for counts more than a skill. ")


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40].strip("-")


def parse(text):
    """The parts of a skill file: {"name", "description", "always", "text"}."""
    text = str(text).replace("\r\n", "\n").lstrip("\ufeff\n ")
    m = re.match(r"---\n(.*?)\n---[ \t]*(?:\n|$)(.*)", text, re.S)
    head = {}
    for line in (m[1] if m else "").split("\n"):
        k, colon, v = line.partition(":")
        if colon and not k.startswith((" ", "\t")):
            head[k.strip().lower()] = v.strip().strip("\"'")
    return {"name": head.get("name", ""), "description": " ".join(head.get("description", "").split()),
            "always": head.get("always", "").lower() == "true", "text": (m[2] if m else text).strip()}


class Skills:
    def __init__(self, brought, home, off):
        """brought: the folder with the skills of this version. off(): the names the user turned off."""
        self.brought, self.off = Path(brought), off
        self.built_in, self.own = Path(home) / "built-in", Path(home) / "own"
        self.lock = threading.Lock()
        self.found = {}  # file -> (its time and size, what is in it)

    def install(self):
        """The packed app unpacks itself in another place at each start, so the AIs get a copy that stays."""
        self.built_in.mkdir(parents=True, exist_ok=True)
        self.own.mkdir(parents=True, exist_ok=True)
        names = set()
        for f in self.brought.glob("*.md"):
            names.add(f.name)
            to = self.built_in / f.name
            if not to.exists() or to.read_bytes() != f.read_bytes():
                to.write_bytes(f.read_bytes())
        for f in self.built_in.glob("*.md"):  # one that an older version brought
            if names and f.name not in names:
                f.unlink()

    def all(self):
        off, out = set(self.off()), []
        for folder in (self.built_in, self.own):
            for f in sorted(folder.glob("*.md")):
                try:
                    s = f.stat()
                    known = self.found.get(f)
                    if not known or known[0] != (s.st_mtime_ns, s.st_size):
                        known = self.found[f] = (s.st_mtime_ns, s.st_size), parse(f.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
                out.append({**known[1], "name": f.stem, "own": folder == self.own, "on": f.stem not in off, "path": str(f)})
        return out

    def rule(self, reads=True):
        """What an AI is told with each message. reads: it can open the files."""
        on = [s for s in self.all() if s["on"]]
        parts = [f"[Skill {s['name']}] {s['text']}" for s in on if s["always"]]
        listed = [s for s in on if not s["always"]] if reads else []
        if listed:
            parts.append(RULE + "\n" + "\n".join(f"- {s['path']}: {s['description']}" for s in listed))
        return "\n" + "\n".join(parts) + "\n" if parts else ""

    def asked(self, text, reads=True):
        """The skills the user names with /name, as an addition to the message. Also one that is turned off."""
        names = set(re.findall(r"(?<![^\s(\"'])/([a-z0-9][a-z0-9-]*)(?=[,.;:!?)\"']*(?:\s|$))", text.lower()))
        out = [s for s in self.all() if s["name"] in names]
        if not out:
            return ""
        if reads:
            return "\n\n[The user wants you to use these skills. Read them first and follow them: " + ", ".join(s["path"] for s in out) + "]"
        return "".join(f"\n\n[The user wants you to use this skill: {s['name']}]\n{s['text']}" for s in out)

    def save(self, data):
        """Add a skill of the user, or change it. ValueError says what is wrong."""
        given = parse(data.get("text") or "")  # a pasted SKILL.md brings its name and description along
        name = slug(data.get("name") or given["name"])
        about = " ".join(str(data.get("description") or given["description"]).split())
        text, always = given["text"], bool(data.get("always"))
        if len(name) < 2:
            raise ValueError("Give it a name with letters from a to z.")
        if not about:
            raise ValueError("Say when the AIs should use it.")
        if not text:
            raise ValueError("Write what the AIs should do.")
        if len(about) > 500:
            raise ValueError("Say in fewer words when to use it: 500 characters at most.")
        most = MOST_ALWAYS if always else MOST
        if len(text) > most:
            raise ValueError(f"The text is too long: {most} characters at most{' for a skill that is used for every message' if always else ''}.")
        with self.lock:
            old = str(data.get("old") or "")
            if old and (slug(old) != old or not (self.own / f"{old}.md").is_file()):
                raise ValueError("That skill doesn't exist any more.")
            if name != old and any(s["name"] == name for s in self.all()):
                raise ValueError("That name is already used. Pick another one.")
            if not old and len(list(self.own.glob("*.md"))) >= MOST_OWN:
                raise ValueError(f"You can add {MOST_OWN} skills. Remove one first.")
            self.own.mkdir(parents=True, exist_ok=True)
            (self.own / f"{name}.md").write_text(
                f"---\nname: {name}\ndescription: {about}\n{'always: true' + chr(10) if always else ''}---\n{text}\n", encoding="utf-8")
            if old and old != name:
                (self.own / f"{old}.md").unlink(missing_ok=True)
        return name

    def remove(self, name):
        name = str(name)
        if slug(name) != name or not (self.own / f"{name}.md").is_file():
            raise ValueError("Only skills you added can be removed. Turn it off instead.")
        (self.own / f"{name}.md").unlink()
