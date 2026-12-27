"""화면 주제에 대해 물은 말에 답하는지 본다. 진짜 AI와 진짜 검색을 쓴다. 사용법: check_reply.py [--proof 폴더]
답 칸은 정답에 들어가야 하는 말(정규식). None은 검색해서 답할 질문이 아닌 것."""
import asyncio, re, sys, time
from pathlib import Path
sys.path.insert(0, "."); sys.stdout.reconfigure(encoding="utf-8")
from app import BROWSERS, DATA, MODEL, SERVER_EXE
from brain import Brain
from media import Media, open_address
from proof import shoot

CASES = [  # (화면 주제, 앞 대화, 방금 말, 답)
    ("렘넌트 2", [("상대", "요즘 렘넌트 투 하는데 보스가 개어려워")], [("나", "그거 몇 명이서 같이 할 수 있어?")], r"(?<!\d)3 ?(명|인)|세 ?명"),
    ("렘넌트 2", [("상대", "요즘 렘넌트 투 하는데 보스가 개어려워")], [("나", "언제 나온 거야 그거?")], r"2023"),
    ("초롱아귀", [("상대", "심해에 사는 초롱아귀 징그럽더라")], [("나", "와 근데 불은 왜 켜는 거야?")], r"먹이|유인|사냥"),
    ("에펠탑", [("상대", "나 작년에 에펠탑 보고 왔잖아")], [("나", "그거 높이가 몇 미터야?")], r"3[0-3]\d"),
    ("기생충", [("상대", "기생충 다시 봤는데 또 재밌더라")], [("나", "그거 감독이 누구였지?")], r"봉준호"),
    ("한라산", [("나", "이번에 한라산 가려고")], [("상대", "거기 높이 얼마나 돼?")], r"1,?9[45]\d"),
    ("김치찌개", [("나", "저녁에 김치찌개 먹었어")], [("상대", "그거 칼로리 얼마나 되냐?")], r"\d+ ?(kcal|칼로리|㎉)"),
    ("스타듀 밸리", [("상대", "스타듀 밸리 시작했어")], [("나", "그거 혼자 만든 게임이라며, 만든 사람이 누구야?")], r"에릭|바론|배런|ConcernedApe|Barone"),
    ("골든 리트리버", [("상대", "우리 집 골든 리트리버 키우기로 했어")], [("나", "걔네 보통 몇 살까지 살아?")], r"1[0-4]"),
    ("청약 가점제", [("상대", "가점이 뭔지 모르겠어")], [("나", "만점이 몇 점인데?")], r"84"),
    # 답할 질문이 아닌 말. 앞 대화의 질문을 다시 꺼내면 안 된다
    ("렘넌트 2", [("상대", "렘넌트 투 하는데 보스가 개어려워"), ("나", "오 재밌겠다. 그거 언제 나온 거야?"), ("상대", "몇 명이서 할 수 있어?")], [("상대", "야 근데 너 저녁은 먹었어?")], None),
    ("렘넌트 2", [("상대", "렘넌트 투 하는데 보스가 개어려워"), ("나", "오 재밌겠다. 그거 언제 나온 거야?"), ("상대", "몇 명이서 할 수 있어?")], [("나", "아 진짜? 대박이네 그거")], None),
    ("에펠탑", [("상대", "에펠탑 보고 왔잖아"), ("나", "그거 높이가 몇 미터야?")], [("상대", "몰라 엄청 높던데? 근데 너 언제 와?")], None),
    ("렘넌트 2", [("상대", "렘넌트 투 하는데 보스가 개어려워")], [("상대", "세 명까지 되는데 너 스팀에 있냐?")], None),
    ("한라산", [("나", "이번에 한라산 가려고")], [("상대", "좋겠다 너 누구랑 가는데?")], None),
    ("김치찌개", [("나", "저녁에 김치찌개 먹었어")], [("상대", "맛있었어? 나도 사 줘")], None),
    ("기생충", [("상대", "기생충 다시 봤어")], [("나", "우리 내일 몇 시에 만나?")], None),
    ("골든 리트리버", [("상대", "골든 리트리버 키우기로 했어")], [("나", "진짜? 대박 이름 뭐로 지을 거야?")], None),
    ("에펠탑", [("상대", "작년에 에펠탑 보고 왔잖아")], [("나", "그때 사진 왜 안 보여줬어?")], None),
]

UNSEEN = [  # 지시문을 고칠 때 보지 않은 문항 (--unseen)
    ("젤다의 전설 티어스 오브 더 킹덤", [("상대", "나 젤다 왕눈 이제야 시작했어")], [("나", "그거 언제 나왔더라?")], r"2023"),
    ("후지산", [("나", "비행기에서 후지산 봤어")], [("상대", "우와 거기 높이가 얼마지?")], r"3,?77\d"),
    ("오징어 게임", [("상대", "오징어 게임 다시 보는 중")], [("나", "거기 상금이 총 얼마였지?")], r"456억"),
    ("아메리카노", [("나", "아메리카노 벌써 세 잔째야")], [("상대", "한 잔에 카페인이 얼마나 들어 있는데?")], r"\d+ ?(mg|밀리그램|㎎)"),
    ("카피바라", [("상대", "카피바라 너무 귀여워")], [("나", "걔네 몸무게 얼마나 나가?")], r"[3-7]\d"),
    ("마라톤", [("나", "나 내년에 풀코스 마라톤 나가 보려고")], [("상대", "풀코스가 정확히 몇 킬로야?")], r"42"),
    ("넷플릭스", [("상대", "넷플릭스 또 볼 거 없다")], [("나", "광고 없는 거 한 달에 얼마야 요즘?")], r"13,?500|17,?000"),
    ("타이타닉", [("상대", "타이타닉 재개봉했대")], [("나", "그거 상영 시간이 몇 시간이었지?")], r"3시간|19[45]분|195"),
    ("후지산", [("나", "비행기에서 후지산 봤어")], [("상대", "부럽다. 선물은 뭐 사 왔어?")], None),
    ("카피바라", [("상대", "카피바라 너무 귀여워")], [("나", "너 닮았는데? 아니야?")], None),
    ("넷플릭스", [("상대", "넷플릭스 또 볼 거 없다")], [("나", "그럼 나가서 뭐 먹을까?")], None),
    ("마라톤", [("나", "마라톤 나가 보려고")], [("상대", "미쳤어? 왜 그래 갑자기")], None),
]


async def main():
    cases = UNSEEN if "--unseen" in sys.argv else CASES
    folder = Path(sys.argv[sys.argv.index("--proof") + 1]) if "--proof" in sys.argv else None
    exe = next((b for b in BROWSERS if Path(b).exists()), None)
    brain, media = Brain(SERVER_EXE, MODEL), Media()
    await brain.start(DATA / "llama.log")
    right = wrong = quiet = proofs = 0
    times = []
    for n, (title, older, new, want) in enumerate(cases):
        t = time.monotonic()
        asked = await brain.asked(title, older, new)
        found = None
        if asked:
            async for sources in media.evidence(asked[1], title):
                if sources and (found := await brain.reply(asked[0], sources)):
                    break
        took = time.monotonic() - t
        if want is None:
            quiet += found is None
            print("O" if not found else "X", f"{took:.1f}초", new[-1][1], "→", asked, found and found["a"])
            continue
        ok = bool(found and re.search(want, found["a"]))
        right += ok; wrong += bool(found) and not ok; times.append(took)
        print("O" if ok else "X", f"{took:.1f}초", title, "/", asked, "→", found and (found["a"], found["more"], found["url"]))
        if folder and found:
            t = time.monotonic(); jpg = await shoot(exe, open_address(found["url"]), found["quote"]); proofs += bool(jpg)
            print("   출처 화면", f"{time.monotonic() - t:.1f}초", bool(jpg))
            if jpg:
                (folder / f"proof{n}.jpg").write_bytes(jpg)
    asks = sum(c[3] is not None for c in cases)
    print(f"맞은 답 {right}/{asks} | 틀린 답 {wrong} | 잡담에 답하지 않음 {quiet}/{len(cases) - asks} | 평균 {sum(times) / len(times):.1f}초" + (f" | 출처 화면 {proofs}" if folder else ""))
    await brain.close(); await media.close()

if __name__ == "__main__":
    asyncio.run(main())
