"""Keeps the API keys of cloud AIs in a file of their own, never in config.json or a project.

On Windows the keys are encrypted for the signed-in Windows user (DPAPI). Elsewhere only
the file's owner can read it. Each key is stored with the address it was given for and is
only ever handed out for that address.
"""
import base64
import json
import os
import sys
import threading


class Keys:
    def __init__(self, file):
        self.file, self.lock = file, threading.Lock()

    def _load(self):
        try:
            got = json.loads(self.file.read_text(encoding="utf-8"))
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, all_keys):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(all_keys, f)
        os.replace(tmp, self.file)

    def put(self, name, url, key):
        """Store the key; an empty key removes it."""
        with self.lock:
            j = self._load()
            j.pop(name, None)
            if key:
                raw = key.encode("utf-8")
                j[name] = {"url": url, "key": base64.b64encode(protect(raw) if sys.platform == "win32" else raw).decode()}
            self._save(j)

    def get(self, name, url):
        j = self._load().get(name)
        if not j or j.get("url") != url:
            return None
        try:
            raw = base64.b64decode(j["key"])
            return (protect(raw, undo=True) if sys.platform == "win32" else raw).decode("utf-8")
        except (OSError, ValueError, KeyError):
            return None


def protect(data, undo=False):
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptUnprotectData if undo else crypt.CryptProtectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):  # 1: never show a dialog
        raise OSError("Windows could not protect or read the key.")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(out.data)
