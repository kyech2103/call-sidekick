"""통화 사이드킥(자료화면 모드): 통화 내용을 듣고 지금 주제의 이미지와 영상을 브라우저 창에 띄운다.

소리(audio) → 글자(stt) → 주제 판단(brain) → 자료 검색(media) → 화면(web/index.html)
"""
import argparse
import asyncio
import ctypes
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import unicodedata
from collections import deque
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote, urlsplit

from aiohttp import WSMsgType, web

import update
from agent import AGENTS, AgentBrain, AgentError
from audio import Capture, list_devices
from brain import BOARD_HOW, CHANGING, MY_WORDS, Brain, keep_heard_models, newest
from media import Media, open_address
from proof import HEIGHT, WIDTH, shoot
from stt import Transcriber

ROOT = Path(__file__).parent
DATA = Path.home() / ".call-sidekick"  # 짧은 경로여야 한다. 윈도우 260자 제한에 걸리면 DLL이 안 열린다
SETTINGS = DATA / "settings.json"
PORT = 8790


def locate(variable, *places):
    """환경 변수로 지정한 곳, 없으면 places 중 실제로 있는 첫 번째 곳."""
    if os.environ.get(variable):
        return os.environ[variable]
    return str(next((p for p in places if Path(p).exists()), places[0]))


SERVER_EXE = locate("CALL_SIDEKICK_LLAMA", DATA / "llama.cpp" / "llama-server.exe", r"C:\llm\llama.cpp\llama-server.exe")
MODEL = locate("CALL_SIDEKICK_MODEL", DATA / "gemma-4-12b-it-Q4_K_M.gguf", r"C:\models\gemma-4-12b-it-GGUF\gemma-4-12b-it-Q4_K_M.gguf")
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]

CONTEXT_SECONDS = 120  # 판단할 때 돌아보는 대화 길이
CONTEXT_LINES = 14
REFINE_GAP = 6  # 같은 주제 안의 세부 전환은 이 간격보다 자주 하지 않는다
SIBLING_GAP = 12
BOARD_GAP = 30  # 읽는 중에 설명판이 자꾸 바뀌지 않게 한다
COMMON_GAP = 15  # 물이나 라면처럼 다들 아는 것의 사진은 화면이 한참 그대로일 때만 띄운다. 환율처럼 설명이 필요한 것은 예외

HOLD = 30  # 한마디로 나온 화제가 이만큼 안에 다시 이어지지 않으면 스쳐 간 말로 본다
LONG_TALK = {"specific": 12, "common": 30}  # 이보다 길게 얘기했으면 한 번 만에 중심 화제로 인정한다 (글자 수). 흔한 말은 더 깐깐하게 본다
ASKING = re.compile(r"뭐야|뭐냐|뭔데|뭐지|뭐임|뭔지|무슨 뜻|들어봤|들어 봤|모르겠|몰라\?|알아\?|찾아봐|찾아 봐|보여줘|보여 줘")
AGENT_REST = 30  # 에이전트가 실패하면 이만큼 쉬었다가 다시 묻는다
FACT = re.compile(r"얼마(?!나 \S+(?:던지|는지))|몇\s?(?:명|인|시|년|살|개|번|미터|키로|분|만)|언제|며칠|어디서")  # 값을 직접 묻는 말. 한마디뿐이어도 바로 답을 띄운다
QUESTION = re.compile(r"\?|얼마|몇\s?[가-힣]|언제|어디|누가|누구|왜 |어떻게|어떤|뭐가|무슨|되나|맞나|인가|일까|궁금")
# "아까 그거 다시 보여줘", "사진으로 보여줘"처럼 화면을 다루는 말. AI에게 묻지 않고 바로 따른다
SHOW_ME = re.compile(r"(보여|띄워|틀어|바꿔|돌려|열어)\s?(줘|주라|주세요|봐|놔|줄래)|돌아가\s?(자|줘)|가\s?보자")
AGAIN = re.compile(r"아까|방금|이전|전에|앞에|다시|도로")
VIEWS = [("video", r"동?영상"), ("map", r"지도"), ("photo", r"사진"), ("board", r"설명|표(?=로|\s|$)")]
FILLER = re.compile(
    r"아까|방금|이전|전에|앞에|다시|도로|하던|봤던|보던|나온|말한|얘기|이거|그거|저거|거기|이걸|그걸|화면|동?영상|사진|지도|설명|다음|다른|크게|한\s?번|"
    r"보여|띄워|틀어|바꿔|돌려|열어|돌아가|주라|주세요|줄래|가\s?보자|보자|잠깐|그냥|이제|야|아|어|좀|그|저|표|거|것|줘|봐|놔|자|으로|로|를|을|은|는|이|가|도|의|에"
)
SOLID = re.compile(r"[가-힣A-Za-z0-9]")  # 공백, 기호, ㅋㅋ을 뺀 글자
WHO = {"me": "나", "others": "상대"}
log = logging.getLogger("app")
RECORD = DATA / "화면기록.txt"  # 지난 통화가 어땠는지 볼 수 있게 화면 제목과 결과만 적는다. 대화 글과 음성은 적지 않고, 켤 때마다 새로 쓴다


def record(result, title, seconds=None):
    try:
        with RECORD.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {result} {title}" + (f" ({seconds:.1f}초)\n" if seconds else "\n"))
    except OSError:
        pass


def same_topic(old, new):
    """"카파도키아 열기구" → "카파도키아 열기구 가격"처럼 말만 덧붙은 것은 같은 주제로 본다.
    한 단어짜리 이름은 다르다. "피자" → "피자라면", "파인애플 피자"는 새로 보여 줄 것이 있다."""
    if (" vs " in old) != (" vs " in new):  # 하나를 얘기하다 둘을 견주기 시작하면 새로 보여 줄 것이 있다
        return False
    a, b = ("".join(SOLID.findall(t)).lower() for t in (old, new))
    if b in a or new.lower().startswith(old.lower() + " ") or a in b and " " in old:
        return True
    return SequenceMatcher(None, *(unicodedata.normalize("NFD", t) for t in (a, b))).ratio() >= 0.85  # 밴쿠버, 벤쿠버


# "게임 내 절벽 위치", "디스코드 서버"처럼 검색해도 얻을 것이 없는 제목. "오징어 게임" 같은 진짜 이름은 걸리지 않아야 한다
VAGUE = re.compile(r"^(게임|방송|통화|친구)( 내| 속| 안| 중)?\s|^(게임|방송|통화|친구|서버|유튜버|연예인|이사)$|\s(서버|위치|회의|목표|설정|닮은꼴( 연예인)?|읽기|계산|고민|콘텐츠|메뉴|경험|결과|수리)$|[가-힣]{2}님$")


def is_vague(result):
    """이름이 아니라 상황을 뭉뚱그린 제목인지. 위키백과에 그 이름의 문서가 있다고 보면 믿는다 ("게임 오브 스론즈")."""
    title = result["title"].strip()
    if title.lower() in ("", "none", "null", "없음"):  # AI가 제목 대신 "없음"이라고 쓴 것
        return True
    return bool(VAGUE.search(title)) and result.get("wiki") != title


def is_central(result, talk, held, now):
    """한마디 툭 나온 말이 아니라 실제로 얘기하는 화제인지. held는 (직전에 미뤄 둔 판단, 시각)."""
    if len(SOLID.findall(talk)) >= LONG_TALK[result.get("kind", "specific")] or ASKING.search(talk) or FACT.search(talk):
        return True
    if not held or now - held[1] > HOLD:
        return False
    # "아이폰 vs 갤럭시" 다음의 "아이폰 17 vs 갤럭시 S25"처럼 이름이 조금 달라도 이어진 얘기다
    before, title = held[0]["title"].lower(), result["title"].lower()
    return same_topic(before, title) or any(len(w) >= 2 and w != "vs" and w in before for w in title.split())


def worth_changing(current, result, shown_for):
    """이미 떠 있는 것과 사실상 같은 화면으로 또 바꾸지 않는다."""
    if same_topic(current, result["title"]):
        return False
    if result["kind"] == "common" and result["prefer"] in ("image", "video") and shown_for < COMMON_GAP:
        return False
    # "RTX 3080 Ti" → "RTX 3090"처럼 이름이 반 넘게 겹치면 비슷한 화면이라, 볼 시간을 준 다음에 바꾼다
    words = set(result["title"].lower().split())
    if "vs" not in words and len(words) > 1 and len(words & set(current.lower().split())) * 2 >= len(words) and shown_for < SIBLING_GAP:
        return False
    return result["action"] == "switch" or shown_for >= REFINE_GAP


def goes_stale(plan):
    """AI가 외운 내용으로 설명하면 낡거나 틀리기 쉬운 주제인지. 가격과 사양, 해마다 바뀌는 값, AI가 모르는 새 이름."""
    return not plan["made"]["summary"] or plan["prefer"] in ("facts", "compare") or bool(CHANGING.search(f"{plan['title']} {plan['image_query']} {plan['about']}"))


def best_basis(made, read):
    """설명판의 줄이 가장 많이 적혀 있는 문서와, 그 문서에서 표시할 줄. 숫자가 맞는 문서가 없으면 None."""
    rows = [" ".join(v for k, v in i.items()) for i in made["items"]]
    numbers = lambda t: set(re.findall(r"\d+", t.replace(",", "")))
    best, top = None, 0
    for page in read:
        there = numbers(page["text"])
        held = [r for r in rows if numbers(r) and numbers(r) <= there]
        if len(held) > top:
            best, top = (page["url"], max(held, key=lambda r: len(numbers(r)))), len(held)
    return best


def screen_order(text, titles, current):
    """화면을 다루는 말이면 ("back", 지나간 화면 번호)나 ("view", 보는 방식). 다른 할 말이 섞였으면 None을 돌려줘 AI가 판단하게 한다.
    titles는 오래된 것부터, current는 지금 화면의 번호."""
    if not SHOW_ME.search(text) or len(SOLID.findall(text)) > 34:
        return None
    flat = lambda t: "".join(SOLID.findall(t)).lower()
    rest = " ".join(re.sub(r"[^가-힣A-Za-z0-9 ]", " ", text).lower().split())
    named = None
    for i in reversed(range(len(titles))):
        words = [w for w in titles[i].lower().split() if len(w) >= 2 and w != "vs"]
        if words and (flat(titles[i]) in flat(rest) or all(w in rest for w in words) or len(words) > 1 and words[-1] in rest.split()):
            named = i
            for w in words:
                rest = rest.replace(w, " ")
            rest = " ".join(rest.split()).replace(titles[i].lower(), " ")
            break
    if len(SOLID.findall(FILLER.sub("", rest))) > 1:  # "아까 말한 김밥 사진 보여줘"처럼 화면에 없던 것을 찾는 말
        return None
    if named is not None and named != current:
        return "back", named
    view = next((name for name, word in VIEWS if re.search(word, text)), None)
    if view and not re.search(r"아까|이전|전에|앞에", text):
        return "view", view
    if named is None and AGAIN.search(text) and len(titles) > 1:
        before = (current if current is not None else len(titles)) - 1
        return "back", before if before >= 0 else len(titles) - 1
    return None


def board_queries(plan):
    """(기본 뜻을 찾을 검색어, 대화에서 궁금해한 것을 찾을 검색어)"""
    title, about = plan["title"], plan.get("about", "")
    if plan["prefer"] == "compare":
        title = title.replace(" vs ", " ")
        return title + " 차이", title + " 비교"
    return title + " 뜻", newest(plan.get("search") or (about if title.split()[0] in about else f"{title} {about}".strip()))


class App:
    def __init__(self):
        self.loop = None
        self.clock = time.monotonic  # 녹음 파일로 시험할 때는 녹음 속 시각으로 바꾼다
        self.sockets = set()
        self.lines = deque(maxlen=60)  # (시각, 화자, 글, 이미 판단에 쓴 글자 수). 메모리에만 두고 저장하지 않는다
        self.unseen = 0  # 아직 판단에 쓰지 않은 줄 수
        self.fresh = []  # 그중 정말 새로 나온 말
        self.wake = asyncio.Event()
        self.card = None
        self.history = []
        self.next_id = 1
        self.shown_at = 0.0
        self.show_task = None
        self.held = None  # 한마디 나와서 더 이어지는지 지켜보는 화제
        self.board_task = None
        self.reply_task = None
        self.proofs = set()
        self.wiki_answer = None
        self.paused = False
        self.thinking = False
        self.speech = queue.Queue()
        self.brain = None  # 화면에서 AI를 고르기 전에는 없다
        self.ai = None
        self.ai_error = ""
        self.ai_busy = asyncio.Lock()
        self.first_unseen = 0.0
        self.media = None
        self.stt = None
        saved = json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}
        self.saved_ai = "claude-sonnet" if saved.get("ai") == "claude-haiku" else saved.get("ai")  # 예전 버전에서 고른 것. 같은 회사의 정해진 모델로 옮긴다
        # 새 버전 알림. state: ""(확인 전, 꺼짐) · latest · found · working · done · failed
        self.news = {"type": "update", "on": saved.get("update", True), "version": update.VERSION, "state": "", "tag": "", "notes": "", "error": ""}
        self.news_task = None
        self.captures = {
            s: Capture(s, self._on_speech, saved.get(s, {}).get("device"), saved.get(s, {}).get("enabled", True))
            for s in WHO
        }

    # ---------- 소리 → 글자 (별도 스레드) ----------
    def _on_speech(self, source, audio):
        if not self.paused:
            self.speech.put((source, audio, time.monotonic()))

    def _stt_loop(self):
        while True:
            source, audio, ended = self.speech.get()
            try:
                text, again = self.stt.listen(source, audio, ended)
            except Exception:
                log.exception("음성 인식 실패")
                continue
            if text:
                self.loop.call_soon_threadsafe(self.add_line, source, text, ended, again)

    def hear(self, who, text, again=False):
        """들은 말을 적는다. again이면 같은 사람의 앞줄을 합쳐서 다시 들은 것이라 그 줄을 대신한다. 새로 늘어난 말을 돌려준다."""
        new, seen, waiting = text, 0, 0
        if again:
            old = next((i for i in range(len(self.lines) - 1, -1, -1) if self.lines[i][1] == who), None)
            if old is not None:
                before = len(self.lines[old][2])
                new = text[before:].strip()
                if old >= len(self.lines) - self.unseen:
                    self.unseen, seen, waiting = self.unseen - 1, self.lines[old][3], 1
                else:
                    seen = before
                del self.lines[old]
        self.lines.append((self.clock(), who, text, seen))
        if new and self.obey(new):
            self.unseen += waiting  # 이 줄의 앞부분은 아직 판단하지 않았다
            return new
        if not self.fresh:
            self.first_unseen = self.clock()
        self.fresh.append(new)
        self.unseen += 1
        self.wake.set()
        return new

    def obey(self, text):
        """화면을 다루는 말이면 바로 따른다."""
        at = next((i for i, c in enumerate(self.history) if c is self.card), None)
        order = None if self.paused else screen_order(text, [c["title"] for c in self.history], at)
        if not order:
            return False
        kind, value = order
        if kind == "back":
            asyncio.ensure_future(self.open_card(self.history[value]))
        elif self.card:
            asyncio.ensure_future(self.send({"type": "mode", "value": value}))
        return True

    async def open_card(self, card):
        """지나간 화면을 다시 띄운다. 이미 받아 둔 것이라 바로 뜬다."""
        if self.show_task:
            self.show_task.cancel()
        self.card, self.shown_at = card, self.clock()
        await self.send(self.view())

    def add_line(self, source, text, ended=None, again=False):
        log.info("%s: %s  (%.1f초 만에 인식)", WHO[source], text, time.monotonic() - (ended or time.monotonic()))
        new = self.hear(WHO[source], text, again)
        if new:
            asyncio.ensure_future(self.send({"type": "line", "who": WHO[source], "text": new}))

    # ---------- 주제 판단 ----------
    async def think_loop(self):
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), 2 if self.unseen else None)
            except asyncio.TimeoutError:
                pass  # 새 말이 없어도, 모아 둔 말을 물어볼 때가 됐는지 다시 본다
            self.wake.clear()
            recent = list(self.lines)[-self.unseen:] if self.unseen else []
            # "응", "와 미쳤다 ㅋㅋ" 같은 짧은 말만 있으면 모아 뒀다가 다음 말과 함께 본다
            talk = " ".join(self.fresh)
            if self.paused or len(SOLID.findall(talk)) < 6:
                continue
            brain = self.brain
            if not brain:
                continue
            verdict = self.worth_asking(brain, talk)
            if verdict == "wait":
                continue
            self.unseen = 0
            self.fresh.clear()
            if verdict == "skip":
                continue
            cutoff = self.clock() - CONTEXT_SECONDS
            older = [l for l in list(self.lines)[: len(self.lines) - len(recent)] if l[0] > cutoff]
            older = [l[1:3] for l in older[-max(0, CONTEXT_LINES - len(recent)):]]
            latest = [l[1:3] for l in recent[-CONTEXT_LINES:]]
            if brain.frugal:
                # 말을 많이 모아 묻는 에이전트에게는 앞줄과 합쳐진 줄에서 이미 물어본 부분을 떼어 무엇이 새 말인지 알린다.
                # 바로바로 묻는 로컬 AI는 문장을 통째로 볼 때 더 잘 맞힌다 (tests/bench.py)
                older += [(who, text[:seen]) for _, who, text, seen in recent if seen]
                latest = [(who, text[seen:].strip()) for _, who, text, seen in recent[-CONTEXT_LINES:] if text[seen:].strip()]
            started = time.monotonic()
            self.thinking = True
            try:
                result = await brain.decide(
                    self.card and self.card["title"], older, latest
                )
                keep_heard_models(result, [self.card["title"] if self.card else "", *(l[1] for l in older), " ".join(l[1] for l in latest)])
                self.ai_error = ""
            except AgentError as e:
                self.ai_error = str(e)
                log.warning("%s", e)
                for _ in range(AGENT_REST):  # 로그인이나 한도 문제는 바로 다시 물어도 같다
                    if self.brain is not brain:
                        break
                    await asyncio.sleep(1)
                continue
            except Exception:
                log.exception("주제 판단 실패")
                continue
            finally:
                self.thinking = False
            log.info("판단 %.1f초: %s %s (%s)", time.monotonic() - started, result["action"], result["title"], result["prefer"])
            same = self.card and (result["action"] == "keep" or same_topic(self.card["title"], result["title"]))
            # "어떻게 진행돼?"처럼 길게 풀어야 하는 것은 설명판이 낫다
            if same and result["prefer"] in ("", "facts", "image", "video") and self.maybe_reply(brain, older, latest, result) and not self.held:
                continue
            if result["action"] == "keep" and self.held and self.clock() - self.held[1] <= HOLD:
                # 화면은 그대로 두라지만, 방금 미뤄 둔 화제를 계속 얘기하는 중이면 그 화제가 중심이다
                if any(len(w) >= 2 and w in result["about"] for w in self.held[0]["title"].split()):
                    result = self.held[0]
                    self.held = None
                    if not self.card or worth_changing(self.card["title"], result, self.clock() - self.shown_at):
                        self.show(result)
                    continue
            if result["action"] == "keep" or self.paused or is_vague(result):
                continue
            try:
                if self.card and not worth_changing(self.card["title"], result, self.clock() - self.shown_at):
                    self.rewrite_board(result)
                elif brain.frugal or is_central(result, talk, self.held, self.clock()):
                    self.held = None
                    self.show(result)
                else:
                    self.held = (result, self.clock())
            except Exception:
                log.exception("화면을 바꾸지 못함")  # 한 번 실패해도 듣기는 계속한다

    def worth_asking(self, brain, talk):
        """AI에게 지금 물어볼지."""
        squeezed = "".join(SOLID.findall(talk)).lower()
        title = self.card["title"].lower().split() if self.card else []
        on_topic = any(len(w) >= 2 and w != "vs" and w in squeezed for w in title)
        now = self.clock()
        return brain.saver.verdict(len(squeezed), now - self.first_unseen, bool(ASKING.search(talk) or (FACT.search(talk) if brain.frugal else "?" in talk)), on_topic, now)

    # ---------- 판단 AI 고르기 ----------
    @staticmethod
    def ai_choices():
        """이 PC에서 쓸 수 있는 것만."""
        local = [("local", "로컬 AI (무료, 대화가 밖으로 나가지 않음)")] if all(Path(p).exists() for p in (SERVER_EXE, MODEL)) else []
        return local + [(name, label) for name, (label, find, *_) in AGENTS.items() if name != "claude-haiku" and find()]

    async def use_ai(self, name):
        async with self.ai_busy:
            old, self.brain, self.ai, self.ai_error = self.brain, None, name, ""
            if old:
                await old.close()  # 로컬 AI가 잡고 있던 VRAM을 돌려준다
            brain = Brain(SERVER_EXE, MODEL) if name == "local" else AgentBrain(name)
            try:
                await brain.start(DATA / "llama.log")
            except Exception as e:
                await brain.close()
                self.ai_error = str(e)
                log.error("AI를 켜지 못함: %s", e)
                return
            self.brain = brain
            self.unseen = 0
            self.fresh.clear()
            log.info("판단 AI: %s", name)

    # ---------- 화면 주제에 대한 질문에 답하기 ----------
    def maybe_reply(self, brain, older, latest, result):
        """"그거 몇 명이서 해?"처럼 떠 있는 주제에 대해 물으면 그 답을 찾아 화면에 붙인다. 찾기 시작했으면 True."""
        said = " ".join(text for _, text in latest)
        card = self.card
        # 에이전트는 주제를 판단할 때 질문도 함께 적어 온다. 한 번 더 묻지 않는다
        if not (result.get("ask") if brain.frugal else QUESTION.search(said)) or card not in self.history:
            return False
        if self.reply_task and not self.reply_task.done():
            self.reply_task.cancel()
        self.reply_task = asyncio.ensure_future(self._reply(brain, card, older, latest, result))
        return True

    async def _reply(self, brain, card, older, latest, result):
        started = time.monotonic()
        try:
            done = card.setdefault("_asked", [])
            asked = (result["ask"], result["ask"]) if brain.frugal else await brain.asked(card["title"], older, latest, done)
            if not asked or any(same_topic(q, asked[0]) for q in card["_asked"]):
                return
            question, search = asked
            card["_asked"] = [*card["_asked"], question][-4:]
            pages = self.media.evidence(newest(search), card["title"])
            found, known = None, card.get("_read", [])[:6 if brain.frugal else 2]  # 이미 읽은 자료에 답이 있을 때도 많다
            try:
                async for sources in pages:
                    if sources + known and (found := await brain.reply(question, sources + known)):
                        break
                    known = []
                    if brain.frugal:  # 물을 때마다 구독 한도를 쓰므로 한 번만 찾아본다
                        return log.info("질문의 답을 찾지 못함: %s", question)
            finally:
                await pages.aclose()
            if not found and (text := await self.ask_wiki(card["title"])):
                found = await brain.reply(question, [{"url": "https://ko.wikipedia.org/wiki/" + quote(card["title"]), "text": text}])
            if not found:
                log.info("질문의 답을 찾지 못함: %s", question)
                if result["action"] != "keep" and self.card is card:
                    self.rewrite_board(result)
                return
            site = urlsplit(found["url"]).netloc.removeprefix("www.")
            card["replies"] = [*card.get("replies", []), {"q": question, "a": found["a"], "more": found["more"], "site": site}][-3:]
            log.info("질문에 답함 %.1f초: %s -> %s (%s)", time.monotonic() - started, question, found["a"], site)
            record("답함", question, time.monotonic() - started)
            await self.publish(card)
            self.prove(card, found["url"], found["quote"])
        except Exception:
            log.exception("질문에 답하지 못함")

    async def publish(self, card):
        if self.card is card and card in self.history:
            await self.send(self.view())

    def prove(self, card, url, said):
        """근거가 된 페이지를 열어 그 줄에 표시한 화면을 옆 칸에 붙인다."""
        async def work():
            exe = next((b for b in BROWSERS if Path(b).exists()), None)
            jpg = await shoot(exe, open_address(url), said) if exe and said and self.card is card else None
            if jpg:
                key = self.media.keep("image/jpeg", jpg)
                card["proof"], card["pages"] = key, {key: {"site": urlsplit(url).netloc.removeprefix("www."), "masks": [], "w": WIDTH, "h": HEIGHT}}
                await self.publish(card)
        for old in self.proofs:
            old.cancel()  # 브라우저는 하나만 켠다
        task = asyncio.ensure_future(work())
        self.proofs.add(task)
        task.add_done_callback(self.proofs.discard)

    # ---------- 화면 ----------
    def show(self, plan):
        if self.show_task:
            self.show_task.cancel()  # 주제가 또 바뀌면 이전 검색은 버린다
        self.shown_at = self.clock()
        name = "".join(SOLID.findall(plan["title"])).lower()
        past = next((c for c in self.history if "".join(SOLID.findall(c["title"])).lower() == name), None)
        if past and plan["action"] != "search":  # 아까 얘기로 돌아왔다. 다시 찾지 않고 바로 띄운다
            log.info("지나간 화면으로 돌아감: %s", past["title"])
            asyncio.ensure_future(self.open_card(past))
            self.card = past
            self.rewrite_board(plan)
            return
        self.show_task = asyncio.ensure_future(self._show(plan))

    async def _show(self, plan):
        started = time.monotonic()
        previous = self.card
        card = {"id": self.next_id, "title": plan["title"], "prefer": plan["prefer"], "wiki": plan["wiki"], "images": [], "videos": [], "board": None, "summary": None, "chips": [],
                "about": plan["about"], "rewritten": 0}
        self.next_id += 1
        self.card = card  # 검색 중에도 다음 판단이 새 주제를 기준으로 하도록 먼저 바꾼다
        visible = False

        async def publish():
            nonlocal visible
            if not (card["images"] or card["videos"] or card["board"]):
                return
            if not visible:
                visible = True
                self.history = [c for c in self.history if c["title"] != card["title"]][-11:] + [card]
                log.info("화면 전환 %.1f초: %s", time.monotonic() - started, card["title"])
                record("띄움", card["title"], time.monotonic() - started)
            await self.send(self.view())

        async def images():
            async def ready(paths):
                card["images"] = paths
                await publish()
            await self.media.images(urls, ready)

        async def videos():
            card["videos"] = await self.media.videos(plan["video_query"], [plan["title"], plan["image_query_en"]])
            await publish()

        # 글은 사진과 이름 확인을 기다리지 않고 바로 찾기 시작한다. 에이전트가 이미 설명을 보냈고 낡을 일이 없으면 찾지 않는다
        early = asyncio.ensure_future(self.look_up(card, plan)) if not plan.get("made") or goes_stale(plan) else None
        early_title = plan["title"]

        async def board():
            await self.make_board(card, plan, publish, early if plan["title"] == early_title else None)

        try:
            found = await self.media.look_up(plan)
            if not found:
                log.info("실제로 있는 이름인지 확인되지 않아 넘어감: %s", plan["title"])
                record("없는 이름", plan["title"])
                return
            plan, urls = found
            if previous and plan["title"] == previous["title"]:
                return
            card.update(title=plan["title"], wiki=plan["wiki"])
            for error in await asyncio.gather(images(), videos(), board(), return_exceptions=True):
                if isinstance(error, Exception):
                    log.error("자료 검색 중 오류: %r", error)
        finally:
            if early:
                early.cancel()  # 이름을 고쳤거나 없는 이름이거나 주제가 또 바뀌었다
            if not visible and self.card is card:
                self.card = previous  # 아무것도 못 찾았으면 이전 화면을 유지한다
        if not visible:
            log.warning("자료를 찾지 못함: %s", plan["title"])
            record("자료 없음", plan["title"])

    async def make_board(self, card, plan, publish, early=None):
        started = time.monotonic()
        known = plan.get("made")  # 에이전트는 판단할 때 설명까지 함께 보낸다. 모르는 대상이면 비어 있다

        async def show_known():
            card["summary"] = {"text": known["summary"], "sites": ["AI가 아는 내용 (검색 자료 아님)"]}
            if known["items"]:
                card.update(board={**known, "layout": plan["prefer"]}, prefer=plan["prefer"])
            await publish()
        if known and not goes_stale(plan):
            return await show_known()
        looking = early or asyncio.ensure_future(self.look_up(card, plan))
        try:
            done, _ = await asyncio.wait({looking}, timeout=6.5)  # 보통 2~3초
            sources, sites, read = looking.result() if done else ("", [], [])
            if not sources and (text := await self.ask_wiki(card["title"])):  # 검색 사이트가 막혔거나 느리다
                sources, sites = text, ["ko.wikipedia.org"]
            elif not sources:
                sources, sites, read = await looking
        finally:
            looking.cancel()
        async def draft(made):
            """다 쓰기를 기다리지 않고 확인된 줄부터 띄운다."""
            if made["summary"]:
                card["summary"] = {"text": made["summary"], "sites": sites}
            if made["items"] and plan["prefer"] in BOARD_HOW:
                card.update(board={**made, "layout": plan["prefer"], "sites": sites, "room": 5 if plan["prefer"] in ("facts", "compare") else 4}, prefer=plan["prefer"])
            if made["summary"] or made["items"]:
                await publish()
        try:
            # 이미 설명판이 있으면 새것이 다 될 때까지 그대로 둔다. 읽는 중인 표가 줄어들었다 늘어나지 않게 한다
            made = await self.brain.board(card["title"], plan.get("about", ""), plan["prefer"], sources, None if card["board"] else draft) if sources and self.brain else None
        except (AgentError, ValueError) as e:  # 한도, 로그인, 깨진 답
            log.warning("자료로 설명을 쓰지 못함: %s", e)
            made = None
        if known and not (made and (made["summary"] or made["items"])):
            return await show_known()
        if not card["summary"] or made and made["summary"]:
            card["summary"] = {"text": made["summary"] if made else "", "sites": sites}  # 비어 있으면 화면이 위키백과 설명을 찾는다
        if made and made["items"] and plan["prefer"] in BOARD_HOW:
            card.update(board={**made, "layout": plan["prefer"], "sites": sites}, prefer=plan["prefer"])
        elif made:
            card["chips"] = made["items"]  # 사진과 영상에는 설명 밑에 짧은 정보만 붙인다
        if made and card["board"] and (basis := best_basis(made, read)):  # 사진과 영상 화면에는 원문을 붙이지 않는다. 브라우저를 띄우는 일이 이 앱에서 가장 무겁다
            self.prove(card, *basis)
        card["_read"] = read
        log.info("설명 %.1f초: %s%s", time.monotonic() - started, card["title"], " (설명판)" if card["board"] else "")
        await publish()

    async def look_up(self, card, plan):
        """설명의 근거로 쓸 글. (자료, 출처 사이트들, 문서별 [{url, text}])"""
        sources, sites, read = "", [], []
        if plan["prefer"] in ("facts", "compare"):  # 사양과 가격은 검색 요약문에 잘 안 나와서 페이지를 열어 표를 읽는다
            sources, sites, read = await self.media.pages(card["title"], newest(plan.get("search") or card["title"] + " 스펙 가격"))
        if not sources:
            sources, sites, read = await self.media.texts(card["title"], *board_queries(plan))
        return sources, sites, read

    def rewrite_board(self, plan):
        """주제는 그대로인데 "그게 정확히 뭐야?"처럼 궁금한 것이 드러나면 설명판만 다시 쓴다."""
        card = self.card
        if plan["prefer"] == card["prefer"] == "facts" and card["board"]:
            return  # 사양은 얘기가 이어져도 그대로다. 읽는 중인 표를 바꾸지 않는다
        if plan["prefer"] not in BOARD_HOW or not same_topic(card["title"], plan["title"]) or plan["about"] == card["about"]:
            return
        if card["rewritten"] and self.clock() - card["rewritten"] < BOARD_GAP:
            return
        card.update(rewritten=self.clock(), about=plan["about"])

        async def publish():
            if self.card is card and card in self.history:
                await self.send(self.view())

        async def rewrite():
            try:
                await self.make_board(card, plan, publish)
            except Exception:
                log.exception("설명판을 다시 쓰지 못함")
        if self.board_task:
            self.board_task.cancel()
        self.board_task = asyncio.ensure_future(rewrite())

    def view(self):
        shown = self.card if self.card in self.history else (self.history[-1] if self.history else None)
        shown = shown and {k: v for k, v in shown.items() if k[0] != "_"}
        return {"type": "card", "card": shown, "history": [{"id": c["id"], "title": c["title"]} for c in self.history]}

    def save_settings(self, ai=None):
        self.saved_ai = ai or self.saved_ai
        sound = {s: {"device": c.device_id, "enabled": c.enabled} for s, c in self.captures.items()}
        SETTINGS.write_text(json.dumps({**sound, "ai": self.saved_ai, "update": self.news["on"]}), "utf-8")

    def status(self):
        return {
            "type": "status",
            "ai": {
                "name": self.ai, "ready": bool(self.brain), "error": self.ai_error,
                "usage": self.brain.usage if self.brain and self.brain.frugal else None,
            },
            "paused": self.paused,
            "sources": {
                s: {"level": round(c.level, 4), "enabled": c.enabled, "error": c.error, "name": c.device_name, "device": c.device_id}
                for s, c in self.captures.items()
            },
        }

    async def send(self, message):
        text = json.dumps(message, ensure_ascii=False)
        for ws in list(self.sockets):
            try:
                await ws.send_str(text)
            except (ConnectionError, RuntimeError):
                self.sockets.discard(ws)

    async def status_loop(self):
        """화면 창이 닫힌 채 20초가 지나면 끝난다. 몰래 계속 듣거나 VRAM을 잡고 있지 않게 하려는 것."""
        last_open = None
        while last_open is None or time.monotonic() - last_open < 20:
            if self.sockets:
                last_open = time.monotonic()
            await self.send(self.status())
            await asyncio.sleep(0.5)
        print("화면 창이 닫혀서 종료합니다.", flush=True)

    async def ask_wiki(self, title):
        """위키백과는 브라우저의 요청만 받아 주므로, 떠 있는 화면에 대신 읽어 달라고 한다."""
        if not self.sockets:
            return ""
        self.wiki_answer = self.loop.create_future()
        await self.send({"type": "wiki", "title": title})
        try:
            return (await asyncio.wait_for(self.wiki_answer, 5))[:3500]
        except asyncio.TimeoutError:
            return ""

    # ---------- 새 버전 ----------
    async def look_for_update(self):
        found = await update.check()
        self.news.update({"state": "found", **found} if found else {"state": "latest"})
        await self.send(self.news)

    async def install_update(self):
        self.news.update(state="working", error="")
        await self.send(self.news)
        try:
            error = await asyncio.to_thread(update.install, self.news["tag"])
        except Exception:
            log.exception("업데이트 실패")
            error = "알 수 없는 문제로 받지 못했습니다. 실행 창의 기록을 확인하세요."
        self.news.update(state="failed" if error else "done", error=error)
        await self.send(self.news)

    # ---------- 화면에서 오는 조작 ----------
    async def command(self, m):
        kind = m.get("type")
        if kind == "pause":
            self.paused = bool(m["value"])
            self.unseen = 0
            self.fresh.clear()
        elif kind == "wiki":
            if self.wiki_answer and not self.wiki_answer.done():
                self.wiki_answer.set_result(str(m["text"]))
        elif kind == "search" and m["text"].strip():
            t = m["text"].strip()[:60]
            self.show({"action": "search", "title": t, "image_query": t, "image_query_en": "", "video_query": t, "wiki": t, "prefer": "image", "about": ""})
        elif kind == "ai" and m["name"] in [name for name, _ in self.ai_choices()]:
            if m["name"] != self.ai or self.ai_error:
                self.save_settings(ai=m["name"])
                asyncio.ensure_future(self.use_ai(m["name"]))
        elif kind == "words":
            MY_WORDS.write_text(str(m["text"])[:4000], "utf-8")
            if isinstance(self.brain, Brain):  # 에이전트는 다음에 켤 때부터 쓴다
                self.brain.learn()
            self.media.learn()
        elif kind == "update" and self.news["state"] in ("found", "failed"):
            self.news_task = asyncio.create_task(self.install_update())
        elif kind == "update_on":
            self.news["on"] = bool(m["value"])
            self.save_settings()
            if self.news["on"] and not self.news["state"]:
                self.news_task = asyncio.create_task(self.look_for_update())
            await self.send(self.news)
        elif kind == "login" and self.brain and self.brain.frugal:
            self.brain.open_login()
        elif kind == "history":
            card = next((c for c in self.history if c["id"] == m["id"]), None)
            if card:
                await self.open_card(card)
        elif kind == "source" and m["source"] in self.captures:
            capture = self.captures[m["source"]]
            if "enabled" in m:
                capture.enabled = bool(m["enabled"])
            if "device" in m:
                capture.device_id = m["device"] or None
            self.save_settings()

    async def ws(self, request):
        # 다른 웹사이트가 이 소켓에 붙어 대화 내용을 읽지 못하게 한다
        if request.headers.get("Origin") != f"http://127.0.0.1:{PORT}":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.sockets.add(ws)
        await ws.send_json({"type": "devices", **await asyncio.to_thread(list_devices)})
        await ws.send_json({"type": "ais", "choices": self.ai_choices()})
        await ws.send_json({"type": "words", "text": MY_WORDS.read_text("utf-8-sig") if MY_WORDS.exists() else ""})
        await ws.send_json(self.news)
        await ws.send_json(self.view())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await self.command(json.loads(msg.data))
                    except (KeyError, ValueError, AttributeError):
                        log.warning("잘못된 조작 메시지")
        finally:
            self.sockets.discard(ws)
        return ws

    async def image(self, request):
        item = self.media.cache.get(request.match_info["key"])
        if not item:
            raise web.HTTPNotFound()
        return web.Response(body=item[1], content_type=item[0], headers={"Cache-Control": "max-age=3600"})

    async def start(self, listen=True):
        self.loop = asyncio.get_running_loop()
        self.media = Media()
        print("음성 인식 모델과 주제 판단 AI를 불러오는 중입니다. 처음 실행은 다운로드 때문에 몇 분 걸립니다.", flush=True)
        choices = [name for name, _ in self.ai_choices()]
        # 대화를 외부로 보내는 AI는 사용자가 직접 골랐을 때만 쓴다
        name = self.saved_ai if self.saved_ai in choices else "local" if "local" in choices else None
        self.stt, _ = await asyncio.gather(asyncio.to_thread(Transcriber), self.use_ai(name) if name else asyncio.sleep(0))
        threading.Thread(target=self._stt_loop, daemon=True).start()
        if listen:
            for capture in self.captures.values():
                capture.start()
        if self.news["on"]:
            self.news_task = asyncio.create_task(self.look_for_update())
        return [asyncio.create_task(self.think_loop()), asyncio.create_task(self.status_loop())]


def open_window():
    """전용 창으로 연다. 다른 창에 가려져도 계속 그려야 화면 공유가 멈추지 않는다."""
    exe = next((b for b in BROWSERS if Path(b).exists()), None)
    if not exe:
        print(f"브라우저에서 http://127.0.0.1:{PORT} 을 여세요.")
        return
    subprocess.Popen([
        exe, f"--app=http://127.0.0.1:{PORT}", f"--user-data-dir={DATA / 'browser'}", "--window-size=1280,760",
        "--no-first-run", "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
        "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
        "--disable-features=CalculateNativeWinOcclusion",
    ])


async def main(args):
    DATA.mkdir(exist_ok=True)
    app = App()
    server = web.Application()
    server.router.add_get("/", lambda r: web.FileResponse(ROOT / "web" / "index.html"))
    server.router.add_get("/ws", app.ws)
    server.router.add_get("/img/{key}", app.image)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", PORT).start()
    except OSError:
        print("이미 실행 중이라 화면만 다시 엽니다.")
        open_window()
        return
    try:
        RECORD.write_text("", "utf-8")
        tasks = await app.start(listen=not args.no_audio)
        if not args.no_window:
            open_window()
        print(f"준비 끝. 통화 프로그램에서 '통화 사이드킥' 창을 공유하세요. (주소: http://127.0.0.1:{PORT})", flush=True)
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        if app.brain:
            await app.brain.close()
        if app.media:
            await app.media.close()
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-window", action="store_true")
    parser.add_argument("--no-audio", action="store_true")
    if os.name == "nt":  # start.bat에는 한글을 넣지 않으므로 창 제목은 여기서 단다
        ctypes.windll.kernel32.SetConsoleTitleW("실행 창 - 닫으면 통화 사이드킥이 종료됩니다")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "faster_whisper", "primp", "ddgs"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
