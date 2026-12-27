"""비서가 일하는 브라우저 화면을 공유 화면에 실시간으로 내보내는 부분.

live.mjs가 ego-browser 안에서 워커의 작업 공간("call-<시작 시각>-<카드 id>")을 보고 화면을 보내 준다.
받은 그림은 메모리에만 두고 통화가 끝나면 없어진다. 가려야 할 화면은 live.mjs가 그림을 보내지 않는다.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

IDLE = 15  # 이만큼 화면이 그대로면 새 화제에 큰 자리를 내준다
READ = 12  # 답이 막 펼쳐졌으면 이만큼은 다른 작업 화면이 밀어내지 않는다
SHOTS = 6
PASSING = 4  # 새 주소가 뜬 지 이만큼 안에 같은 곳의 다른 주소로 바뀌면, 앞의 것은 불러오는 중이던 화면이다
VOICE_OFF = re.compile(r"(작업|비서|브라우저|실시간)\s*(화면|창)?[^.?!]{0,8}(꺼|끄|가려|가리|내려|숨겨|치워)")
VOICE_ON = re.compile(r"(작업|비서|브라우저|실시간)\s*(하는\s*거|화면|창)[^.?!]{0,10}(보여|켜|띄워|올려)")
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def site_of(url):
    return (urlparse(url).hostname or "").removeprefix("www.")


class Live:
    """카드마다 지금 화면(frame)과 지나온 페이지의 마지막 모습(shots). 큰 자리에 띄울 카드(main)를 고른다."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.cards = {}  # 카드 id -> {jpg, n, url, title, at, hidden, shots, pointer, masks, ended}
        self.main = None
        self.on = True  # 사용자가 끄면 False
        self.reading = 0.0  # 이때까지 답을 읽는 중
        self.chose_topic = False  # 사용자가 직접 다른 주제를 골랐다. 자동으로 뺏지 않는다

    def take(self, cid, meta, jpg):
        """화면 한 장을 받는다. 보여 줄 것이 바뀌었으면 True."""
        c = self.cards.setdefault(cid, {"jpg": b"", "n": 0, "url": "", "title": "", "at": self.clock(), "hidden": "", "shots": {},
                                        "x": -1, "y": -1, "clicks": 0, "masks": [], "w": 1280, "h": 800, "ended": False})
        if meta.get("same"):
            return False
        if meta.get("ended"):
            changed, c["ended"] = not c["ended"], True
            return changed
        c["ended"] = False
        if meta.get("hidden"):
            changed = c["hidden"] != meta["hidden"]
            c.update(hidden=str(meta["hidden"]), jpg=b"")
            return changed
        c.update({k: meta[k] for k in ("url", "title", "x", "y", "clicks", "w", "h", "masks") if k in meta}, hidden="")
        if jpg:
            c["n"] += 1
            c.update(jpg=jpg, at=self.clock())
            key = c["url"].split("#")[0]
            old = c["shots"].pop(key, None)  # 같은 페이지는 마지막 모습만
            # 네이버 지도처럼 불러오는 동안과 다 불러온 뒤의 주소가 다른 곳이 있다. 잠깐 스친 화면은 남기지 않는다
            if (last := next(reversed(c["shots"]), None)) and last.split("?")[0] == key.split("?")[0]:
                if self.clock() - c["shots"][last]["since"] < PASSING:
                    del c["shots"][last]
            c["shots"][key] = {"since": old["since"] if old else self.clock(), "jpg": jpg, "url": c["url"], "title": c["title"], "masks": c["masks"], "w": c["w"], "h": c["h"]}
            while len(c["shots"]) > 12:
                c["shots"].pop(next(iter(c["shots"])))
            self.offer(cid)
        return True

    def offer(self, cid):
        """움직이기 시작한 작업 화면에 큰 자리를 줄지. 이미 다른 작업이 움직이고 있으면 그대로 둔다."""
        if not self.on or self.chose_topic or self.main == cid or self.clock() < self.reading:
            return
        now = self.cards.get(self.main)
        if now is None or now["ended"] or self.clock() - now["at"] > IDLE / 3:
            self.main = cid

    def yield_to_topic(self):
        """새 화제가 나왔다. 작업 화면이 한참 멈춰 있으면 자리를 내준다."""
        self.chose_topic = False
        if self.main and self.clock() - self.cards[self.main]["at"] > IDLE:
            self.main = None

    def pick(self, cid):
        self.main = cid if cid in self.cards else None
        self.chose_topic = self.main is None
        if self.main:
            self.on = True

    def switch(self, on):
        self.on, self.chose_topic = on, False
        if not on:
            self.main = None

    def finish(self, cid):
        """카드가 끝났다. 큰 자리에 있었는지 알려 주고 실시간 목록에서 뺀다. 지나온 페이지는 남긴다."""
        was = self.main == cid
        if was:
            self.main, self.reading = None, self.clock() + READ
        if cid in self.cards:
            self.cards[cid]["ended"] = self.cards[cid]["done"] = True
        return was

    def proof(self, cid, sources=()):
        """답 옆에 붙일, 실제로 열어 본 페이지들. 출처로 적은 페이지가 먼저다."""
        shots = list(self.cards.get(cid, {}).get("shots", {}).values())
        cited = {s["url"].split("#")[0].rstrip("/") for s in sources}
        bare = lambda url: url.split("#")[0].rstrip("/")
        shots = [s for _, s in sorted(enumerate(shots), key=lambda p: (not {bare(p[1]["url"]), bare(p[1]["url"].split("?")[0])} & cited, -p[0]))]
        return shots[:SHOTS]

    def view(self, title_of):
        items = []
        for cid, c in self.cards.items():
            if c.get("done") or not (c["n"] or c["hidden"]) or not self.on:
                continue
            items.append({"id": cid, "title": title_of(cid), "site": site_of(c["url"]), "page": c["title"], "n": c["n"], "hidden": c["hidden"],
                          "x": c["x"], "y": c["y"], "clicks": c["clicks"], "w": c["w"], "h": c["h"], "masks": c["masks"]})
        return {"type": "live", "on": self.on, "main": self.main if any(i["id"] == self.main for i in items) else None, "items": items}


class Watcher:
    """live.mjs를 필요할 때만 켜 둔다. ego가 꺼져 있으면 켜지 않는다."""

    def __init__(self, prefix):
        self.prefix, self.proc, self.tried, self.busy = prefix, None, 0.0, 0.0

    @staticmethod
    def ego_running():
        if os.name != "nt":
            return True
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq ego.exe", "/NH"], capture_output=True, text=True, errors="replace", creationflags=QUIET)
        return "ego.exe" in out.stdout

    async def tend(self, working, url, token):
        now = time.monotonic()
        if working:
            self.busy = now
        running = self.proc and self.proc.poll() is None
        if running and now - self.busy > 60:
            self.close()
        if running or not working or now - self.tried < 3:
            return
        self.tried = now
        exe = shutil.which("ego-browser")
        if exe and await asyncio.to_thread(self.ego_running):
            await asyncio.to_thread(self._start, exe, url, token)

    def _start(self, exe, url, token):
        config = json.dumps({"url": url, "token": token, "prefix": self.prefix})
        script = f"const CFG = {config};\n" + Path(__file__).with_name("live.mjs").read_text("utf-8")
        self.proc = subprocess.Popen([exe, "nodejs"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=QUIET)
        self.proc.stdin.write(script.encode("utf-8"))
        self.proc.stdin.close()

    def close(self):
        if self.proc and self.proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True, creationflags=QUIET)
            else:
                self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        for left in Path(tempfile.gettempdir()).glob(f"sidekick-live-{self.prefix}-*.png"):  # 도중에 멈추면 마지막 한 장이 남는다
            left.unlink(missing_ok=True)


def read_meta(header):
    meta = json.loads(unquote(header or "{}"))
    return meta if isinstance(meta, dict) else {}
