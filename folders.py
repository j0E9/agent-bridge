"""Where the team works and installs.

A project starts in one folder, but the user decides: they can name another folder or drive in any message. The AI
that reads it answers with a line such as [WORK IN E:\\Shop], and Agent Bridge moves the team there. The AIs can't pick
a place by themselves: it must be one the user named, see allowed()."""
import os
import re
import sys
from pathlib import Path

WIN = sys.platform == "win32"
MARK = re.compile(r"(?mi)^[ \t`*]*\[(WORK|ALSO WORK|INSTALL) IN ([^\]\n]+)\][ \t`*.]*$\n?")
RULE = (
    "[Folders] You work in {path} now{also}. The user decides where the work happens; this folder is where it is now, not a "
    "limit. If the user wants the work done in another folder or on another drive, don't start, don't refuse and don't ask "
    "them to change it: reply only with the line [WORK IN full path of the folder]. Agent Bridge makes the folder if needed, "
    "moves the whole team there and lets you go on with the same message. To keep this folder and also change files in "
    "another one, use [ALSO WORK IN full path]. You need neither for reading: you can read files in any folder on this computer. {installs}"
    "If they name only a drive, choose a new folder with a fitting name on it. What the user said about where to work and "
    "where to install holds for all later tasks until they change it. ")
NO_INSTALLS = ("If the user says on which drive programs, packages or downloads belong, or that a drive such as C: must stay "
               "free, reply with the line [INSTALL IN full path of a folder on the right drive], together with the other line if "
               "both are needed. Shared tools, caches and temporary files go there, so choose a folder of its own beside the "
               "project, not a virtual environment, and inside the project only if the user wants everything there. ")
INSTALLS = ("Everything you install or download goes in {installs}: the user wants that. Temporary files and the caches of npm, "
            "pip and others go there already. For the rest choose the place yourself, for example a virtual environment or "
            "node_modules in the project, or an installer's option for the folder. Put something elsewhere only if it can't "
            "work otherwise, and tell the user what and why. To change this place: [INSTALL IN full path]. ")
MOVED = "(From Agent Bridge: {what} Now go on with the message below, and don't write that line again.)\n\n{text}"
REFUSED = ("(From Agent Bridge: {why} If you can't tell which folder the user means, ask for its full path with {ask}. "
           "The message was:)\n\n{text}")
TEAM_MOVED = ("[From Agent Bridge] {what} You may not be able to write there in this turn. If your part belongs there, stop "
              "at a good point, say what is left and end your reply; you can go on there in your next turn.")


def marks(reply):
    """([(kind, path)], the reply without those lines). kind: "work", "also work" or "install"."""
    found = [(k.lower(), p.strip().strip("`\"'")) for k, p in MARK.findall(reply)]
    return found, MARK.sub("", reply).strip() if found else reply


def rule(project):
    also = project.get("also_in") or []
    return RULE.format(path=project["path"], also=f", and may also change files in {' and '.join(also)}" if also else "",
                       installs=INSTALLS.format(installs=project["installs"]) if project.get("installs") else NO_INSTALLS)


def inside(path, top):
    return path == top or top in path.parents


def both(paths):
    """The paths, and where they really are if they are links: on a Mac /etc is /private/etc."""
    paths = [Path(p) for p in paths]
    return {*paths, *(Path(os.path.realpath(p)) for p in paths)}


def off_limits(path, private=()):
    """Folders that are too big or too important to hand over as a whole. path: without links, see full()."""
    home = Path.home().resolve()
    if path == Path(path.anchor) or inside(home, path):
        return True
    whole = [home / "AppData" / x for x in ("", "Local", "Roaming", "LocalLow")] + [
        home / "Library", "/var", "/opt", "/mnt", "/media", "/Volumes", "/private"]
    if path in both(whole):
        return True
    system = [os.environ.get(x) for x in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")] if WIN else [
        "/etc", "/usr", "/bin", "/sbin", "/lib", "/boot", "/dev", "/proc", "/sys", "/System", "/Library", "/Applications"]
    closed = [x for x in system if x] + [home / x for x in (".ssh", ".gnupg", ".aws", ".claude", ".codex")] + list(private)
    return any(inside(path, x) for x in both(closed))


def credentials():
    """Where programs keep sign-ins and keys. An added model can read everywhere else, but what it reads goes to its service."""
    home = Path.home().resolve()
    named = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".claude", ".codex", ".config", ".mozilla",
             "AppData/Roaming", "AppData/LocalLow", "Library", ".local/share/keyrings")
    # Not both() for AppData/Local: its old link "Application Data" leads back to AppData/Local, with Temp in it.
    return [*both(home / x for x in named),
            *(p for p in (home / "AppData/Local").glob("*") if p.name.lower() != "temp")]


def full(text, private=()):
    """The folder the text means. ValueError says why it can't be used. It may not exist yet."""
    raw = str(text).strip().strip('"').strip("'").strip()
    path = Path(raw).expanduser()
    if not raw or not path.is_absolute():
        raise ValueError(f"Give the full path of the folder, for example {Path.home() / 'Projects'}.")
    try:
        path = path.resolve()
        if path.exists() and not path.is_dir():
            raise ValueError(f"{path} is a file, not a folder.")
    except OSError:
        raise ValueError(f"{raw} can't be used.")
    if not Path(path.anchor).exists():
        raise ValueError(f"This computer has no {path.anchor}")
    if off_limits(path, private):
        raise ValueError(f"{path} can't be used as a whole or belongs to the system. Choose a folder inside one of the user's own.")
    return path


def make(path):
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ValueError(f"Couldn't make the folder {path}: {e.strerror or e}")
    return str(path)


def allowed(path, said, known=()):
    """Whether the user named this folder, one it is in, or its drive. said: the user's messages.
    known: folders the project already has."""
    said = "\n".join(said).replace("\\", "/").lower()
    said = said.replace("~/", Path.home().as_posix().lower() + "/")
    if any(inside(path, Path(k).resolve()) for k in known if k):
        return True
    drive = path.drive.lower().rstrip(":")
    if re.fullmatch("[a-z]", drive) and re.search(
            rf"(?<![a-z0-9]){drive}:(?!/\w)|(?<![a-z0-9]){drive}[ -]?(drive|disk)\b|\b(drive|disk) {drive}(?![a-z0-9])"
            rf"|\b(in|on|to|into|inside|use) {drive}(?![a-z0-9']|:/\w)", said):
        return True
    for p in (path, *path.parents):
        if off_limits(p):
            break
        name = re.escape(p.name.lower())
        if re.search(rf"(?<![\w/-]){re.escape(p.as_posix().lower())}(?![\w-]|/\w)", said) or (
                len(p.name) > 2 and re.search(rf"(?<![\w/-]){name}(?![\w-])", said)):
            return True
    return False


def codex_args(project):
    """Codex may write only in the folder it runs in; this adds the other ones."""
    more = [*(project.get("also_in") or []), *([project["installs"]] if project.get("installs") else [])]
    if not more:
        return []
    quote = lambda p: f"'{p}'" if "'" not in p else '"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return ["-c", f"sandbox_workspace_write.writable_roots=[{', '.join(quote(p) for p in more)}]"]


def env(project, base=None):
    """The environment for an AI's programs. With a folder for installs, temporary files and caches go there too."""
    if not project.get("installs"):
        return base
    out, top = dict(os.environ if base is None else base), Path(project["installs"])
    tmp, cache = top / "temp", top / "cache"
    new = {**{k: tmp for k in (("TEMP", "TMP") if WIN else ("TMPDIR",))},
           "npm_config_cache": cache / "npm", "YARN_CACHE_FOLDER": cache / "yarn", "PIP_CACHE_DIR": cache / "pip",
           "UV_CACHE_DIR": cache / "uv", "NUGET_PACKAGES": cache / "nuget", "GOMODCACHE": cache / "go",
           "HF_HUB_CACHE": cache / "huggingface", "PLAYWRIGHT_BROWSERS_PATH": cache / "playwright",
           "PUPPETEER_CACHE_DIR": cache / "puppeteer", "ELECTRON_CACHE": cache / "electron"}
    if WIN:  # where "npm install -g" puts programs
        new["npm_config_prefix"] = top / "npm"
    try:
        for p in (tmp, cache, *([top / "npm"] if WIN else [])):
            p.mkdir(parents=True, exist_ok=True)
    except OSError:  # such as a drive that isn't plugged in
        raise RuntimeError(f"The folder for installs, {top}, can't be reached. Choose another one with Folders.")
    for k in [k for k in out if k.upper() in {n.upper() for n in new}]:
        del out[k]
    out.update({k: str(v) for k, v in new.items()})
    if WIN:
        path = next((k for k in out if k.upper() == "PATH"), "PATH")
        out[path] = os.pathsep.join([str(top / "npm"), out.get(path, "")])
    return out
