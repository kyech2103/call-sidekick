"""값이 바뀌는 주제에서 최신 자료를 가져오는지 본다. 진짜 AI와 진짜 검색을 쓴다. 답이 계속 바뀌므로 채점하지 않고 사람이 읽는다."""
import asyncio, re, sys, time
sys.path.insert(0, "."); sys.stdout.reconfigure(encoding="utf-8")
from app import DATA, MODEL, SERVER_EXE, board_queries
from brain import Brain, keep_heard_models, newest
from media import Media

SAID = [
    "야 내년 최저임금 얼마로 오른대?", "넷플릭스 요금 또 오른 거 알아? 개비싸", "아이폰 이번에 새로 나온 거 봤어? 접히는 거 나왔다던데", "환율 미쳤더라 일본 여행 가려는데 엔화가 얼마야 지금",
    "한국은행이 기준금리 또 내렸대 우리 집 대출 이자 좀 줄겠다", "그래픽카드 5070 Ti 살까 하는데 가격이 또 올랐더라", "올해 한국시리즈 누가 우승했더라? 나 야구 안 봐서", "청년도약계좌 그거 없어졌다며 대신 뭐 나왔대",
]


async def main():
    brain, media = Brain(SERVER_EXE, MODEL), Media()
    await brain.start(DATA / "llama.log")
    for said in sys.argv[1:] or SAID:  # 볼 말을 직접 줄 수도 있다
        t = time.monotonic()
        plan = keep_heard_models(await brain.decide(None, [], [("상대", said)]), [said])
        print("##", said, "→", plan["action"], plan["title"], plan["prefer"], "/", plan["search"])
        if plan["action"] == "keep":
            continue
        if plan["prefer"] in ("facts", "compare"):
            sources, sites, _ = await media.pages(plan["title"], newest(plan["search"]))
        else:
            sources, sites, _ = await media.texts(plan["title"], *board_queries(plan))
        made = await brain.board(plan["title"], plan["about"], plan["prefer"], sources)
        print(f"   {time.monotonic() - t:.1f}초, 자료에 나온 해 {sorted(set(re.findall(r'20[12][0-9]', sources)))[-3:]}, {sites}\n   {made['summary']}")
        print("  ", " | ".join(" : ".join(i.values()) for i in made["items"]), flush=True)
    await brain.close(); await media.close()

if __name__ == "__main__":
    asyncio.run(main())
