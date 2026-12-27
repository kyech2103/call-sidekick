"""저사양 모드에서 쓸 모델과 노력 수준을 견준다. 정답이 붙은 대화(check_topics.py)에서 고른 문제를 푼다. 구독 한도를 쓴다.
사용법: check_models.py claude-sonnet:sonnet:low claude-haiku:haiku:medium codex::low codex:gpt-5.6-luna:low  (이름:모델:수준)"""
import asyncio, sys, time
sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")
from agent import PROMPT, AgentBrain

src = open("tests/check_topics.py", encoding="utf-8").read(); space = {}
exec(src[src.index("TALKS = {}"):src.index("async def main")], space)
cases = []
for talk in space["TALKS"].values():
    now = None
    for i, (who, text, want) in enumerate(talk):
        if not want.startswith("?"): cases.append((now, [(w, t) for w, t, _ in talk[max(0, i - 4):i]], (who, text), want))
        if want != "keep": now = want.strip("?").split("|")[0]
some = lambda l, n=10: l[::max(1, len(l) // n)][:n]
# 화면 주제에 대한 질문. True면 답을 찾아 줘야 한다
ASKS = [("렘넌트 2", "그거 몇 명이서 같이 할 수 있어?", True), ("에펠탑", "저거 높이가 몇 미터야?", True), ("다이소 무선 마우스", "그거 얼마래?", True), ("아바타 3", "그거 언제 개봉했지?", True),
        ("렘넌트 2", "너 오늘 몇 시까지 할 거야?", False), ("에펠탑", "너 언제 갔다 왔어?", False)]
picked = [(*c, None) for c in some([c for c in cases if c[3] != "keep"]) + some([c for c in cases if c[3] == "keep"])] + [(now, [], ("상대", said), "keep", ask) for now, said, ask in ASKS]

async def one(name, model, effort):
    gate, rows = asyncio.Semaphore(3), []
    async def solve(now, older, new, want, ask):
        async with gate:
            b = AgentBrain(name); b.model, b.effort = model or None, effort
            await b.start(); await b.prewarm(PROMPT); await asyncio.sleep(2.5)
            t = time.monotonic()
            try: p = await b.decide(now, older, [new])
            except Exception as e: p = {"action": "오류", "title": str(e)[:90], "image_query": ""}
            took = time.monotonic() - t; await b.close()
            right = p["action"] == "keep" if want == "keep" else p["action"] == "switch" and any(w in (p["title"] + p["image_query"]).replace(" ", "") for w in want.replace(" ", "").split("|"))
            if ask is not None: right = right and bool(p.get("ask")) == ask
            rows.append((right, "질문" if ask is not None else "유지" if want == "keep" else "전환", took, b.usage, new[1][:36], want if ask is None else ask, p.get("ask") or p["title"] or "유지"))
    await asyncio.gather(*[solve(*c) for c in picked])
    parts = [f"{k} {sum(r[0] for r in rows if r[1] == k)}/{sum(r[1] == k for r in rows)}" for k in ("전환", "유지", "질문")]
    mean = lambda f: sum(f(r) for r in rows) / len(rows)
    print(f"{name} {model or '기본 모델'} {effort} | {', '.join(parts)} | 평균 {mean(lambda r: r[2]):.1f}초 | 한 번에 읽기 {mean(lambda r: r[3]['input']):.0f} 쓰기 {mean(lambda r: r[3]['output']):.0f}토큰", flush=True)
    for r in rows:
        if not r[0]: print("   X", r[4], "| 기대", r[5], "| 답", r[6], flush=True)

async def main():
    for spec in sys.argv[1:]: await one(*spec.split(":"))
if __name__ == "__main__": asyncio.run(main())
