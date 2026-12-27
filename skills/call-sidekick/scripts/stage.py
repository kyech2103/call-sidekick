"""공유 화면: 본체(app.py)의 자료 화면을 비서 데몬 안에서 돌린다.

통화하는 사람들이 함께 보는 창이다. 대화에 나온 것의 사진·영상·지도·비교표를 바로 띄운다.
비서가 웹에서 일하기 시작하면 그 브라우저 화면이 실시간으로 큰 자리에 나온다(live.py). 듣는 사람이 과정을 직접 보고 믿을 수 있게.
끝나면 답과 함께 실제로 열어 본 페이지가 남고, 옆 칸에는 답이 한 줄로 쌓인다.
전사와 조건 같은 내부 기록은 작업 보드(voice_feed의 HUD)에만 둔다.
마이크, 음성 인식, 판별 모델은 데몬이 쓰는 것을 함께 쓴다.
"""
import asyncio
import json
import logging
import re
import secrets
import sys
import threading
from urllib.parse import urlparse

from live import VOICE_OFF, VOICE_ON, Live, Watcher, read_meta, site_of

TASK_WORDS = re.compile(r"\s*(정보\s*)?(조사|검색|찾기|찾아보기|확인|계산|비교|정리|준비)$")


SHOW_ME = re.compile(r"(크게|화면에|다시|결과)[^.?!]{0,12}(보여|띄워|띄우|펼쳐|봐\s*봐|보자)|(띄워|펼쳐)\s*(줘|봐|보자)")


def asked_answer(text, answers):
    """"숙소 비교 크게 띄워 줘"처럼 말로 답을 펼칠 때 무엇을 말하는지. 없으면 None."""
    if not SHOW_ME.search(text):
        return None
    said = {w[:2] for w in re.findall(r"[0-9A-Za-z가-힣]{2,}", SHOW_ME.sub(" ", text))}
    scored = [(len(said & {w[:2] for w in re.findall(r"[0-9A-Za-z가-힣]{2,}", a["title"])}), -i, a["id"]) for i, a in enumerate(answers)]
    best = max(scored, default=(0, 0, None))
    if best[0]:
        return best[2]
    return answers[0]["id"] if answers and re.search(r"비서|결과|답", text) else None


def subject(card):
    """작업 이름("해운대 숙소 검색")이 아니라 화면 제목("해운대 숙소")."""
    show = card["payload"].get("show")
    named = show.get("title") if isinstance(show, dict) else ""
    return str(named or TASK_WORDS.sub("", card["title"]) or card["title"])[:60]


def answers_of(cards):
    """옆 칸에 나갈 답. 내용이 있는 것만, 새것부터."""
    out = []
    for c in reversed(cards):
        line = c["payload"].get("headline")
        if line and c["status"] in ("running", "done"):
            out.append({"id": c["id"], "title": subject(c), "text": str(line), "checking": c["status"] == "running"})
    return out[:5]


def board_of(card):
    """작업 카드의 내용을 화면 설명판으로."""
    p, kind = card["payload"], card["card_type"]
    if kind == "table" and p.get("rows"):
        return {"layout": "table", "headers": p.get("headers") or [], "rows": p["rows"][:8]}
    items = p.get("items") or []
    if kind == "calc" and items:
        rows = [{"name": str(i.get("label", "")), "text": " · ".join(str(x) for x in (i.get("value", ""), i.get("note", "")) if x)}
                for i in items if isinstance(i, dict)]
        if p.get("total"):
            rows.append({"name": "합계", "text": str(p["total"])})
        return {"layout": "facts", "items": rows[:8]} if rows else None
    lines = [i.get("text") or i.get("title") or "" for i in items if isinstance(i, dict)] or p.get("bullets") or ([p["text"]] if p.get("text") else [])
    lines = [str(x) for x in lines if x]
    return {"layout": "list", "items": [{"name": "", "text": x} for x in lines[:8]]} if lines else None


LOOK_UP = re.compile(r"(찾아|알아|검색해|조사해|비교해|봐)\s?(봐|줘|주라|달라)")


class Stage:
    """데몬 스레드들과 본체 화면(asyncio)을 잇는다."""

    def __init__(self, repo, runtime, gate=None, board_url=""):
        self.repo, self.runtime, self.gate, self.board_url = str(repo), runtime, gate, board_url
        self.token = secrets.token_urlsafe(18)
        self.url = ""
        self.error = ""
        self.loop = None
        self.app = None
        self.ready = threading.Event()

    def start(self, timeout=40):
        threading.Thread(target=self._run, daemon=True, name="stage").start()
        self.ready.wait(timeout)
        return self.url

    def _run(self):
        try:
            asyncio.run(self._main())
        except Exception as e:  # 공유 화면이 안 떠도 비서는 계속 듣는다
            self.error = f"{type(e).__name__}: {e}"
            print(f"[stage] 공유 화면을 열지 못함: {self.error}", file=sys.stderr, flush=True)
        finally:
            self.ready.set()

    def hear(self, who, text, again=False):
        if self.app and self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.app.heard, who, text, again)

    async def _main(self):
        if self.repo not in sys.path:
            sys.path.insert(0, self.repo)
        for noisy in ("httpx", "httpx2", "primp", "ddgs"):
            logging.getLogger(noisy).setLevel(logging.ERROR)
        import app as base
        from aiohttp import web
        from brain import Brain
        from media import Media

        outer, runtime = self, self.runtime

        class SharedApp(base.App):
            def __init__(self):
                super().__init__()
                self.captures = runtime.captures  # 소리는 데몬이 듣는다
                self.ai, self.news["on"] = "sidekick", False
                self.made = {}  # 비서 카드 (id, 고친 때) -> 화면 카드
                self.told = None
                self.live, self.watcher, self.finished = Live(), Watcher(runtime.space), {}

            def heard(self, who, text, again):
                if (off := VOICE_OFF.search(text)) or VOICE_ON.search(text):
                    self.live.switch(not off)
                    asyncio.ensure_future(self.send_live())
                    return
                if (cid := asked_answer(text, (self.told or {}).get("items", []))):
                    asyncio.ensure_future(self.open_answer(cid))
                    return
                self.hear(who, text, again)

            @staticmethod
            def ai_choices():
                return [("sidekick", "비서와 함께 쓰는 중")]

            def status(self):
                self.paused = runtime.paused
                return {**super().status(), "board_url": outer.board_url}

            def show(self, plan):
                self.live.yield_to_topic()
                super().show(plan)
                asyncio.ensure_future(self.send_live())

            def maybe_reply(self, brain, older, latest, result):
                if LOOK_UP.search(" ".join(text for _, text in latest)):  # 찾아 달라는 부탁은 비서가 맡는다. 같은 일을 두 번 하지 않는다
                    return False
                return super().maybe_reply(brain, older, latest, result)

            def title_of(self, cid):
                with runtime.cond:
                    card = runtime.cards.get(cid)
                    return subject(card) if card else cid

            async def send_live(self):
                await self.send(self.live.view(self.title_of))

            async def frame(self, request):
                """live.mjs가 보낸 화면 한 장."""
                if request.query.get("token") != outer.token:
                    raise web.HTTPForbidden()
                if runtime.stopping:
                    raise web.HTTPGone()
                meta = read_meta(request.headers.get("x-live"))
                space = str(meta.pop("space", ""))
                cid = space.removeprefix(runtime.space + "-")
                with runtime.cond:
                    card = runtime.cards.get(cid)
                    working = bool(card) and card["status"] == "running"
                if space and working and self.live.take(cid, meta, await request.read()):
                    await self.send_live()
                return web.Response(text="ok")

            async def shot(self, request):
                """지금 화면(/live/a1) 또는 지나온 페이지(/live/a1/2)."""
                if request.query.get("token") != outer.token:
                    raise web.HTTPForbidden()
                cid, k = request.match_info["cid"], request.match_info.get("k")
                if k is None:
                    jpg = self.live.cards.get(cid, {}).get("jpg")
                else:
                    shots = self.finished.get(cid, [])
                    jpg = shots[int(k)]["jpg"] if int(k) < len(shots) else None
                if not jpg:
                    raise web.HTTPNotFound()
                return web.Response(body=jpg, content_type="image/png", headers={"Cache-Control": "no-store"})

            async def command(self, m):
                kind = m.get("type")
                if kind == "live":
                    if "on" in m:
                        self.live.switch(bool(m["on"]))
                    else:
                        self.live.pick(m.get("id"))
                    await self.send_live()
                    return
                if kind in ("history", "search", "answer") and self.live.main:  # 사람이 다른 것을 골랐다
                    self.live.pick(None)
                    await self.send_live()
                if kind == "pause":
                    runtime.set_paused(bool(m["value"]))
                    self.unseen = 0
                    self.fresh.clear()
                elif kind == "answer":
                    await self.open_answer(str(m["id"]))
                elif kind not in ("ai", "login", "update", "update_on"):
                    await super().command(m)

            async def open_answer(self, cid):
                with runtime.cond:
                    card = runtime.cards.get(cid)
                    card = card and json.loads(json.dumps({k: card[k] for k in ("id", "title", "card_type", "payload", "sources", "updated")}))
                if not card:
                    return
                if self.show_task:
                    self.show_task.cancel()
                show = card["payload"].get("show")
                show = show if isinstance(show, dict) else {}
                sites = list(dict.fromkeys(urlparse(s["url"]).netloc.removeprefix("www.") for s in card["sources"]))[:3]
                board, place = board_of(card), str(show.get("map") or "")[:80]
                title = subject(card)
                old = self.made.get(cid)
                same_ver = bool(old and old.get("_updated") == card["updated"])
                proof = self.finished[cid] = self.live.proof(cid, card["sources"])
                pages = [f"/live/{cid}/{i}" for i in range(len(proof))]
                screen = {
                    "id": self.next_id, "title": title, "prefer": "map" if place and not board else (board or {}).get("layout", "image"),
                    "map": place, "wiki": "", "images": old["images"] if old and (same_ver and old["images"] or not pages) else pages[:], "videos": old["videos"] if same_ver else [], "board": board,
                    "pages": {p: {"site": site_of(s["url"]), "title": s["title"], "masks": s["masks"], "w": s["w"], "h": s["h"]} for p, s in zip(pages, proof)},
                    "summary": {"text": str(card["payload"].get("headline", "")), "sites": sites}, "chips": [], "about": "", "rewritten": 0, "_updated": card["updated"],
                }
                self.next_id += 1
                self.made[cid] = self.card = screen
                self.shown_at = self.clock()
                self.history = [c for c in self.history if c["title"] != title][-11:] + [screen]
                await self.send(self.view())
                if not same_ver or not screen["images"]:
                    self.show_task = asyncio.ensure_future(self.decorate(screen, show))

            async def decorate(self, screen, show):
                """답 옆에 함께 볼 사진과 영상을 붙인다."""
                wanted = show.get("photos")
                wanted = [str(w) for w in wanted if w] if isinstance(wanted, list) else [str(wanted)] if wanted else []
                pages = screen["images"][:]  # 실제로 열어 본 페이지가 먼저다
                links = [w for w in wanted if w.startswith("https://")][:6]
                wanted = [w[:60] for w in wanted if not w.startswith("http")][:3]

                async def publish():
                    if self.card is screen:
                        await self.send(self.view())

                async def pictures():
                    if links:  # 워커가 페이지에서 직접 확인한 사진이 이름으로 찾은 사진보다 정확하다
                        async def shown(paths):
                            screen["images"] = pages + paths[:3 if pages else 6]
                            await publish()
                        await self.media.images(links, shown)
                        if len(screen["images"]) > len(pages):
                            return
                    if pages:
                        return
                    for name in wanted:
                        found = await self.media.look_up({
                            "action": "search", "title": name, "image_query": name, "image_query_en": "", "video_query": name,
                            "wiki": name, "prefer": "image", "about": "", "search": ""})
                        if found:
                            got = []

                            async def ready(paths, got=got):
                                got[:] = paths
                            await self.media.images(found[1], ready)
                            screen["images"] = (screen["images"] + got[:1 if len(wanted) > 1 else 3])[:6]
                            await publish()

                async def clip():
                    if show.get("video"):
                        q = str(show["video"])[:80]
                        screen["videos"] = await self.media.videos(q, [q])
                        await publish()

                for error in await asyncio.gather(pictures(), clip(), return_exceptions=True):
                    if isinstance(error, Exception):
                        base.log.error("답에 붙일 자료를 찾지 못함: %r", error)

            async def answers_loop(self):
                """옆 칸을 비서 카드와 맞춘다. 공유 화면이 아직 비어 있으면 첫 답은 바로 크게 띄운다."""
                while not runtime.stopping:
                    with runtime.cond:
                        cards = [dict(c) for c in runtime.cards.values()]
                    await self.watcher.tend(self.live.on and any(c["status"] == "running" for c in cards), f"http://127.0.0.1:{base.PORT}", outer.token)
                    for c in cards:
                        live = self.live.cards.get(c["id"])
                        if live and not live.get("done") and c["status"] != "running":
                            watched = self.live.finish(c["id"])
                            await self.send_live()
                            if watched and c["status"] == "done":  # 함께 지켜보던 작업의 답은 그 자리에 이어서 펼친다
                                await self.open_answer(c["id"])
                        elif live and live.get("done") and c["status"] == "running":
                            live["done"] = False  # 조건이 바뀌어 다시 시작했다
                    message = {"type": "answers", "items": answers_of(cards), "working": sum(c["status"] == "running" and not c["payload"].get("headline") for c in cards)}
                    if message != self.told:
                        self.told = message
                        await self.send(message)
                        if message["items"] and not self.history and not self.card:
                            await self.open_answer(message["items"][0]["id"])
                    await self.send(self.status())
                    await asyncio.sleep(0.5)

        base.DATA.mkdir(parents=True, exist_ok=True)
        base.RECORD.write_text("", "utf-8")  # 본체와 같이 켤 때마다 새로 쓴다
        self.loop = asyncio.get_running_loop()
        app = SharedApp()
        app.loop, app.media = self.loop, Media()

        async def page(request):
            if request.query.get("token") != self.token:
                raise web.HTTPForbidden()
            return web.FileResponse(base.ROOT / "web" / "index.html")

        async def socket(request):
            if request.query.get("token") != self.token:
                raise web.HTTPForbidden()
            app.told = None  # 새로 연 창에도 옆 칸과 작업 화면을 보낸다
            asyncio.get_running_loop().call_later(0.3, lambda: asyncio.ensure_future(app.send_live()))
            return await app.ws(request)

        server = web.Application(client_max_size=8 * 1024 * 1024)
        server.router.add_get("/", page)
        server.router.add_get("/ws", socket)
        server.router.add_get("/img/{key}", app.image)
        server.router.add_post("/live/frame", app.frame)
        server.router.add_get("/live/{cid}", app.shot)
        server.router.add_get(r"/live/{cid}/{k:\d+}", app.shot)
        runner = web.AppRunner(server, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base.PORT = runner.addresses[0][1]  # 다른 웹사이트가 붙지 못하게 하는 Origin 검사가 이 값을 쓴다
        brain = None
        try:
            if self.gate is not None:  # 판별 서버를 함께 쓴다. 두 번째 모델을 띄우지 않는다
                brain = Brain(None, None)
                brain.base = self.gate.base
                await brain.start(None)
                app.brain = brain
            self.app = app
            self.url = f"http://127.0.0.1:{base.PORT}/?token={self.token}"
            self.ready.set()
            loops = [asyncio.create_task(app.think_loop()), asyncio.create_task(app.answers_loop())]
            await asyncio.wait(loops, return_when=asyncio.FIRST_COMPLETED)
            for t in loops:
                t.done() and t.result()
                t.cancel()
        finally:
            app.watcher.close()
            if brain:
                await brain.close()
            await app.media.close()
            await runner.cleanup()
