"""통화 한 번의 상태: 들은 말, 조건과 결정, 작업 카드, 브라우저 잠금. 메모리에만 두고 디스크에 쓰지 않는다."""
import difflib
import json
import re
import secrets
import threading
import time
from collections import deque

from gate import CHITCHAT_ONLY, classify_heuristic, CONTROL_FAST_RE, normalize_topic, SOFT_CANCEL_RE, SOLID, stems

# 진행 중인 작업이 없어도 비서에게 한 말이 분명한 것. "그만해 ㅋㅋ", "예약 취소해" 같은 잡담은 게이트가 판단한다.
CONTROL_ALWAYS_RE = re.compile(r"(잠깐|잠시)\s*(그거\s*)?(멈춰|스톱|중지|정지)|일시\s*정지|멈춰\s*봐|통화\s*대행\s*(끝|종료)")
# 게이트가 취소로 읽었어도 이런 말이 없으면 카드를 지우지 않고 메인이 판단하게 한다
STOP_RE = re.compile(
    r"멈|그만|취소|중단|중지|정지|종료|관[둬두]|됐[어고다네]|됐으니|안\s*(해|찾|봐|알아|갈|가|할|살|사|먹)|필요\s*없|하지\s*마|말자|말고|"
    r"빼|스톱|스탑|때려|끝내|접자|접어|놔둬|냅둬|패스|나중에|잠깐|잠시"
)
RESUME_RE = re.compile(r"다시\s*(시작|들어|재개|켜)|재개")


def new_part(judged, text):
    """음성 인식은 말이 이어지면 앞줄을 더 긴 글로 바꾼다. (이미 판단한 앞부분, 새로 늘어난 말)로 나눈다.
    앞부분이 다른 말로 고쳐졌으면 ("", 전체)를 돌려줘 처음부터 다시 판단하게 한다."""
    spots = [m.start() for m in SOLID.finditer(text)]
    old, new = "".join(SOLID.findall(judged)).lower(), "".join(text[i] for i in spots).lower()
    if not old:
        return "", text
    blocks = [b for b in difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks() if b.size]
    same = [b for b in blocks if b.b < len(old) * 1.15 + 2]  # 뒤쪽에 우연히 같은 글자가 있는 것은 뺀다
    if not same or sum(b.size for b in same) < len(old) * 0.85:
        return "", text
    end = same[-1].b + same[-1].size
    if end >= len(spots):
        return text, ""
    cut = spots[end]
    while cut and not text[cut - 1].isspace() and SOLID.match(text[cut - 1]):  # 낱말 가운데면 그 낱말부터
        cut -= 1
    return text[:cut].strip(), text[cut:].strip()


NEGATIVE = re.compile(r"없|않|안 |못|취소|빼|말고|제외")


def says_no_more(new, old):
    """new가 old에 이미 있는 말뿐인지. 부정하는 말이 한쪽에만 있으면 다른 말이다."""
    return stems(new) <= stems(old) and bool(NEGATIVE.search(new)) == bool(NEGATIVE.search(old))


def only_number_changed(new, old):
    """"예산 30만 원"과 "예산 40만 원"처럼 숫자만 바뀐 말인지."""
    a, b = stems(new), stems(old)
    words = {w for w in a if not re.search(r"\d", w)}
    return a != b and bool(words) and len(a) == len(b) and words == {w for w in b if not re.search(r"\d", w)}


def public_card(card):
    """밑줄로 시작하는 내부 기록(대화 원문, 연락 시각)은 보드와 메인에 보내지 않는다."""
    return {k: v for k, v in card.items() if k[0] != "_"}


SHOWN_KEYS = ("headline", "rows", "items", "bullets", "text")


def tidy_payload(kind, p):
    """워커가 키 이름을 조금 다르게 써도 보드가 비지 않도록 정해진 형식으로 맞춘다."""
    p = {"items": p} if isinstance(p, list) else dict(p)

    def first(d, *keys):
        return next((d[k] for k in keys if d.get(k) not in (None, "", [], {})), None)

    def words(x):
        return " · ".join(str(v) for v in x.values() if v not in (None, "")) if isinstance(x, dict) else str(x)

    head = first(p, "headline", "title", "summary", "conclusion")
    if isinstance(head, str):
        p["headline"] = head
    if kind == "table":
        rows = first(p, "rows", "data", "items")
        rows = rows if isinstance(rows, list) else []
        cols = first(p, "headers", "columns", "cols")
        cols = [words(c) for c in cols] if isinstance(cols, list) else []
        if rows and isinstance(rows[0], dict):
            keys = list(rows[0])
            cols = cols if len(cols) == len(keys) else keys
            rows = [[r.get(k) for k in keys] if isinstance(r, dict) else r for r in rows]
        if rows:
            p["headers"] = cols
            p["rows"] = [["" if v is None else words(v) for v in r] if isinstance(r, list) else [words(r)] for r in rows]
            p.pop("items", None)
    elif kind in ("calc", "checklist", "links"):
        items = first(p, "items", "rows", "links", "checklist", "list", "bullets")
        out = []
        for it in items if isinstance(items, list) else []:
            if isinstance(it, list):
                it = dict(zip(("label", "value", "note"), it))
            if not isinstance(it, dict):
                it = {"url": it} if kind == "links" else {"text": it}
            name = first(it, "text", "label", "title", "name", "item")
            if kind == "calc":
                it = {"label": name or "", "value": first(it, "value", "price", "amount", "cost", "sum") or "", "note": first(it, "note", "memo") or ""}
            elif kind == "links":
                it = {"title": name or "", "url": first(it, "url", "link", "href") or ""}
            else:
                st = first(it, "status", "state", "done", "checked", "ok")
                st = "ok" if st is True or str(st).lower() in ("ok", "done", "완료", "checked", "true") else "warn" if str(st).lower() in ("warn", "warning", "주의") else "todo"
                it = {"text": name or words(it), "status": st}
            out.append(it)
        p["items"] = out
        if p.get("total") is not None:
            p["total"] = words(p["total"])
    else:
        lines = first(p, "bullets", "items", "points")
        if isinstance(lines, list):
            p["bullets"] = [words(b) for b in lines]
        text = first(p, "text", "body", "content")
        if isinstance(text, str):
            p["text"] = text
    return p


class SessionRuntime:
    """순수 RAM 바이템포럴 원장 + 범용 카드(gen_id) + browser_lease + 5분류 게이트 + SSE 브로드캐스트."""

    def __init__(
        self,
        maxlen=300,
        batch_chars=120,
        context_window=12,
        idle_timeout=1800.0,
        stale_sec=25.0,
        cooldown_sec=15.0,
        gate_mode="heuristic",
        owner_only_control=False,
    ):
        self.cond = threading.Condition()
        self.items = deque(maxlen=maxlen)
        self.seq = 0
        self.version = 0
        self.state_rev = 0
        self.last_served = 0
        self.last_gated_seq = 0
        self.flush_seq = 0

        self.batch_chars = batch_chars
        self.context_window = context_window
        self.stage = None  # 공유 화면 (stage.py)
        self.space = "call-" + time.strftime("%H%M%S")  # 워커의 ego 작업 공간 이름 앞부분. 이 이름이면 공유 화면에 실시간으로 나온다
        self.idle_timeout = float(idle_timeout)
        self.attach_sec = 120.0  # 카드를 넘긴 뒤 워커의 첫 연락을 기다리는 시간
        self.silent_sec = 300.0  # 일하던 워커의 소식이 끊겼다고 보는 시간
        self.stale_sec = float(stale_sec)
        self.cooldown_sec = float(cooldown_sec)
        self.gate_mode = gate_mode
        self.gate_label = (
            "Gemma 4 12B (로컬 0원)"
            if gate_mode == "local"
            else "화행 휴리스틱 (초경량 0원)"
            if gate_mode == "heuristic"
            else "에이전트 CLI (저사양 게이트)"
        )
        self.gate_usage = None
        self.gate_rest_until = 0.0
        self.owner_only_control = bool(owner_only_control)

        self.last_active = time.monotonic()
        self.last_push_mono = 0.0
        self.topic_last_wake = {}  # normalized topic_key -> monotonic

        # 게이트 워커가 결정한 대기 중 wake 이벤트
        self.pending_wake = None  # dict: {reason, seq, task_hint, target_card_id, topic_key, control_allowed, at_mono}

        self.ready = False
        self.paused = False
        self.stopping = False
        self.error = ""
        self.words = {}
        self.captures = {}

        # 순수 RAM 바이템포럴 원장 (장소/여행 등 도메인 전용 필드 없음)
        self.goal = ""
        self._fact_id = 0
        self.facts = []  # {id, kind, key, value, url, who, valid_from_seq, invalidated_at_seq, ts}
        self.cards = {}  # card_id -> dict
        self.card_no = 0  # 자동 카드 번호

        # 단일 브라우저 1슬롯 락
        self.lease = None  # {lease_id, holder, card_id, expires_at}

    def touch(self):
        """실제 활동 시각 갱신. (HUD /status, /events, /health는 호출하지 않음)"""
        self.last_active = time.monotonic()

    def _bump_state(self):
        self.state_rev += 1
        self.cond.notify_all()

    # ---------- 발화 수집 ----------
    def push(self, who, text, again=False):
        text = (text or "").strip()
        if not text:
            return 0
        ts = time.strftime("%H:%M:%S")
        now = time.monotonic()
        heur = classify_heuristic(text)
        init_kind = "pending" if self.gate_mode in ("local", "agent") else heur
        with self.cond:
            self.touch()
            old = next((i for i in reversed(self.items) if i["who"] == who), {}) if again else {}
            fresh = new_part(old.get("_judged", ""), text)[1]
            if self._is_control_locked(fresh):  # 이미 멈춘 말에 뒷말이 붙어 온 것으로 또 멈추지 않는다
                init_kind = "cancel"
            elif init_kind == "cancel" and not self._is_soft_cancel_locked(fresh):
                init_kind = "chatter"
            if self.paused and init_kind != "cancel":
                return self.seq
            self.version += 1
            self.last_push_mono = now
            if self.stage:
                self.stage.hear(who, text, again)
            target_item = None
            if again:
                for item in reversed(self.items):
                    if item["who"] == who and item["seq"] > self.last_served:
                        if "".join(SOLID.findall(item["text"])) == "".join(SOLID.findall(text)):
                            init_kind = item["kind"]  # 띄어쓰기만 바뀐 보정은 다시 판별하지 않는다
                        item["text"] = text
                        item["ts"] = ts
                        item["again"] = True
                        item["kind"] = init_kind
                        target_item = item
                        break
                    if item["who"] == who:
                        break
            if target_item is None:
                self.seq += 1
                target_item = {
                    "seq": self.seq,
                    "ts": ts,
                    "who": who,
                    "text": text,
                    "again": bool(again),
                    "kind": init_kind,
                    "mono": now,
                    **{k: old[k] for k in ("_judged", "_kind") if k in old},
                }
                self.items.append(target_item)
            # 0ms 즉시 제어 발화 (owner_only_control 정책 적용)
            if init_kind == "cancel":
                allowed = (not self.owner_only_control) or (who == "나")
                if allowed:
                    target_item["_judged"], target_item["_kind"] = text, "cancel"
                    self._set_wake_locked("cancel", target_item["seq"], task_hint=text, control_allowed=True)
                else:
                    target_item["kind"] = "ignore"
            self._bump_state()
            return target_item["seq"]

    def _running_locked(self):
        return [c for c in self.cards.values() if c["status"] == "running"]

    def _is_control_locked(self, text):
        """게이트를 기다리지 않고 바로 메인을 깨울 중단·재개 말인지."""
        if self.paused and RESUME_RE.search(text):
            return True
        if CONTROL_ALWAYS_RE.search(text):
            return True
        return bool(self._running_locked() and CONTROL_FAST_RE.search(text))

    def _is_soft_cancel_locked(self, text):
        """규칙으로 판별할 때만 쓴다. AI 게이트가 있으면 이런 말은 게이트가 판단한다."""
        return bool(self._running_locked() and SOFT_CANCEL_RE.search(text))

    def _set_wake_locked(self, reason, seq, task_hint="", target_card_id="", topic_key="", control_allowed=True):
        # cancel은 항상 최우선으로 덮어쓴다
        if self.pending_wake and self.pending_wake["reason"] == "cancel" and reason != "cancel":
            return
        self.pending_wake = {
            "reason": reason,
            "seq": seq,
            "task_hint": task_hint,
            "target_card_id": target_card_id,
            "topic_key": topic_key,
            "control_allowed": control_allowed,
            "at_mono": time.monotonic(),
        }

    # ---------- 로컬 12B 게이트 결과 적용 ----------
    def get_unclassified(self, after_seq):
        with self.cond:
            batch = []
            for i in self.items:
                if i["seq"] <= after_seq or i["kind"] != "pending":
                    continue
                known, fresh = new_part(i.get("_judged", ""), i["text"])
                if known and len(SOLID.findall(fresh)) < 4:
                    if not fresh or i["_kind"] not in ("ignore", "chatter"):  # 판단한 말에서 달라진 것이 없다
                        i["kind"] = i["_kind"]
                        continue
                    known, fresh = "", i["text"]  # "렌터카도"에 "찾아줘"가 붙어 부탁이 된 경우
                batch.append({**i, "text": fresh, "before": known, "full": i["text"]})
            if not batch:
                return None, None
            # 순수 맞장구만 있으면 게이트 추론 건너뜀
            meaningful = [i for i in batch if not CHITCHAT_ONLY.match(i["text"]) and len(SOLID.findall(i["text"])) >= 4]
            if not meaningful:
                for i in self.items:
                    if i["seq"] > after_seq and i["kind"] == "pending":
                        i["kind"] = "ignore"
                self.last_gated_seq = max(self.last_gated_seq, batch[-1]["seq"])
                self._bump_state()
                return None, None
            return batch, self.card_lines()

    def card_lines(self):
        with self.cond:
            return "\n".join(
                f"- {c['id']} (gen={c['gen_id']}, {c['status']}, topic={c['topic_key'] or '-'}): {c['title']}" for c in list(self.cards.values())[-10:]
            )

    def before(self, batch, lines=8, seconds=180.0):
        """이번 발화 바로 앞의 대화. '그거', '거기'가 무엇인지 게이트가 알 수 있게 한다."""
        first = batch[0]
        with self.cond:
            earlier = [
                dict(i) for i in self.items
                if i["seq"] < first["seq"] and first["mono"] - i["mono"] <= seconds
            ]
        return (earlier + [{**i, "text": i["before"]} for i in batch if i.get("before")])[-lines:]

    def apply_gate_decision(self, batch, decision):
        if not batch:
            return
        end_seq = batch[-1]["seq"]
        action = decision["action"]
        conf = decision["confidence"]
        wake_at = decision.get("wake_at", 0.72)
        topic = decision["topic_key"]
        summary = decision["summary"]
        task_hint = decision["task"]
        target_id = decision["target_card_id"]
        now = time.monotonic()

        all_remote = all(i["who"] != "나" for i in batch)
        control_allowed = (not self.owner_only_control) or (not all_remote)

        with self.cond:
            self.last_gated_seq = max(self.last_gated_seq, end_seq)
            if action == "WAKE_AGENT" and conf < wake_at:
                action = "IGNORE"
            running = {c["id"]: c for c in self._running_locked()}
            if action == "WAKE_AGENT" and topic:
                prev_at = self.topic_last_wake.get(topic, -9999.0)
                if now - prev_at < self.cooldown_sec:
                    # 방금 만든 카드와 같은 주제다. 새 내용이 있으면 그 카드의 조건으로 넘긴다.
                    same = next((c for c in running.values() if c["topic_key"] == topic), None)
                    more = same and task_hint and not says_no_more(task_hint, same["title"])
                    action, target_id = ("UPDATE_RUNNING", same["id"]) if more else ("IGNORE", target_id)
                    summary = task_hint if more else summary
            if action == "CANCEL" and not (control_allowed and running):
                action = "IGNORE"  # 멈출 작업이 없으면 메인을 깨울 일이 아니다
            if action == "UPDATE_RUNNING":
                finished = target_id in self.cards and self.cards[target_id]["status"] in ("done", "failed")
                if target_id not in running and not finished and len(running) == 1:
                    target_id = next(iter(running))
                if target_id not in running and not finished:
                    action = "WAKE_AGENT" if task_hint and conf >= wake_at else "IGNORE"

            # 발화 항목의 시각 태그 업데이트
            kind_map = {
                "IGNORE": "ignore",
                "REMEMBER": "remember",
                "UPDATE_RUNNING": "update_running",
                "WAKE_AGENT": "wake_agent",
                "CANCEL": "cancel",
            }
            tag = kind_map.get(action, "ignore")
            judged = {i["seq"]: i.get("full", i["text"]) for i in batch}
            for item in self.items:
                if item["seq"] in judged and item["kind"] == "pending":
                    kind = item.get("_kind", tag) if tag == "ignore" else tag  # 앞부분이 부탁이었던 줄은 그대로 부탁이다
                    item["_judged"], item["_kind"] = judged[item["seq"]], kind
                    if item["text"] == judged[item["seq"]]:  # 판단하는 사이에 더 이어진 말은 다음 차례에 판단한다
                        item["kind"] = kind

            if action == "REMEMBER" and conf >= 0.65 and summary:
                who = batch[-1]["who"]
                self._add_fact_locked("constraint", summary[:24], summary, url="", who=who)
            elif action == "UPDATE_RUNNING":
                card = self.cards[target_id]
                note = summary or task_hint or batch[-1]["text"]
                known = bool(card["notes"]) and says_no_more(note, card["notes"][-1])
                card["updated"] = time.strftime("%H:%M:%S")
                card["_said"] = (card["_said"] + [f"{i['who']}: {i['text']}" for i in batch])[-14:]
                if not known:
                    card["notes"] = (card["notes"] + [note])[-6:]
                if known:
                    pass
                elif card["status"] == "running":
                    # 워커를 죽이고 다시 시키지 않는다. 일하던 워커가 다음 연락 때 받아 간다.
                    card["_fresh"].append(note)
                else:
                    card["gen_id"] += 1
                    card["status"] = "running"
                    card["started"] = time.time()
                    card["todo"] = "changed"
                    self._set_wake_locked(
                        "update_running",
                        end_seq,
                        task_hint=task_hint or summary,
                        target_card_id=target_id,
                        topic_key=topic,
                        control_allowed=control_allowed,
                    )
            elif action == "WAKE_AGENT":
                if topic:
                    self.topic_last_wake[topic] = now
                target_id = self._auto_card_locked(task_hint or summary or batch[-1]["text"], topic)
                self.cards[target_id]["_said"] = [f"{i['who']}: {i['text']}" for i in self.before(batch) + batch]
                self._set_wake_locked(
                    "wake_agent",
                    end_seq,
                    task_hint=task_hint or summary,
                    target_card_id=target_id,
                    topic_key=topic,
                    control_allowed=control_allowed,
                )
            elif action == "CANCEL":
                if target_id not in self.cards and len(running) == 1:
                    target_id = next(iter(running))
                if not STOP_RE.search(" ".join(i["text"] for i in batch)):
                    target_id = ""
                if target_id in running:
                    self.card_cancel(target_id)  # 늦게 온 결과는 여기서부터 버려진다
                self._set_wake_locked(
                    "cancel", end_seq, task_hint=task_hint or summary,
                    target_card_id=target_id if target_id in running else "", control_allowed=control_allowed,
                )
            self._bump_state()

    def _auto_card_locked(self, title, topic):
        """요청을 알아들은 즉시 보드에 카드를 띄운다. 메인은 워커만 붙이면 된다."""
        self.card_no += 1
        card = self.card_start({"id": f"a{self.card_no}", "title": title, "topic_key": topic})
        self.cards[card["id"]]["todo"] = "new"
        return card["id"]

    def apply_heuristic_fallback(self, batch):
        """에이전트 게이트 한도/로그인 오류 휴식 중에도 발화를 잃지 않도록 화행 규칙으로 분류한다."""
        if not batch:
            return
        end_seq = batch[-1]["seq"]
        all_remote = all(i["who"] != "나" for i in batch)
        control_allowed = (not self.owner_only_control) or (not all_remote)
        best = None
        best_item = None
        rank = {"chatter": 0, "remember": 1, "wake_agent": 2, "cancel": 3}
        with self.cond:
            self.last_gated_seq = max(self.last_gated_seq, end_seq)
            for item in batch:
                hk = classify_heuristic(item["text"])
                if hk == "cancel" and not (self._is_control_locked(item["text"]) or self._is_soft_cancel_locked(item["text"])):
                    hk = "chatter"
                seqs = item["seq"]
                for stored in self.items:
                    if stored["seq"] == seqs and stored["kind"] == "pending":
                        stored["kind"] = stored["_kind"] = hk
                        stored["_judged"] = item.get("full", item["text"])
                if best is None or rank[hk] > rank[best]:
                    best = hk
                    best_item = item
            if best == "cancel" and control_allowed:
                self._set_wake_locked("cancel", end_seq, task_hint=best_item["text"], control_allowed=True)
            elif best == "wake_agent":
                self._set_wake_locked("wake_agent", end_seq, task_hint=best_item["text"], control_allowed=control_allowed)
            elif best == "remember":
                self._set_wake_locked("remember", end_seq, task_hint=best_item["text"], control_allowed=control_allowed)
            self._bump_state()

    def use_heuristic(self, error):
        """게이트를 쓸 수 없을 때 화행 규칙으로 계속 듣는다."""
        self.error = f"게이트를 쓸 수 없어 화행 규칙으로 듣는 중: {type(error).__name__}: {error}"
        self.gate_mode = "heuristic"
        self.gate_label = "화행 휴리스틱 (게이트 오류로 전환)"
        batch, _ = self.get_unclassified(0)
        self.apply_heuristic_fallback(batch)

    def _meaningful_chars(self, items):
        return sum(
            len(SOLID.findall(i["text"]))
            for i in items
            if not CHITCHAT_ONLY.match(i["text"])
        )

    def _stuck_since_locked(self, new_items):
        """아직 판별되지 않은 의미 있는 발화가 쌓였으면 그중 가장 오래된 시각."""
        waiting = [i for i in new_items if i["kind"] == "pending"]
        if self.stale_sec <= 0 or self._meaningful_chars(waiting) < 45:
            return None
        return min(i["mono"] for i in waiting)

    def _check_workers_locked(self):
        """맡긴 뒤 소식이 끊긴 카드를 메인에 돌려준다. 다음에 다시 볼 때까지 남은 초를 돌려준다."""
        now, nearest = time.monotonic(), None
        for c in self._running_locked():
            if c["todo"] or not c["_handed"]:
                continue
            left = (c["_beat"] + self.silent_sec if c["_beat"] else c["_handed"] + self.attach_sec) - now
            if left > 0:
                nearest = left if nearest is None else min(nearest, left)
                continue
            c["_stalls"] += 1
            if c["_stalls"] > 2:
                c["status"] = "failed"
                c["payload"] = {"headline": "작업이 응답하지 않아 멈췄습니다. 다시 말하면 새로 시작합니다.", **c["payload"]}
            else:
                c["todo"] = "stalled"
            self._bump_state()
        return nearest

    def _should_wake_locked(self, after, raw=False):
        new_items = [i for i in self.items if i["seq"] > after]
        todo = [c for c in self._running_locked() if c.get("todo")]
        if todo and not raw and not (self.pending_wake and self.pending_wake["seq"] > after):
            # 메인이 다른 일을 하는 사이 판별이 끝난 요청. 번호가 지났어도 놓치지 않는다.
            reason = {"new": "wake_agent", "changed": "update_running"}.get(todo[0]["todo"], "worker_stalled")
            return reason, new_items, {"target_card_id": todo[0]["id"], "task_hint": todo[0]["title"]}
        if not new_items:
            return None, [], {}
        if raw or self.flush_seq > after:
            reason = "flush" if self.flush_seq > after else "raw"
            return reason, new_items, {}
        if self.pending_wake and self.pending_wake["seq"] > after:
            pw = self.pending_wake
            return pw["reason"], new_items, pw

        if self.gate_mode == "heuristic":
            for i in new_items:
                if i["kind"] == "cancel":
                    allowed = (not self.owner_only_control) or (i["who"] == "나")
                    if allowed:
                        return "cancel", new_items, {"control_allowed": True}
            for i in new_items:
                if i["kind"] == "wake_agent":
                    all_remote = all(x["who"] != "나" for x in new_items)
                    return "wake_agent", new_items, {"control_allowed": (not self.owner_only_control) or (not all_remote)}
            for i in new_items:
                if i["kind"] == "remember":
                    return "remember", new_items, {}

        if self.gate_mode != "heuristic":
            # 게이트가 잡담으로 거른 발화는 세지 않는다. 판별이 멈춰 오래 남은 발화만 넘긴다.
            stuck = self._stuck_since_locked(new_items)
            if stuck is not None and time.monotonic() - stuck >= self.stale_sec:
                return "stale_batch", new_items, {}
            return None, new_items, {}

        # 대화 덩어리 / 정체 fallback (휴리스틱 모드)
        meaningful_chars = self._meaningful_chars(new_items)
        if meaningful_chars >= self.batch_chars:
            return "batch", new_items, {}
        if (
            self.stale_sec > 0
            and meaningful_chars >= 45
            and self.last_push_mono > 0
            and time.monotonic() - self.last_push_mono >= self.stale_sec
        ):
            return "stale_batch", new_items, {}
        return None, new_items, {}

    def _active_facts_locked(self):
        return [dict(f) for f in self.facts if f["invalidated_at_seq"] is None]

    def _memory_snapshot_locked(self):
        active = self._active_facts_locked()
        return {
            "goal": self.goal,
            "constraints": [f["value"] for f in active if f["kind"] == "constraint"],
            "decisions": [f["value"] for f in active if f["kind"] == "decision"],
            "facts": [f for f in active if f["kind"] == "fact"][-30:],
            "cards": [public_card(c) for c in list(self.cards.values())[-12:]],
            "lease": dict(self.lease) if (self.lease and self.lease["expires_at"] > time.time()) else None,
        }

    def compact_context(self):
        """워커/서브에이전트 주입용 압축 문맥 (~1,800토큰 / ~3,600자 상한)."""
        with self.cond:
            active = self._active_facts_locked()
            now_mono = time.monotonic()
            recent_90s = [
                {"ts": i["ts"], "who": i["who"], "text": i["text"]}
                for i in self.items
                if now_mono - i.get("mono", now_mono) <= 90.0
            ][-14:]
            cards_brief = [
                {
                    "id": c["id"],
                    "gen_id": c["gen_id"],
                    "status": c["status"],
                    "title": c["title"],
                    "topic_key": c["topic_key"],
                    "notes": c.get("notes", []),
                    "headline": str(c["payload"].get("headline", ""))[:120],
                }
                for c in list(self.cards.values())[-8:]
            ]
            ctx = {
                "goal": self.goal,
                "constraints": [f["value"] for f in active if f["kind"] == "constraint"][-10:],
                "decisions": [f["value"] for f in active if f["kind"] == "decision"][-10:],
                "facts": [{"key": f["key"], "value": f["value"], "url": f["url"]} for f in active if f["kind"] == "fact"][-12:],
                "cards": cards_brief,
                "recent_90s": recent_90s,
            }
            # 상한 방어
            while len(json.dumps(ctx, ensure_ascii=False)) > 3600 and ctx["recent_90s"]:
                ctx["recent_90s"].pop(0)
            while len(json.dumps(ctx, ensure_ascii=False)) > 3600 and ctx["facts"]:
                ctx["facts"].pop(0)
            return ctx

    def _build_payload_locked(self, after, reason, new_items, meta=None, timeout=False):
        meta = meta or {}
        prior = [
            {k: i[k] for k in ("seq", "ts", "who", "text", "kind")}
            for i in self.items
            if i["seq"] <= after
        ][-self.context_window:]
        # 잡담으로 판별된 발화는 최근 것만 싣는다 (긴 통화에서 메인 토큰이 불어나는 것을 막음)
        recent = {i["seq"] for i in new_items[-self.context_window:]}
        kept = [i for i in new_items if i["seq"] in recent or i["kind"] not in ("ignore", "chatter")]
        items = [
            {k: i[k] for k in ("seq", "ts", "who", "text", "again", "kind")}
            for i in kept
        ]
        seq = self.seq
        if items:
            self.last_served = max(self.last_served, items[-1]["seq"])
        else:
            # 판별 중인 발화가 있으면 그 앞까지만 넘긴다. 전부 넘기면 뒤늦은 호출을 놓친다.
            waiting = [i["seq"] for i in self.items if i["seq"] > after and i["kind"] == "pending"]
            if waiting:
                seq = max(after, min(waiting) - 1)
        todo = [
            {k: c.get(k) for k in ("id", "gen_id", "title", "todo", "notes")}
            for c in self._running_locked() if c.get("todo")
        ]
        if reason not in ("peek", "empty", "timeout", "stopped"):
            for c in self.cards.values():
                if c["todo"]:
                    c["todo"] = ""
                    c["_handed"], c["_beat"] = time.monotonic(), 0.0
        return {
            "seq": seq,
            "todo": todo,
            "skipped": len(new_items) - len(kept),
            "notice": self.error,
            "reason": reason,
            "task_hint": meta.get("task_hint", ""),
            "target_card_id": meta.get("target_card_id", ""),
            "topic_key": meta.get("topic_key", ""),
            "control_allowed": meta.get("control_allowed", True),
            "items": items,
            "context": prior,
            "memory": self._memory_snapshot_locked(),
            "paused": self.paused,
            "timeout": timeout,
            "stopped": self.stopping,
        }

    def wait(self, after=0, timeout=1500.0, debounce=1.2, raw=False):
        # 기다리는 것 자체는 활동이 아니다. 활동으로 치면 유휴 자동 종료가 걸리지 않는다.
        with self.cond:
            if after > self.seq:
                after = 0  # 데몬이 다시 시작돼 번호가 처음부터 매겨진 경우
            if timeout <= 0:
                new_items = [i for i in self.items if i["seq"] > after]
                reason = "peek" if new_items else "empty"
                return self._build_payload_locked(after, reason, new_items, timeout=not new_items)

            deadline = time.monotonic() + timeout
            reason, new_items, meta = None, [], {}
            while not self.stopping:
                worker_left = self._check_workers_locked()
                reason, new_items, meta = self._should_wake_locked(after, raw=raw)
                if reason:
                    break
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return self._build_payload_locked(after, "timeout", [], timeout=True)
                wait_for = rem if worker_left is None else min(rem, worker_left + 0.05)
                if self.gate_mode != "heuristic":
                    stuck = self._stuck_since_locked(new_items)
                    if stuck is not None:
                        wait_for = min(wait_for, max(0.05, self.stale_sec - (time.monotonic() - stuck)))
                elif self.stale_sec > 0 and new_items and self.last_push_mono > 0:
                    if self._meaningful_chars(new_items) >= 45:
                        stale_rem = self.stale_sec - (time.monotonic() - self.last_push_mono)
                        if stale_rem > 0:
                            wait_for = min(wait_for, stale_rem)
                self.cond.wait(wait_for)

            if self.stopping:
                return self._build_payload_locked(after, "stopped", [], timeout=False)

            if debounce > 0 and reason not in ("cancel", "flush"):
                max_end = min(deadline, time.monotonic() + debounce * 2.5)
                last_version = self.version
                while not self.stopping:
                    if self.pending_wake and self.pending_wake["reason"] == "cancel" and self.pending_wake["seq"] > after:
                        reason = "cancel"
                        meta = self.pending_wake
                        break
                    wait_until = min(max_end, time.monotonic() + debounce)
                    rem = wait_until - time.monotonic()
                    if rem <= 0:
                        break
                    self.cond.wait(rem)
                    if self.pending_wake and self.pending_wake["reason"] == "cancel" and self.pending_wake["seq"] > after:
                        reason = "cancel"
                        meta = self.pending_wake
                        break
                    if self.version == last_version:
                        break
                    last_version = self.version

            if reason == "flush" and self.flush_seq <= self.seq:
                self.flush_seq = 0
            if self.pending_wake and self.pending_wake["seq"] <= self.seq:
                self.pending_wake = None
            _, final_items, _ = self._should_wake_locked(after, raw=True)
            return self._build_payload_locked(after, reason or "wake_agent", final_items, meta=meta, timeout=False)

    # ---------- 바이템포럴 RAM 원장 ----------
    def _add_fact_locked(self, kind, key, value, url="", who=""):
        key = (key or value[:24]).strip()
        value = (value or "").strip()
        if not value and not key:
            return
        if kind != "fact":  # 같은 약속을 되풀이해 말하면 더 자세한 쪽 하나만 남긴다
            for f in self.facts:
                if f["invalidated_at_seq"] is None and f["kind"] == kind:
                    if says_no_more(value, f["value"]):
                        key, value = f["key"], f["value"]
                        f["invalidated_at_seq"] = self.seq
                    elif says_no_more(f["value"], value) or only_number_changed(value, f["value"]):
                        f["invalidated_at_seq"] = self.seq
        for f in self.facts:
            if f["invalidated_at_seq"] is None and f["kind"] == kind and f["key"] == key:
                f["invalidated_at_seq"] = self.seq
        self._fact_id += 1
        self.facts.append({
            "id": self._fact_id,
            "kind": kind,
            "key": key,
            "value": value,
            "url": url.strip() if url and re.match(r"^https?://", url.strip(), re.I) else "",
            "who": who or "",
            "valid_from_seq": self.seq,
            "invalidated_at_seq": None,
            "ts": time.strftime("%H:%M:%S"),
        })
        if len(self.facts) > 300:
            self.facts = self.facts[-300:]

    def _invalidate_fact_locked(self, kind, text):
        text = (text or "").strip()
        if not text:
            return
        exact_hit = False
        for f in self.facts:
            if f["invalidated_at_seq"] is None and f["kind"] == kind and (f["key"] == text or f["value"] == text):
                f["invalidated_at_seq"] = self.seq
                exact_hit = True
        if not exact_hit:
            for f in self.facts:
                if f["invalidated_at_seq"] is None and f["kind"] == kind and (text in f["key"] or text in f["value"]):
                    f["invalidated_at_seq"] = self.seq

    def update_memory(self, op, data):
        with self.cond:
            self.touch()
            if op == "goal":
                self.goal = str(data.get("text", "")).strip()
            elif op == "constraint":
                text = str(data.get("text", "")).strip()
                if text:
                    self._add_fact_locked("constraint", text[:24], text, who=str(data.get("who", "")))
            elif op == "rm_constraint":
                self._invalidate_fact_locked("constraint", data.get("text", ""))
            elif op == "decision":
                text = str(data.get("text", "")).strip()
                if text:
                    self._add_fact_locked("decision", text[:24], text, who=str(data.get("who", "")))
            elif op == "rm_decision":
                self._invalidate_fact_locked("decision", data.get("text", ""))
            elif op == "fact":
                key = str(data.get("key", "")).strip()
                val = str(data.get("value", "")).strip()
                if key or val:
                    self._add_fact_locked("fact", key, val, url=str(data.get("url", "")), who=str(data.get("who", "")))
            elif op == "rm_fact":
                self._invalidate_fact_locked("fact", data.get("key", ""))
            elif op == "clear":
                self.goal = ""
                self.facts = []
                self.cards = {}
                self.topic_last_wake = {}
                self.pending_wake = None
                self.lease = None
            self._bump_state()
            return self._memory_snapshot_locked()

    # ---------- 범용 브리핑/작업 카드 (gen_id 세대 관리) ----------
    def card_start(self, data):
        cid = str(data.get("id", "")).strip() or f"c{len(self.cards) + 1}"
        title = str(data.get("title", "")).strip() or cid
        topic_key = normalize_topic(data.get("topic_key") or "")
        subagent_id = str(data.get("subagent_id") or "").strip()
        with self.cond:
            self.touch()
            prev = self.cards.get(cid)
            for other in list(self.cards.values()):
                # 메인이 자기 이름으로 같은 카드를 만들면 아직 맡기지 않은 자동 카드는 치운다
                if topic_key and other["id"] != cid and other["id"][:1] == "a" and other["topic_key"] == topic_key \
                        and other["status"] == "running" and not other["payload"]:
                    del self.cards[other["id"]]
            gen = (prev["gen_id"] + 1) if prev else 1
            card_type = str(data.get("card_type") or "summary")
            raw_payload = data.get("payload")
            card = {
                "id": cid,
                "gen_id": gen,
                "topic_key": topic_key,
                "title": title,
                "status": "running",
                "card_type": card_type,
                "payload": tidy_payload(card_type, raw_payload) if isinstance(raw_payload, (dict, list)) and raw_payload else {},
                "sources": data.get("sources") if isinstance(data.get("sources"), list) else [],
                "subagent_id": subagent_id,
                "notes": [],
                "todo": "",
                "started": time.time(),
                "updated": time.strftime("%H:%M:%S"),
                "_said": [],
                "_fresh": [],  # 워커가 아직 못 받은 조건
                "_handed": time.monotonic(),  # 메인에 넘긴 때
                "_beat": 0.0,  # 워커의 마지막 연락
                "_stalls": 0,
            }
            self.cards[cid] = card
            if len(self.cards) > 30:
                oldest = next(iter(self.cards))
                del self.cards[oldest]
            self._bump_state()
            return public_card(card)

    def card_brief(self, cid):
        """워커가 일을 받아 간다. 여기까지 들어온 조건은 전달된 것으로 친다."""
        with self.cond:
            self.touch()
            card = self.cards.get(cid)
            if not card or card["status"] != "running":
                return 404, {"ok": False, "error": "card_not_running"}
            card["_beat"], card["_fresh"], card["todo"] = time.monotonic(), [], ""
            self.cond.notify_all()
            return 200, {
                "ok": True,
                "card": {**public_card(card), "said": card["_said"]},
                "space": f"{self.space}-{cid}",
                "words": self.words,
                "context": self.compact_context(),
            }

    def card_update(self, data):
        cid = str(data.get("id", "")).strip()
        expected_gen = data.get("expected_gen")
        with self.cond:
            self.touch()
            card = self.cards.get(cid)
            if not card:
                return 404, {"ok": False, "error": "card_not_found"}
            if expected_gen is not None and (int(expected_gen) != card["gen_id"] or card["status"] == "cancelled"):
                return 409, {
                    "ok": False,
                    "stale": True,
                    "current_gen": card["gen_id"],
                    "status": card["status"],
                }
            if data.get("title"):
                card["title"] = str(data["title"]).strip()
            if data.get("card_type") in ("summary", "table", "calc", "checklist", "links"):
                card["card_type"] = data["card_type"]
            if isinstance(data.get("payload"), (dict, list)):
                card["payload"] = tidy_payload(card["card_type"], data["payload"])
            if isinstance(data.get("sources"), list):
                card["sources"] = [
                    {"title": str(s.get("title") or s.get("url", ""))[:80], "url": str(s.get("url", ""))}
                    for s in data["sources"]
                    if isinstance(s, dict) and re.match(r"^https?://", str(s.get("url", "")), re.I)
                ][:12]
            if data.get("status") in ("running", "done", "failed"):
                card["status"] = data["status"]
            fresh = []
            if expected_gen is not None:  # 워커의 연락. 그새 나온 조건을 답장에 실어 보낸다
                card["_beat"], card["_stalls"], card["todo"] = time.monotonic(), 0, ""
                fresh, card["_fresh"] = card["_fresh"], []
                if fresh and card["status"] != "failed":
                    card["status"] = "running"
            card["updated"] = time.strftime("%H:%M:%S")
            self._bump_state()
            res = {"ok": True, "card": public_card(card), "new_conditions": fresh}
            if card["status"] == "done" and not any(card["payload"].get(k) for k in SHOWN_KEYS):
                res["warning"] = "보드에 보일 내용이 없다. headline과 본문(headers/rows, items, bullets)을 다시 올려라."
            return 200, res

    def card_cancel(self, cid):
        with self.cond:
            self.touch()
            card = self.cards.get(cid)
            if not card:
                return 404, {"ok": False, "error": "card_not_found"}
            card["status"] = "cancelled"
            card["gen_id"] += 1
            card["updated"] = time.strftime("%H:%M:%S")
            # 해당 카드가 들고 있던 브라우저 락 자동 해제
            if self.lease and self.lease.get("card_id") == cid:
                self.lease = None
            self._bump_state()
            return 200, {"ok": True, "card": public_card(card)}

    # ---------- 단일 브라우저 1슬롯 락 ----------
    def lease_acquire(self, holder, card_id="", ttl=120.0, wait=30.0):
        deadline = time.monotonic() + max(0.0, float(wait))
        ttl = max(5.0, float(ttl))
        with self.cond:
            self.touch()
            while not self.stopping:
                now = time.time()
                if self.lease is None or self.lease["expires_at"] <= now:
                    lease = {
                        "lease_id": secrets.token_hex(8),
                        "holder": str(holder or "worker")[:60],
                        "card_id": str(card_id or "")[:40],
                        "expires_at": now + ttl,
                    }
                    self.lease = lease
                    self._bump_state()
                    return 200, {"ok": True, **lease}
                rem = min(deadline - time.monotonic(), self.lease["expires_at"] - now)
                if rem <= 0:
                    return 409, {
                        "ok": False,
                        "holder": self.lease["holder"],
                        "card_id": self.lease["card_id"],
                        "expires_at": self.lease["expires_at"],
                    }
                self.cond.wait(min(rem, 1.0))
            return 503, {"ok": False, "error": "stopping"}

    def lease_release(self, lease_id="", force=False):
        with self.cond:
            self.touch()
            if self.lease is None:
                return {"ok": True, "released": False}
            if force or (lease_id and self.lease["lease_id"] == lease_id):
                self.lease = None
                self._bump_state()
                return {"ok": True, "released": True}
            return {"ok": False, "released": False, "error": "lease_mismatch"}

    # ---------- 제어 & 상태 ----------
    def flush(self):
        with self.cond:
            self.touch()
            self.flush_seq = max(self.flush_seq, self.seq)
            if self.seq > 0:
                self._bump_state()
            return self.seq

    def set_paused(self, value):
        with self.cond:
            self.touch()
            self.paused = bool(value)
            self._bump_state()
            return self.paused

    def status(self, include_full=True):
        with self.cond:
            sources = {
                s: {
                    "enabled": c.enabled,
                    "name": c.device_name,
                    "device": c.device_id,
                    "level": round(c.level, 4),
                    "error": c.error,
                }
                for s, c in self.captures.items()
            }
            idle_left = (
                round(max(0.0, self.idle_timeout - (time.monotonic() - self.last_active)), 1)
                if self.idle_timeout > 0
                else None
            )
            payload = {
                "ready": self.ready,
                "paused": self.paused,
                "stopping": self.stopping,
                "error": self.error,
                "gate_mode": self.gate_mode,
                "gate_label": self.gate_label,
                "gate_usage": self.gate_usage,
                "owner_only_control": self.owner_only_control,
                "seq": self.seq,
                "state_rev": self.state_rev,
                "last_served": self.last_served,
                "pending": max(0, self.seq - self.last_served),
                "idle_left_sec": idle_left,
                "sources": sources,
            }
            if include_full:
                payload["memory"] = self._memory_snapshot_locked()
                payload["recent"] = [
                    {k: i[k] for k in ("seq", "ts", "who", "text", "kind")}
                    for i in list(self.items)[-40:]
                ]
                payload["words"] = self.words
            return payload

    def stop(self):
        with self.cond:
            self.stopping = True
            for c in self.captures.values():
                c.enabled = False
            self._bump_state()
