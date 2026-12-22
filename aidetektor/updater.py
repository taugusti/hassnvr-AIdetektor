"""Auto-update: once a day (default 04:30) compare the installed commit with the newest on GitHub
and run the update job if they differ."""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from datetime import datetime

LOG = logging.getLogger("updater")
REPO = "taugusti/hassnvr-AIdetektor"


def latest_commit(branch: str = "main") -> str:
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/commits/{branch}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "hassnvr-aidetektor"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["sha"]


def installed_commit(root) -> str:
    p = root / "installed_commit.txt"
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


class AutoUpdater(threading.Thread):
    def __init__(self, cfg, start_update):
        super().__init__(daemon=True, name="autoupdate")
        self.cfg = cfg
        self.start_update = start_update          # callable(branch) -> dict
        self.last_check = None
        self.last_result = ""

    def settings(self) -> dict:
        au = self.cfg.data.get("auto_update") or {}
        return {"enabled": bool(au.get("enabled", False)), "time": str(au.get("time", "04:30")),
                "branch": str(au.get("branch", "main"))}

    def check(self, force: bool = False) -> dict:
        s = self.settings()
        self.last_check = datetime.now().isoformat(timespec="seconds")
        try:
            new = latest_commit(s["branch"])
        except Exception as exc:  # noqa: BLE001
            self.last_result = f"kunne ikke spørge GitHub: {exc}"
            return {"ok": False, "error": self.last_result}
        cur = installed_commit(self.cfg.root)
        if new == cur and not force:
            self.last_result = f"nyeste version kører allerede ({cur[:7]})"
            return {"ok": True, "update": False, "installed": cur[:7], "latest": new[:7]}
        LOG.info("new version %s (installed %s) – updating", new[:7], cur[:7] or "?")
        res = self.start_update(s["branch"])
        self.last_result = f"opdatering startet til {new[:7]}: {res}"
        return {"ok": True, "update": True, "installed": cur[:7], "latest": new[:7], "job": res}

    def run(self) -> None:
        done_today = None
        while True:
            time.sleep(60)
            s = self.settings()
            if not s["enabled"]:
                continue
            now = datetime.now()
            if now.strftime("%H:%M") == s["time"] and done_today != now.date():
                done_today = now.date()
                self.check()

    def status(self) -> dict:
        return {**self.settings(), "installed": installed_commit(self.cfg.root)[:7],
                "last_check": self.last_check, "last_result": self.last_result}
