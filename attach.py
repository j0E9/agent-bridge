"""Pictures and files the user adds to a message.

They are kept in ~/.agent-bridge/files/<project>/, not in the project's folder, so nobody commits them by accident:
<id>/<name> is the file as it was sent, and <id>.jpg a smaller copy of a large picture, made by the page."""
import re
import shutil
import uuid
from pathlib import Path

MAX_SIZE = 25 * 1024 * 1024
MAX_SMALL = 4 * 1024 * 1024
MAX_FILES = 10
KINDS = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


def image_type(path):
    """The type of a picture the AIs and the page can show, by its content; None for other files."""
    with open(path, "rb") as f:
        head = f.read(12)
    kind = ("png" if head.startswith(b"\x89PNG\r\n\x1a\n") else "jpg" if head.startswith(b"\xff\xd8\xff")
            else "gif" if head[:6] in (b"GIF87a", b"GIF89a")
            else "webp" if head[:4] == b"RIFF" and head[8:] == b"WEBP" else None)
    return KINDS.get(kind)


def clean_name(name):
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*\u2028\u2029\u202a-\u202e\u2066-\u2069]', "_", str(name)).strip(" .") or "file"
    if len(name) > 100:
        dot = name.rfind(".")
        end = name[dot:] if 0 < len(name) - dot <= 12 else ""
        name = name[:100 - len(end)] + end
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):  # Windows keeps these names for itself
        name = "_" + name
    return name


class Files:
    def __init__(self, folder):
        self.root = Path(folder)

    def folder(self, pid):
        if not re.fullmatch(r"\w{1,40}", str(pid)):
            raise ValueError("bad project")
        return self.root / pid

    def get(self, pid, fid):
        """What is known about a file: {"id", "name", "size", "image"}, or None."""
        path = self.path(pid, fid)
        return {"id": fid, "name": path.name, "size": path.stat().st_size, "image": bool(image_type(path))} if path else None

    def path(self, pid, fid, small=False):
        """Where it is, or None. small: the smaller copy of a picture if there is one."""
        if not isinstance(fid, str) or not re.fullmatch(r"[0-9a-f]{12}", fid):
            return None
        copy = self.folder(pid) / (fid + ".jpg")
        if small and copy.is_file():
            return copy
        folder = self.folder(pid) / fid
        return next((f for f in folder.iterdir() if f.is_file()), None) if folder.is_dir() else None

    def save(self, pid, name, source, size, small_of=None):
        """Store size bytes from source, as a new file or as the smaller copy of small_of."""
        if not 0 < size <= (MAX_SMALL if small_of else MAX_SIZE):
            raise ValueError("The file is empty." if size <= 0 else f"The file is too large: {MAX_SIZE >> 20} MB at most.")
        if small_of and not self.path(pid, small_of):
            raise ValueError("not found")
        self.folder(pid).mkdir(parents=True, exist_ok=True)
        fid = small_of or uuid.uuid4().hex[:12]
        part = self.folder(pid) / (uuid.uuid4().hex + ".part")
        try:
            with open(part, "wb") as f:
                left = size
                while left:
                    data = source.read(min(left, 65536))
                    if not data:
                        raise ValueError("The file didn't arrive completely.")
                    f.write(data)
                    left -= len(data)
            if small_of:
                if image_type(part) != "image/jpeg":
                    raise ValueError("not a picture")
                part.replace(self.folder(pid) / (fid + ".jpg"))
            else:
                (self.folder(pid) / fid).mkdir()
                part.replace(self.folder(pid) / fid / clean_name(name))
        finally:
            part.unlink(missing_ok=True)
        return self.get(pid, fid)

    def remove_all(self, pid):
        shutil.rmtree(self.folder(pid), ignore_errors=True)

    def for_ai(self, pid, files):
        """The files with their places on this computer, for an AI."""
        out = []
        for f in files or []:
            path = self.path(pid, f["id"])
            if path:
                out.append({**f, "path": str(path), "small": str(self.path(pid, f["id"], small=True))})
        return out


def describe(files):
    """The lines that tell an AI about the files."""
    if not files:
        return ""
    rows = "\n".join(f"- {f['path']} ({'picture' if f['image'] else 'file'}, {max(1, f['size'] // 1024)} KB)" for f in files)
    return ("\n\n[The user attached these. Open every one of them before you answer. They are copies outside the project: "
            f"don't change them, and copy one into the project if the work needs it.]\n{rows}")
