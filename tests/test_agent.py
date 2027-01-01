"""에이전트 연결부의 규칙을 가짜 답으로 확인한다. 토큰을 쓰지 않는다."""
import sys
sys.path.insert(0, ".")
from agent import AGENTS, AgentBrain, explain_failure, read_json, to_plan

assert to_plan(read_json('{"keep":1}'))["action"] == "keep"
p = to_plan(read_json('네!\n```json\n{"title":"공매도","show":"explain","summary":"설명입니다.","items":[{"name":"a","text":"b"},{"name":"c","text":"d"}]}\n```'))
assert p["action"] == "switch" and p["image_query"] == "공매도" and len(p["made"]["items"]) == 2 and p["about"]
assert to_plan({"title": "A vs B", "show": "compare", "items": [{"name": "x", "a": "1", "b": "2"}] * 3})["made"]["items"] == []  # 비교할 이름이 없다
assert to_plan({"title": "라면", "show": "이상한값", "items": "글자", "common": True})["prefer"] == "image"
assert "한도" in explain_failure("antigravity", "RESOURCE_EXHAUSTED (code 429): Individual quota reached")
assert "로그인" in explain_failure("claude", "Failed to authenticate: this login reached its time limit")
from brain import Saver
broken = to_plan(read_json('{"title":"나나이모(Nanaimo)","ko":"나나이모 바","show":"image","summary":"캐나다 도시입니다.","items":[{"name":"a" "b"}'))
assert broken["title"] == "나나이모" and broken["image_query"] == "나나이모 바" and broken["action"] == "switch"  # 깨진 답에서도 건진다
s = Saver(enough=90, wait=12, least=25, gap=6, skip=True)
assert s.verdict(30, 3, False, False, 100) == "wait"  # 조금 말했다
assert s.verdict(30, 13, False, False, 110) == "ask"  # 시간이 지났다
assert s.verdict(200, 20, True, False, 113) == "wait"  # 방금 물었다
assert s.verdict(200, 20, False, True, 120) == "skip"  # 지금 화면 얘기를 계속한다
assert s.verdict(200, 20, False, True, 121) == "skip" and s.verdict(200, 20, False, True, 122) == "ask"  # 두 번 넘겼으면 묻는다
assert s.verdict(12, 1, True, True, 130) == "ask"  # "그게 뭐야?"
assert AgentBrain("claude-haiku").spare is None and hasattr(AgentBrain, "prewarm")
assert AGENTS["antigravity"][2] == "gemini-helium-low" and AgentBrain("antigravity")._agy_proc is None
# 통화를 듣는 Antigravity는 도구가 없는 에이전트로 띄운다
import asyncio, tempfile; from pathlib import Path
with tempfile.TemporaryDirectory() as tmp:
    b = AgentBrain("antigravity"); b.exe, b.home = "있음", Path(tmp); asyncio.run(b.start())
    assert "excludeDefaultComponents: true" in (b.home / ".agents/agents/listener.md").read_text("utf-8")
# 가격처럼 바뀌는 것과 AI가 모르는 것은 외운 내용 대신 검색 자료로 설명한다
from app import FACT, goes_stale
from brain import checked_board
plan = lambda show, title, summary="설명": to_plan({"title": title, "ko": title, "show": show, "summary": summary})
assert goes_stale(plan("facts", "RTX 5070 Ti")) and goes_stale(plan("explain", "최저임금")) and goes_stale(plan("video", "새로 나온 게임", ""))
assert not goes_stale(plan("steps", "보이스피싱")) and not goes_stale(plan("image", "카파도키아 열기구"))
# 화면 주제에 대한 질문은 유지하라는 답에 함께 온다
assert to_plan({"keep": 1, "ask": "렘넌트 2는 몇 명이 하나요?"})["ask"] and not to_plan({"keep": 1})["ask"]
assert FACT.search("그거 얼마래") and FACT.search("몇 명이서 해") and not FACT.search("얼마나 웃기던지") and not FACT.search("아 배고프다")
row = lambda name, text: {"name": name, "text": text}
made = checked_board({"summary": "", "items": [row("현재 환율", "100엔당 824원"), row("환율", "820원 (2026년 12월)"), row("가격", "자료에 가격 없음"), row("뜻", "돈을 바꾸는 비율")]}, "엔화 환율", "explain", "100엔 824원 820원 2026년 12월")
assert [i["text"] for i in made["items"]] == ["100엔당 824원 (날짜 미확인)", "820원 (2026년 12월)", "돈을 바꾸는 비율"], made
assert all(a[3] == "low" for a in (AGENTS["claude-sonnet"], AGENTS["codex"]))
print("에이전트 연결부 테스트 통과")
