"""Watches for CDs/DVDs (and optionally USB sticks) being inserted on Windows
and queues an import for each new disc."""
import logging
import sys
import threading
import time

from . import config

log = logging.getLogger("medvault.cdwatch")

DRIVE_REMOVABLE = 2
DRIVE_CDROM = 5


def _list_media():
    """Return {drive_root: (label, serial)} for ready CD/USB drives."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    # Don't pop up "insert a disk" dialogs for empty drives.
    k32.SetErrorMode(0x0001 | 0x8000)
    mask = k32.GetLogicalDrives()
    found = {}
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        root = f"{chr(65 + i)}:\\"
        dtype = k32.GetDriveTypeW(root)
        if dtype == DRIVE_CDROM or (dtype == DRIVE_REMOVABLE and config.WATCH_REMOVABLE_USB):
            name = ctypes.create_unicode_buffer(261)
            fs = ctypes.create_unicode_buffer(261)
            serial = wintypes.DWORD()
            maxlen = wintypes.DWORD()
            flags = wintypes.DWORD()
            ok = k32.GetVolumeInformationW(root, name, 261, ctypes.byref(serial),
                                           ctypes.byref(maxlen), ctypes.byref(flags), fs, 261)
            if ok:  # only when media is actually inserted and readable
                found[root] = (name.value or "Disc", serial.value, dtype)
    return found


class DriveWatcher(threading.Thread):
    def __init__(self, on_new_media):
        super().__init__(daemon=True, name="drive-watcher")
        self.on_new_media = on_new_media
        self.seen = {}          # root -> serial currently inserted
        self.status = "starting"

    def run(self):
        if sys.platform != "win32":
            self.status = "disabled (not Windows)"
            return
        # Media already in the drive at startup is NOT auto-imported
        # (you can import it from the dashboard) — avoids re-importing on every launch.
        try:
            self.seen = {r: s for r, (_, s, _) in _list_media().items()}
        except Exception as e:  # pragma: no cover
            log.exception("Drive scan failed")
            self.status = f"error: {e}"
            return
        self.status = "watching"
        while True:
            time.sleep(config.WATCH_INTERVAL_SEC)
            try:
                media = _list_media()
            except Exception:
                log.exception("Drive scan failed")
                continue
            for root, (label, serial, dtype) in media.items():
                if self.seen.get(root) != serial:
                    self.seen[root] = serial
                    kind = "CD/DVD" if dtype == DRIVE_CDROM else "USB"
                    log.info("New %s in %s (%s)", kind, root, label)
                    self.on_new_media(root, f"{kind} {root} — {label}")
            for root in list(self.seen):
                if root not in media:
                    del self.seen[root]

    def current_media(self):
        if sys.platform != "win32":
            return []
        try:
            return [{"root": r, "label": l, "type": "CD/DVD" if t == DRIVE_CDROM else "USB"}
                    for r, (l, _, t) in _list_media().items()]
        except Exception:
            return []
