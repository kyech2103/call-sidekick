import sys; sys.path.insert(0, ".")
from media import confirm, pick_images, rename, verify_names
duo = ["듀오링고 후기", "듀오링고 한국어 서비스", "마케팅 고수 초록 부엉이", "듀오링고의 특징", "앱 추천"]
assert verify_names("주오링고 앱", duo) == {"주오링고": "듀오링고"}
assert verify_names("듀오링고 앱", duo) == {}
assert verify_names("키실 비하인드", ["비하인드 컷", "촬영 비하인드", "무신사 비하인드", "드라마 비하인드", "컨텐츠"]) is None
assert verify_names("카파도키아 열기구", ["카파도키아 열기구"] * 6) == {}
assert verify_names("게임 캐릭터 또니", ["게임 캐릭터 순위"] * 6) is None  # 검색에 나오지 않는 말이 섞여 있다
assert verify_names("파월과 연준", ["연준 파월 의장"] * 6) == {}  # 조사는 떼고 찾는다
assert rename({"title": "주오링고", "made": {"items": [{"name": "주오링고 앱"}]}, "common": True}, "주오링고", "듀오링고") == {"title": "듀오링고", "made": {"items": [{"name": "듀오링고 앱"}]}, "common": True}
assert pick_images(["파인애플 피자", "Hawaiian pizza"], [("a", "파인애플 사진"), ("https://i.ytimg.com/b", "파인애플 피자 먹방"), ("c", "Best Hawaiian Pizza")]) == ["c", "https://i.ytimg.com/b", "a"]
assert pick_images(["환율", "exchange rate"], [("a", "Dole Fruit Pouch Peach"), ("b", "늑대")]) == []  # 상관없는 사진을 띄우느니 비운다
videos = ["Remnant 2 Sold 1 Million Copies", "Short Gameplay Review - Remnant 2", "✔ 렘넌트 2 | 심플한 영상 리뷰", "소울라이크 램넌트2 완벽리뷰", "총 쏘는 다크소울"]
junk = ["Girl Middle Names that Start with A"] * 12
assert confirm("렘넌트 2", "Remnant 2", junk, videos) == {} == confirm("렘넌트 2", "", [], videos)  # 사진 검색이 엉뚱해도 영상에 있으면 진짜
assert confirm("렘런트 2", "Remnant 2", junk, videos) == {}  # 조금 잘못 들었어도 영어 이름이 맞으면 진짜
assert confirm("키실 비하인드", "", [], ["촬영 비하인드", "배그 모바일", "한강공원", "드라마 비하인드", "키 크는 법"]) is None
assert confirm("키실 비하인드", "", ["촬영 비하인드"] * 6, []) is None
assert verify_names("아무거나", []) == {}  # 검색이 실패했을 때는 판단하지 않는다
print("이름 확인 테스트 통과")
from brain import drop_invented
made = lambda: {"summary": "2024년에 시작", "items": [{"name": "a", "text": "금리 3.5%"}, {"name": "b", "text": "금리 9.9%"}, {"name": "c", "text": "쉬운 말"}]}
kept = drop_invented(made(), "기준금리는 3.5% 이다")
assert [i["name"] for i in kept["items"]] == ["a", "c"] and kept["summary"] == ""  # 자료에 없는 9.9와 2024는 빠진다
assert drop_invented(made(), "숫자 없는 자료")["items"] == []
print("지어낸 숫자 거르기 테스트 통과")
from brain import keep_heard_models
fix = lambda title, *said: keep_heard_models({"title": title, "image_query": title, "search": title + " 스펙 가격"}, list(said))
assert fix("RTX 5070 Ti vs RX 7900 XT", "RTX 5070 Ti저 9070 XT 중에 뭐")["search"] == "RTX 5070 Ti vs 9070 XT 스펙 가격"
assert keep_heard_models({"title": "RX 7900 XT", "about": "9070 XT 고민"}, ["9070 XT 어때"])["title"] == "9070 XT"  # 설명에는 맞게 적었다
assert fix("RTX 4070 Ti Super", "이번에 9070 XT로 가려고")["title"] == "9070 XT"
assert fix("RTX 4090", "라거온 9070 그래픽카드 가격")["title"] == "9070"
assert fix("RTX 5070 Ti", "오공칠공 티아이 어때")["title"] == "RTX 5070 Ti"  # 숫자를 말로 풀어 들었다
assert fix("RTX 4090", "사공구공 예산 3000 이면 되나, 1500원 2026년")["title"] == "RTX 4090"  # 모델 번호가 아닌 숫자
assert fix("RTX 4090", "9070이랑 5080 말고")["title"] == "RTX 4090"  # 어느 것인지 모른다
assert fix("RTX 5090", "RTX 5090", "4K 되나 1440 해상도")["title"] == "RTX 5090"  # 앞에서 말한 번호
assert fix("9800X3D", "7800X3D 쓰는데", "9800X3D 어때")["title"] == "9800X3D"
print("들은 모델 번호 지키기 테스트 통과")

from app import is_central, same_topic
assert same_topic("카파도키아 열기구", "카파도키아 열기구 가격") and same_topic("밴쿠버", "벤쿠버") and same_topic("좀비 디펜스 2", "얼티밋 좀비 디펜스 2")
assert not same_topic("피자", "피자라면") and not same_topic("피자", "파인애플 피자") and not same_topic("환율", "관세")
lamb, duo = {"title": "양고기"}, {"title": "듀오링고 앱"}
assert not is_central(lamb, "양고기 새우 보고", None, 100)  # 한마디
assert is_central(lamb, "양고기 냄새 나잖아", (lamb, 95), 100)  # 이어진 화제
assert not is_central(lamb, "양고기 냄새 나잖아", (lamb, 60), 100)  # 너무 오래된 언급
assert not is_central(duo, "듀오링고 깔았어", (lamb, 95), 100)  # 다른 화제
assert is_central(duo, "듀오링고가 뭐야", None, 100)  # 물어봄
from brain import unfinished_board
assert unfinished_board('{"summary": "쓰는 중') is None  # 끝까지 적힌 것만 띄운다
part = unfinished_board('{"summary": "접는 \\"폰\\"", "items": [{"name": "가격", "text": "329만원"}, {"name": "출시')
assert part == {"summary": '접는 "폰"', "items": [{"name": "가격", "text": "329만원"}]}, part
wage = {"title": "최저임금", "kind": "common"}
assert is_central(wage, "내년 최저임금 얼마로 정해졌대", None, 100) and not is_central(wage, "최저임금 받고 일해", None, 100)  # 값을 물으면 한마디여도 띄운다
assert is_central({"title": "아이폰 17 vs 갤럭시 S25"}, "카메라는", ({"title": "아이폰 vs 갤럭시"}, 95), 100)
assert not is_central({"title": "라면 vs 우동"}, "우동", ({"title": "아이폰 vs 갤럭시"}, 95), 100)
from app import is_vague
for t in ("", "none", "게임 내 절벽 위치", "디스코드 서버", "날짜 계산", "서류 전형 결과", "저녁 메뉴", "엘리스님", "유튜버", "새해 목표"): assert is_vague({"title": t, "wiki": ""}), t
for t in ("오징어 게임", "게임보이", "듀오링고", "성과급", "손님", "마피아 게임"): assert not is_vague({"title": t, "wiki": ""}), t
assert is_vague({"title": "none", "wiki": "none"})
assert not is_vague({"title": "게임 오브 스론즈", "wiki": "게임 오브 스론즈"})
print("중심 화제 규칙 테스트 통과")

from brain import lookalikes
source = "아이폰 17 프로 맥스는 5,088mAh, 아이폰17 프로는 배터리가. GTX 1080 Ti 11GB, GTX 1080 title 8GB"
assert lookalikes("갤럭시 S26 울트라 vs 아이폰 17 프로", source) == ["아이폰 17 프로 맥스"]
assert lookalikes("아이폰 17 프로 vs 아이폰 17 프로 맥스", source) == [] and lookalikes("GTX 1080", source) == ["GTX 1080 Ti"]
print("비슷한 이름의 다른 모델 테스트 통과")

from app import App
a = App.__new__(App); a.clock = lambda: 1.0; a.lines, a.unseen, a.fresh, a.history, a.card, a.paused, a.wake = [], 0, [], [], None, False, type("W", (), {"set": lambda s: None})()
a.hear("상대", "이거 잡아"); a.unseen = 0; a.fresh.clear()  # 여기까지 판단했다
a.hear("나", "응"); new = a.hear("상대", "이거 자바 버전 바꿔줘", again=True)
assert new == "버전 바꿔줘" and [l[1:] for l in a.lines] == [("나", "응", 0), ("상대", "이거 자바 버전 바꿔줘", 5)] and a.unseen == 2
a.hear("상대", "이거 자바 버전 바꿔줘 빨리", again=True)
assert a.unseen == 2 and a.lines[-1][3] == 5 and a.fresh == ["응", "버전 바꿔줘", "빨리"]
print("앞줄 바꾸기 테스트 통과")

from app import best_basis, screen_order
from brain import checked_reply
shown = ["초롱아귀", "하코네 온천", "갤럭시 워치 울트라"]
for text, want in [
    ("아까 그거 다시 보여줘", ("back", 1)), ("이전 화면으로 돌아가자", ("back", 1)), ("초롱아귀 다시 띄워줘", ("back", 0)), ("아 아까 하코네 온천 사진 좀 다시 보여줘", ("back", 1)),
    ("사진으로 보여줘", ("view", "photo")), ("영상 좀 틀어줘", ("view", "video")), ("갤럭시 워치 울트라 지도로 보여줘", ("view", "map")), ("설명으로 다시 바꿔줘", ("view", "board")),
    # 화면에 없던 것을 찾거나 그냥 하는 얘기는 AI가 판단한다
    ("아까 말한 김밥 사진 보여줘", None), ("제주도 지도 보여줘", None), ("걔가 나한테 사진 보여줬는데", None), ("오후로 바꿔줘", None), ("야 이거 봐봐 진짜 웃겨", None), ("비행기 표 오후로 바꿔줘", None), ("노래 좀 틀어줘", None), ("창문 좀 열어줘", None),
]:
    assert screen_order(text, shown, 2) == want, (text, screen_order(text, shown, 2))
assert screen_order("아까 그거 다시 보여줘", [], None) is None and screen_order("아까 그거 보여줘", ["김밥"], 0) is None

pages = [{"url": "https://a.com", "text": "렘넌트 2는 최대 3명까지 협동 플레이"}, {"url": "https://b.com", "text": "가격 54,000원 / 출시 2023년 7월 25일"}]
good = {"source": 1, "quote": "최대 3명까지 협동", "answer": "최대 3명", "more": "4명은 안 됨"}
assert checked_reply(good, pages) == {"a": "최대 3명", "more": "", "quote": "최대 3명까지 협동", "url": "https://a.com"}  # 자료에 없는 숫자가 든 덧붙임은 뺀다
assert checked_reply({**good, "answer": "최대 4명"}, pages) is None and checked_reply({**good, "quote": "네 명까지 됩니다"}, pages) is None
assert checked_reply({**good, "source": 0}, pages) is None and checked_reply({**good, "answer": ""}, pages) is None
assert best_basis({"items": [{"name": "가격", "text": "54,000원"}, {"name": "출시", "text": "2023년 7월 25일"}, {"name": "인원", "text": "3명"}]}, pages) == ("https://b.com", "출시 2023년 7월 25일")
assert best_basis({"items": [{"name": "특징", "text": "총 쏘는 게임"}]}, pages) is None
print("화면 조작과 답 확인 테스트 통과")
from brain import lookalikes
assert lookalikes("갤럭시 워치 울트라", "갤럭시 워치 울트라2 사양, 갤럭시 워치 울트라 3 소식") == ["갤럭시 워치 울트라2", "갤럭시 워치 울트라 3"]
assert lookalikes("갤럭시 워치 울트라", "갤럭시 워치 울트라 2025년 7월, 갤럭시 워치 울트라 2대, 갤럭시 워치 울트라 5점") == []
print("숫자가 붙은 다른 모델 테스트 통과")
import time
from app import board_queries, same_topic
from brain import newest
from media import has_model, is_old, is_rumor, selling
sold = lambda *b: [{"body": x, "href": "https://prod.danawa.com/info/?pcode=1"} for x in b]
assert selling(sold("A 2,908,970원 무료배송 최저가 구매하기", "해외구매 1,900,000원 B 2,670,000원 2,500원 최저가 구매하기")) == "판매가 | 2,670,000~2,908,970원 (다나와)"
assert selling(sold("A 2,908,970원 최저가", "케이블 12,000원 최저가")) == "" and selling([]) == "" and selling(sold("KT 번호이동 392,400원부터")) == ""
assert has_model("RTX 5070 Ti", "MSI 지포스 RTX 5070 Ti 벤투스") and not has_model("RTX 5070 Ti", "RTX 5070 구매 가이드, 4070 Ti급")
assert has_model("라이젠 9800X3D", "AMD 라이젠7-6세대 9800X3D") and has_model("에어팟 프로 3", "에어팟프로3 후기") and not has_model("에어팟 프로 3", "에어팟 프로 2")
part = lambda title, search, said: keep_heard_models({"title": title, "search": search, "wiki": title}, [said])["title"]
assert part("아바타: 물의 길", "아바타 3 개봉일", "아바타 3 봤어?") == "아바타 3"
assert part("듄: 파트 3", "듄 파트 3 개봉일", "듄 3 예매했어?") == "듄: 파트 3" and part("아바타: 물의 길", "아바타 3 개봉일", "아바타 봤어?") == "아바타: 물의 길"
assert is_rumor({"title": "아이폰 폴드 루머 총정리", "body": ""}) and is_rumor({"title": "", "body": "9월에 공개될 것으로"}) and not is_rumor({"title": "iPhone Duo - Apple (KR)", "body": "Apple은 오늘 iPhone Duo를 공개했다"})
year = time.strftime("%Y")
assert newest("넷플릭스 요금제") == f"넷플릭스 요금제 {year}" and newest("2019년 최저임금") == "2019년 최저임금" and newest("초롱아귀 불 이유") == "초롱아귀 불 이유"
assert is_old({"body": "Sep 3, 2020 · 출시 예정"}) and not is_old({"body": time.strftime("%b %d, %Y") + " · 새 글"}) and not is_old({"body": "날짜 없는 글"})
assert not same_topic("호카 본디", "아식스 젤카야노 vs 호카 본디") and same_topic("호카 본디", "호카 본디 가격")
from brain import unfinished_board
assert lookalikes("", "text") == [] and lookalikes("RTX 5070 vs ", "text") == []
u = unfinished_board('{"summary":"비교","a":"A","b":"B","items":[{"name":"표기","a":"{중괄호}","b":"값"},{"name":"정상","a":"1","b":"2"}]}')
assert u and u["a"] == "A" and u["b"] == "B" and len(u["items"]) == 1 and u["items"][0]["name"] == "정상", u
print("최신 자료 고르기 테스트 통과")

from brain import sound, spell_names
W = {"렘넌트 2": "게임", "정처기": "정보처리기사 자격증", "데바데": "데드 바이 데이라이트", "엘든링": "", "발로": "발로란트", "배그": "배틀그라운드"}
for said, want in {"램넌트를 정척이 대바대 엘들링은": "렘넌트를 정처기 데바데 엘든링은",  # 소리가 같으면 조사가 붙어도 고친다
                   "발로란트 정처기 5070 Ti ㅋㅋ": "발로란트 정처기 5070 Ti ㅋㅋ", "베그 할래": "베그 할래",  # 맞는 글과 두 글자 말은 그대로
                   "정치기 데이터 렌터카 엔드링": "정치기 데이터 렌터카 엔드링", "": ""}.items():  # 비슷하기만 한 말은 건드리지 않는다
    assert spell_names(said, W) == want, (said, spell_names(said, W))
assert spell_names("램넌트", {}) == "램넌트" and sound("같이") != sound("가지")
print("소리가 같은 이름 고치기 테스트 통과")
