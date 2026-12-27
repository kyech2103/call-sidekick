"""설명에 쓴 웹 페이지를 실제로 열어, 근거가 된 줄에 표시한 화면을 찍는다.

AI가 쓴 글만 보여 주면 듣는 사람이 믿기 어렵다. 어느 페이지의 어느 줄인지 함께 보여 준다.
PC에 있는 엣지나 크롬을 빈 프로필로, 창 없이 켜므로 쓰는 사람의 로그인과 방문 기록은 화면에 나오지 않는다."""
import asyncio
import base64
import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import aiohttp

from brain import die_with_us

log = logging.getLogger("proof")
WINDOW = 1100, 760
WIDTH, HEIGHT = 640, 440  # 표시한 줄 둘레만 오려야 옆 칸에 작게 떠도 글자가 읽힌다
# 근거가 된 줄을 찾아 화면 가운데로 옮기고 표시한다. 위를 덮는 광고, 쿠키 안내, 붙박이 메뉴는 걷어낸다
MARK = """(numbers, words) => {
  for (const e of document.querySelectorAll('body *')) {
    const p = getComputedStyle(e).position;
    if (p === 'fixed' || p === 'sticky') e.style.setProperty('display', 'none', 'important');
  }
  for (const e of document.querySelectorAll('iframe, ins')) e.style.setProperty('visibility', 'hidden', 'important');
  const plain = t => t.replace(/[,\\s]/g, '').toLowerCase();
  let best = null, top = 0;
  for (const e of document.querySelectorAll('tr, dt, dd, li, p, h1, h2, h3, h4, td, div, span')) {
    const raw = e.innerText || '';
    if (!raw || raw.length > 400) continue;
    const box = e.getBoundingClientRect();
    if (box.width < 60 || box.height < 10 || box.height > 420) continue;
    const t = plain(raw), digits = new Set(raw.replace(/,/g, '').match(/\\d+/g) || []);
    const hit = 3 * numbers.filter(n => digits.has(n)).length + words.filter(w => t.includes(w)).length;
    const score = hit - raw.length / 800;
    if (hit && score > top) { top = score; best = e; }
  }
  const enough = numbers.length ? 3 : 2;
  if (!best || top < enough - .5) return false;
  window.sidekickRow = best;
  best.style.setProperty('outline', '5px solid #ff9d1c', 'important');
  best.style.setProperty('outline-offset', '4px', 'important');
  best.style.setProperty('background', '#fff3c4', 'important');
  best.style.setProperty('color', '#111', 'important');
  best.scrollIntoView({ block: 'center' });
  return true;
}"""
# 옮기는 동안 늦게 뜬 그림이 줄을 밀어내기도 해서, 잠시 뒤 자리를 다시 잰다. 줄이 틀 안에 없으면 찍지 않는다
FRAME = """() => {
  const best = window.sidekickRow; best.scrollIntoView({ block: 'center' });
  const at = best.getBoundingClientRect(), clamp = (v, most) => Math.max(0, Math.min(v, most));
  const w = Math.max(%d, Math.min(at.width + 48, innerWidth)), h = w * %d / %d;  // 넓은 줄은 잘리지 않게 넓게 찍는다
  const x = at.width + 48 >= w ? at.left - 24 : at.left + at.width / 2 - w / 2;
  if (!at.height || at.top < 0 || at.top + Math.min(at.height, 60) > innerHeight) return null;
  return { x: clamp(x, innerWidth - w) + scrollX, y: clamp(at.top + at.height / 2 - h / 2, innerHeight - h) + scrollY, width: w, height: h, scale: 1 };
}""" % (WIDTH, HEIGHT, WIDTH)
CLOSED = re.compile(r"로그인|sign in|log in|captcha|access denied|just a moment|403|차단", re.I)


class Tab:
    """크롬 개발자 도구 규약으로 창 하나를 다룬다."""

    def __init__(self, ws):
        self.ws, self.n, self.session, self.loaded = ws, 0, None, False

    async def __call__(self, method, **params):
        self.n += 1
        mine = self.n
        await self.ws.send_json({"id": mine, "method": method, "params": params, **({"sessionId": self.session} if self.session else {})})
        while True:
            answer = await self._next()
            if answer.get("id") == mine:
                if "error" in answer:
                    raise RuntimeError(f"{method}: {answer['error'].get('message')}")
                return answer["result"]

    async def _next(self):
        m = await self.ws.receive()
        if m.type != aiohttp.WSMsgType.TEXT:
            raise ConnectionError("브라우저가 닫힘")
        answer = json.loads(m.data)
        self.loaded = self.loaded or answer.get("method") == "Page.loadEventFired"
        return answer

    async def wait_load(self, seconds):
        try:
            async with asyncio.timeout(seconds):
                while not self.loaded:
                    await self._next()
        except TimeoutError:
            pass  # 광고가 늦게 와도 글은 이미 떠 있다


async def shoot(exe, url, said, seconds=12):
    """exe(엣지나 크롬)로 url을 열어 said에 가장 가까운 줄을 표시한 JPEG. 그 줄이 페이지에 없으면 None (엉뚱한 화면을 근거라고 보여 주지 않는다)."""
    numbers = list(dict.fromkeys(re.findall(r"\d+", said.replace(",", ""))))
    words = [w.lower() for w in dict.fromkeys(re.findall(r"[가-힣A-Za-z]{2,}", said))]
    folder = tempfile.mkdtemp(prefix="call-sidekick-proof-")
    process = job = None
    try:
        process = subprocess.Popen(
            [exe, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={folder}", "--mute-audio", "--no-first-run",
             "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-gpu", "--deny-permission-prompts",
             "--window-size=%d,%d" % WINDOW, "--lang=ko-KR", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        job = die_with_us(process)
        async with asyncio.timeout(seconds):
            port = Path(folder, "DevToolsActivePort")
            while True:
                try:
                    lines = port.read_text().split("\n")
                    if len(lines) >= 2 and lines[1]:
                        number, path = lines[:2]
                        break
                except OSError:
                    pass
                await asyncio.sleep(0.05)
            async with aiohttp.ClientSession() as http, http.ws_connect(f"ws://127.0.0.1:{number}{path}", max_msg_size=0) as ws:
                tab = Tab(ws)
                target = (await tab("Target.createTarget", url="about:blank"))["targetId"]
                tab.session = (await tab("Target.attachToTarget", targetId=target, flatten=True))["sessionId"]
                await tab("Page.enable")
                await tab("Emulation.setDeviceMetricsOverride", width=WINDOW[0], height=WINDOW[1], deviceScaleFactor=1.5, mobile=False)
                tab.loaded = False
                await tab("Page.navigate", url=url)
                await tab.wait_load(5)
                title = str((await tab("Runtime.evaluate", expression="document.title", returnByValue=True))["result"].get("value") or "")
                ask = f"({MARK})({json.dumps(numbers)}, {json.dumps(words, ensure_ascii=False)})"
                found = (await tab("Runtime.evaluate", expression=ask, returnByValue=True))["result"].get("value")
                if not found or CLOSED.search(title):
                    return None
                await asyncio.sleep(0.4)
                frame = (await tab("Runtime.evaluate", expression=f"({FRAME})()", returnByValue=True))["result"].get("value")
                if not frame:
                    return None
                return base64.b64decode((await tab("Page.captureScreenshot", format="jpeg", quality=82, clip=frame))["data"])
    except (OSError, ValueError, RuntimeError, ConnectionError, TimeoutError, aiohttp.ClientError) as e:
        log.warning("출처 화면을 찍지 못함 %s: %r", url[:80], e)
        return None
    finally:
        if process or job:
            await asyncio.to_thread(_shut, process, folder, job)


def _shut(process, folder, job=None):
    if process:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            pass
    if job and os.name == "nt":
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(job))
    shutil.rmtree(folder, ignore_errors=True)
