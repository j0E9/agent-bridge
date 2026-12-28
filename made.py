"""Files the AIs make for the user: pictures, videos, PDFs, other documents and Android apps.

They stay in the folder the team works in. A message only remembers where they are:
"made": [{"path", "name", "size", "kind", "time"}], so the page can show them, open them and save a copy."""
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

MAX_SHOWN = 12
OFFICE = "application/vnd.openxmlformats-officedocument."
TYPES = {
    "image": {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
              ".svg": "image/svg+xml", ".bmp": "image/bmp"},
    "video": {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"},
    "audio": {".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4", ".flac": "audio/flac"},
    "file": {".pdf": "application/pdf", ".docx": OFFICE + "wordprocessingml.document", ".xlsx": OFFICE + "spreadsheetml.sheet",
             ".pptx": OFFICE + "presentationml.presentation", ".odt": "application/vnd.oasis.opendocument.text",
             ".ods": "application/vnd.oasis.opendocument.spreadsheet", ".odp": "application/vnd.oasis.opendocument.presentation",
             ".rtf": "application/rtf", ".epub": "application/epub+zip", ".zip": "application/zip",
             ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"},
    "app": {".apk": "application/vnd.android.package-archive"},  # the phone app can install it
    # Code work changes these all the time, so they only count when the reply names them.
    "text": {".html": "text/html", ".htm": "text/html", ".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv"},
}
KIND = {end: kind for kind, ends in TYPES.items() for end in ends}
# "intermediates" is where Android builds keep half-finished copies.
SKIP = {"intermediates", "node_modules", "bower_components", "__pycache__", "venv", "env", "site-packages", "vendor", "target"}


def signed(path):
    """Whether an Android app is signed. Android refuses others: builds leave them behind as steps on the way."""
    try:
        with zipfile.ZipFile(path) as z:
            if any(re.fullmatch(r"META-INF/[^/]+\.(RSA|DSA|EC)", n) for n in z.namelist()):
                return True
            z.fp.seek(z.start_dir - 16)  # newer signatures end right before the list of files
            return z.fp.read(16) == b"APK Sig Block 42"
    except (OSError, ValueError, zipfile.BadZipFile):
        return False


def content_type(name):
    end = os.path.splitext(name)[1].lower()
    return TYPES[KIND[end]][end] if end in KIND else "application/octet-stream"


def find(root, since, shown, reply, all_of_them=True, seconds=5):
    """Files made or changed in the project since then: (the ones to show, how many more there are).
    shown: {path: time} of files that were already shown; it is updated.
    all_of_them: False leaves files the reply doesn't name for the teammates that are still working."""
    reply, got, stop = reply.lower(), [], time.monotonic() + seconds
    top = Path(root).resolve()
    for folder, folders, names in os.walk(top):
        if time.monotonic() > stop:
            break
        folders[:] = [d for d in folders if not d.startswith(".") and d.lower() not in SKIP
                      and not os.path.exists(os.path.join(folder, d, "pyvenv.cfg"))]
        for name in names:
            kind = KIND.get(os.path.splitext(name)[1].lower())
            if not kind or name.startswith((".", "~$")):
                continue
            path = Path(folder, name)
            named = name.lower() in reply
            if not named and (kind == "text" or not all_of_them
                              or kind == "app" and (name.lower().endswith("-androidtest.apk") or not signed(path))):
                continue
            try:
                s = path.stat()
                # A copied file keeps its old date of change, but not this other one.
                # An app may have been built before the user asked for it.
                old = max(s.st_mtime, s.st_ctime) < since and not (kind == "app" and named)
                if not s.st_size or old or not path.resolve().is_relative_to(top):
                    continue
            except OSError:
                continue
            rel = path.relative_to(top).as_posix()
            if shown.get(rel) != s.st_mtime:
                got.append((not named, -s.st_mtime, {"path": rel, "name": name, "size": s.st_size,
                                                     "kind": "file" if kind == "text" else kind, "time": s.st_mtime}))
    got.sort(key=lambda g: g[:2])
    shown.update({f["path"]: f["time"] for _, _, f in got})
    # Flutter puts the same app in two folders. Apps come first: their icons and pictures could push them off the list.
    apps, one_named = {}, any(g[2]["kind"] == "app" and not g[0] for g in got)
    for g in got:
        if g[2]["kind"] == "app" and not (g[0] and one_named):
            apps.setdefault((g[2]["name"], g[2]["size"]), g)
    got = [*apps.values(), *(g for g in got if g[2]["kind"] != "app")]
    return [f for _, _, f in got[:MAX_SHOWN]], max(0, len(got) - MAX_SHOWN)


def find_all(roots, since, shown, reply, all_of_them=True):
    """find() in every folder the team works in. Each file remembers its folder: the team may move on to another one."""
    got, more, tops = [], 0, []
    for root in dict.fromkeys(str(Path(r).resolve()) for r in roots):
        if any(Path(t) in Path(root).parents for t in tops) or not os.path.isdir(root):
            continue
        tops.append(root)
        known = shown.setdefault(root, {})
        files, n = find(root, since, known, reply, all_of_them)
        got += [{**f, "root": root} for f in files]
        more += n
    return got[:MAX_SHOWN], more + max(0, len(got) - MAX_SHOWN)


def locate(root, messages, n, i):
    """Where file i of message n is now, or None. Only files that a message shows can be reached."""
    try:
        n, i = int(n), int(i)
        if n < 1 or i < 0:
            return None
        file = messages[n - 1]["made"][i]
        top = Path(file.get("root") or root).resolve()
        path = (top / file["path"]).resolve()
    except (ValueError, TypeError, LookupError, OSError):
        return None
    good = path.is_relative_to(top) and path.suffix.lower() in KIND and path.is_file()
    return path if good else None


def byte_range(header, size):
    """(first, last) of a "Range: bytes=..." header, None without a usable one, False if it is outside the file."""
    unit, _, want = (header or "").partition("=")
    first, dash, last = want.strip().partition("-")
    if unit.strip() != "bytes" or not dash or not (first + last).isdigit():
        return None
    if not first:
        return (max(0, size - int(last)), size - 1) if int(last) and size else False
    first, last = int(first), min(int(last), size - 1) if last else size - 1
    return (first, last) if first <= last else False


def open_file(path):
    """Open a file with the program the user has for it."""
    if sys.platform == "win32":
        os.startfile(path)
        return
    env = dict(os.environ)
    if "LD_LIBRARY_PATH_ORIG" in env:  # the packed app's own libraries can break other programs
        env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)], env=env, start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
