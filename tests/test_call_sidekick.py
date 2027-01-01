"""Call Sidekick 런타임(voice_feed.py) 및 범용 CLI(sidekick.py) 종합 검증 테스트.

검증 항목:
1. 보안 가드: 랜덤 포트, Bearer 토큰 필수, GET /?token=, Host/Origin/Sec-Fetch-Site/CSRF 403, 1MB 413, /health 무인증 200
2. 유휴 워치독: HUD /status 폴링 중에도 1초 무활동 자동 종료 + session_file 자동 삭제
3. 로컬 게이트 계약(모의 OpenAI 호환 --gate-url): IGNORE / REMEMBER 자동저장 / WAKE_AGENT 쿨다운·신뢰도 / UPDATE_RUNNING gen_id / CANCEL(전원 협업 vs --owner-only-control)
4. 도메인 무관 화행 휴리스틱 폴백 + stale_batch + flush 리셋
5. 순수 RAM 바이템포럴 원장(invalidated_at_seq) + GET /context 크기 상한
6. gen_id 구세대 커밋 409 폐기 + 1슬롯 browser_lease 경합·해제·카드 취소 자동 해제
7. SSE(/events?token=...) 실시간 푸시 + sidekick.py session_file 자동 발견 전체 시나리오
"""
import json
import socket
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "call-sidekick" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import gate as gates  # noqa: E402
import runtime  # noqa: E402


def http_req(url, method="GET", body=None, headers=None, timeout=5):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def wait_session(sf_path, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if sf_path.exists():
            try:
                info = json.loads(sf_path.read_text("utf-8"))
                code, _ = http_req(f"http://127.0.0.1:{info['port']}/health")
                if code == 200:
                    return info
            except Exception:
                pass
        time.sleep(0.1)
    raise AssertionError("voice_feed session did not become ready")


def start_mock_gate(responder):
    class MockHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            user_text = body["messages"][-1]["content"]
            reply = responder(user_text)
            payload = {"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}]}
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_heuristic_rules_on_labelled_talk():
    """AI 게이트가 쉬는 동안의 규칙 판별. 문항은 규칙을 다 쓴 뒤에 지었다."""
    wants = {
        "wake_agent": ["강릉 가는 버스 막차가 몇 시지", "이거 환불 어떻게 하는지 좀 봐줘", "내일 서울 미세먼지 어떤지 봐봐",
                       "후쿠오카 숙소 괜찮은 데 좀 골라줘", "그 식당 주차 되나?", "영화표 두 장 예매해줘", "쿠팡에서 그거 얼마에 파는지 봐줄래",
                       "여권 만료되면 벌금 있나?", "이 노래 제목 뭔지 찾아줄 수 있어?", "비교는 안 해도 되고 숙소만 찾아줘"],
        "chatter": ["너 어제 몇 시에 잤어?", "야 나 좀 살려줘 죽는다", "아 힐 좀 줘 제발", "우리 밥 먹고 할까?", "너네 집 강아지 잘 있어?",
                    "너 그거 얼마 주고 샀어?", "왜 이렇게 늦게 왔어?", "무슨 일 있어?", "마이크 좀 이상한 거 같은데"],
        "remember": ["토요일 말고 일요일에 보자", "예산은 오십만 원 안쪽으로 하자"],
        "cancel": ["그거 찾지 마 됐어", "아까 그건 안 알아봐도 돼", "숙소 찾는 거 그냥 그만두자"],
    }
    wrong = [(t, gates.classify_heuristic(t), k) for k, said in wants.items() for t in said if gates.classify_heuristic(t) != k]
    assert not wrong, wrong

    # "안 해도 돼"는 친구끼리도 하는 말이다: 진행 중인 일이 있을 때, 그리고 규칙으로 판별할 때만 멈춘다
    for mode, running, want in (("heuristic", False, "chatter"), ("heuristic", True, "cancel"), ("local", True, "pending")):
        rt = runtime.SessionRuntime(gate_mode=mode)
        if running:
            rt.card_start({"id": "c1", "title": "숙소 조사"})
        rt.push("나", "그거 안 찾아도 돼")
        assert rt.items[-1]["kind"] == want, (mode, running, rt.items[-1]["kind"])
    rt.apply_heuristic_fallback(rt.get_unclassified(0)[0])  # AI 게이트가 쉬는 동안
    assert rt.pending_wake["reason"] == "cancel"


def test_gate_starts_early_but_judges_the_same_batch():
    """0.6초를 기다리는 동안 미리 판별한다. 그 사이 말이 더 오면 예전처럼 묶어서 판별한 결과만 쓴다."""
    class SlowGate:
        def classify(self, cards, batch, prior=()):
            time.sleep(0.9)
            said = " / ".join(i["text"] for i in batch)
            return {"action": "WAKE_AGENT", "target_card_id": "", "topic_key": said, "rest": "", "summary": "", "task": said, "confidence": 0.9}

    for more, limit, want in ((None, 1.35, "부산 숙소 찾아봐 줘"), ("주차 되는 곳으로 부탁해", 2.3, "부산 숙소 찾아봐 줘 / 주차 되는 곳으로 부탁해")):
        rt = runtime.SessionRuntime(gate_mode="local")
        threading.Thread(target=gates.run_gate_loop, args=(rt, SlowGate()), daemon=True).start()
        t0 = time.monotonic()
        rt.push("나", "부산 숙소 찾아봐 줘")
        if more:
            time.sleep(0.2)
            rt.push("상대", more)
        while not rt.pending_wake and time.monotonic() - t0 < 5:
            time.sleep(0.02)
        took = time.monotonic() - t0
        rt.stopping = True
        assert rt.pending_wake and rt.pending_wake["task_hint"] == want, rt.pending_wake
        assert took < limit, took


def test_heuristic_domain_agnostic_and_bitemporal_and_lease():
    assert gates.classify_heuristic("어디 가?") == "chatter"
    assert gates.classify_heuristic("얼마?") == "chatter"
    assert gates.classify_heuristic("5070 Ti랑 9070 XT 실성능 차이 얼마야?") == "wake_agent"
    assert gates.classify_heuristic("롤 이번 패치 너프 내용 진짜야?") == "wake_agent"
    assert gates.classify_heuristic("회의 다음 주 화요일로 확정하자") == "remember"
    assert gates.classify_heuristic("잠깐 멈춰 봐") == "cancel"
    assert gates.classify_heuristic("잠깐 그거 취소해") == "cancel"
    assert gates.classify_heuristic("그거 취소해 줘") == "cancel"
    assert gates.classify_heuristic("방금 거 취소") == "cancel"
    assert gates.classify_heuristic("비행기 예약 취소 수수료가 얼마인지 알아봐 줘") == "wake_agent"

    rt = runtime.SessionRuntime(gate_mode="heuristic", batch_chars=80, stale_sec=0.35)
    rt.update_memory("fact", {"key": "예산", "value": "100만원"})
    rt.push("나", "응응")
    rt.update_memory("fact", {"key": "예산", "value": "130만원", "url": "https://example.com"})
    assert len(rt.facts) == 2
    assert rt.facts[0]["invalidated_at_seq"] is not None
    assert rt.facts[1]["invalidated_at_seq"] is None
    mem = rt.status()["memory"]
    assert len(mem["facts"]) == 1 and mem["facts"][0]["value"] == "130만원"

    for k in range(25):
        rt.update_memory("fact", {"key": f"k{k}", "value": "가" * 120})
    ctx = rt.compact_context()
    assert len(json.dumps(ctx, ensure_ascii=False)) <= 3600

    c = rt.card_start({"id": "c1", "title": "GPU 비교"})
    assert c["gen_id"] == 1
    code, res = rt.card_update({"id": "c1", "expected_gen": 1, "status": "running", "title": "GPU 비교 v1"})
    assert code == 200 and res["ok"] is True
    rt.card_cancel("c1")
    code2, res2 = rt.card_update({"id": "c1", "expected_gen": 1, "status": "done"})
    assert code2 == 409 and res2["stale"] is True

    c2 = rt.card_start({"id": "c2", "title": "브라우저 작업"})
    assert c2["gen_id"] == 1
    lcode1, l1 = rt.lease_acquire("workerA", card_id="c2", ttl=30, wait=0.1)
    assert lcode1 == 200 and l1["ok"] is True
    lcode2, l2 = rt.lease_acquire("workerB", card_id="c3", ttl=30, wait=0.15)
    assert lcode2 == 409 and l2["holder"] == "workerA"
    rt.card_cancel("c2")
    lcode3, l3 = rt.lease_acquire("workerB", card_id="c3", ttl=30, wait=0.2)
    assert lcode3 == 200 and l3["ok"] is True
    assert rt.lease_release(l3["lease_id"])["released"] is True

    long_chatter = "오늘 날씨가 꽤 선선해서 한강공원으로 산책하기 정말 좋네 바람도 시원하고 하늘도 맑아서 기분이 너무 좋아졌다"
    solid_len = len(gates.SOLID.findall(long_chatter))
    assert 45 <= solid_len < 80
    seq_now = rt.push("상대", long_chatter)
    res_stale = rt.wait(after=seq_now - 1, timeout=1.5, debounce=0.05)
    assert res_stale["reason"] == "stale_batch"
    rt.push("상대", "그냥 뭐")
    rt.flush()
    r1 = rt.wait(after=seq_now, timeout=1.0, debounce=0.05)
    assert r1["reason"] == "flush" and rt.flush_seq == 0


def test_security_watchdog_and_session_cleanup():
    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "session.json"
        proc = subprocess.Popen(
            [
                sys.executable, str(SCRIPTS / "voice_feed.py"), "--no-stage",
                "--port", "0", "--session-file", str(sf),
                "--no-audio", "--gate", "heuristic", "--idle-timeout", "1.0",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        try:
            info = wait_session(sf)
            base = f"http://127.0.0.1:{info['port']}"
            auth = {"Authorization": f"Bearer {info['token']}"}
            csrf = {**auth, "X-Call-Sidekick": "1"}

            assert http_req(f"{base}/health")[0] == 200
            assert http_req(f"{base}/")[0] == 403
            assert http_req(f"{base}/?token={info['token']}")[0] == 200
            assert http_req(f"{base}/status")[0] == 403
            assert http_req(f"{base}/events")[0] == 403
            assert http_req(f"{base}/stop", method="POST", body={}, headers={"X-Call-Sidekick": "1"})[0] == 403
            assert http_req(f"{base}/stop", method="POST", body={}, headers=auth)[0] == 403
            assert http_req(f"{base}/status", headers={**auth, "Origin": "https://evil.example"})[0] == 403
            assert http_req(f"{base}/status", headers={**auth, "Sec-Fetch-Site": "cross-site"})[0] == 403
            assert http_req(f"{base}/status", headers={**auth, "Host": "evil.example:9999"})[0] == 403
            import http.client
            conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=5)
            conn.putrequest("POST", "/memory")
            conn.putheader("Host", f"127.0.0.1:{info['port']}")
            conn.putheader("Authorization", f"Bearer {info['token']}")
            conn.putheader("X-Call-Sidekick", "1")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "1050000")
            conn.endheaders()
            resp = conn.getresponse()
            assert resp.status == 413, f"expected 413, got {resp.status}"
            conn.close()

            t0 = time.monotonic()
            while time.monotonic() - t0 < 3.8:
                if proc.poll() is not None:
                    break
                try:
                    http_req(f"{base}/status?meters=1", headers=auth)
                except OSError:
                    pass  # 서버가 닫히는 순간의 연결 끊김은 정상
                time.sleep(0.25)
            assert proc.poll() == 0, f"watchdog failed (code={proc.poll()})"
            assert not sf.exists(), "session_file was not cleaned up"
        finally:
            if proc.poll() is None:
                proc.kill()


def test_local_gate_collaboration_and_owner_only_and_sse_cli():
    def responder(prompt):
        prompt = prompt.split("[이번 발화]")[-1]
        if "치킨" in prompt:
            return {"action": "IGNORE", "target_card_id": "", "topic_key": "", "summary": "", "task": "", "confidence": 0.9}
        if "저신뢰" in prompt:
            return {"action": "WAKE_AGENT", "target_card_id": "", "topic_key": "low", "summary": "", "task": "무시돼야 함", "confidence": 0.4}
        if "예산이 130" in prompt:
            return {"action": "REMEMBER", "target_card_id": "", "topic_key": "budget", "summary": "예산 130만 원", "task": "", "confidence": 0.92}
        if "750W" in prompt:
            return {"action": "UPDATE_RUNNING", "target_card_id": "c1", "topic_key": "gpu-cmp", "summary": "파워 750W 추가", "task": "750W 호환 재검증", "confidence": 0.95}
        if "5070" in prompt:
            return {"action": "WAKE_AGENT", "target_card_id": "", "topic_key": "gpu-cmp", "summary": "GPU 비교", "task": "5070 Ti vs 9070 XT 비교", "confidence": 0.95}
        if "중단해" in prompt:
            return {"action": "CANCEL", "target_card_id": "c1", "topic_key": "gpu-cmp", "summary": "취소", "task": "", "confidence": 0.99}
        return {"action": "IGNORE", "target_card_id": "", "topic_key": "", "summary": "", "task": "", "confidence": 0.5}

    srv, gate_url = start_mock_gate(responder)
    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "op_sess.json"
        proc = subprocess.Popen(
            [
                sys.executable, str(SCRIPTS / "voice_feed.py"), "--no-stage",
                "--port", "0", "--session-file", str(sf),
                "--no-audio", "--allow-inject",
                "--gate", "local", "--gate-url", gate_url,
                "--cooldown-sec", "15",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        try:
            info = wait_session(sf)
            base = f"http://127.0.0.1:{info['port']}"
            csrf = {"Authorization": f"Bearer {info['token']}", "X-Call-Sidekick": "1"}

            def op(*args, check=True):
                r = subprocess.run(
                    [sys.executable, str(SCRIPTS / "sidekick.py"), "--session-file", str(sf), *args],
                    capture_output=True, text=True, encoding="utf-8",
                )
                if check and r.returncode != 0:
                    raise AssertionError(f"op {args} failed ({r.returncode}): {r.stdout} {r.stderr}")
                return r

            def inject(who, text):
                code, _ = http_req(f"{base}/inject", method="POST", body={"who": who, "text": text}, headers=csrf)
                assert code == 200

            sse_events = []

            def read_sse():
                req = urllib.request.Request(f"{base}/events?token={info['token']}")
                deadline = time.monotonic() + 12.0
                with urllib.request.urlopen(req, timeout=14) as resp:
                    while time.monotonic() < deadline:
                        line = resp.readline().decode("utf-8")
                        if not line:
                            break
                        if line.startswith("data: "):
                            ev = json.loads(line[6:])
                            sse_events.append(ev)
                            if any(c["id"] == "c1" for c in ev["memory"]["cards"]):
                                break

            st_thread = threading.Thread(target=read_sse, daemon=True)
            st_thread.start()

            inject("상대", "어제 치킨 너무 맛있었어")
            time.sleep(0.9)
            inject("상대", "저신뢰 애매한 얘기였어")
            time.sleep(0.9)
            inject("상대", "나는 예산이 130만 원까지야")
            time.sleep(0.9)
            inject("상대", "5070 Ti랑 9070 XT 비교해 줘")
            res = json.loads(op("--json", "wait", "--after", "0", "--timeout", "8", "--debounce", "0.1").stdout)
            assert res["reason"] == "wake_agent", res
            assert "예산 130만 원" in res["memory"]["constraints"], res["memory"]
            assert res["control_allowed"] is True

            # 동일 topic_key 쿨다운으로 중복 WAKE_AGENT 무시
            seq_before = res["seq"]
            inject("상대", "5070 Ti랑 9070 XT 다시 비교해")
            time.sleep(1.0)
            res_cd = json.loads(op("--json", "wait", "--after", str(seq_before), "--timeout", "0.4", "--debounce", "0.05").stdout)
            assert res_cd["timeout"] is True, f"cooldown failed: {res_cd}"

            # 카드 시작 + SSE 수신 + table 업데이트 + UPDATE_RUNNING + 구세대 커밋 exit 2
            c_res = json.loads(op("--json", "card", "start", "c1", "GPU 비교", "--topic", "gpu-cmp").stdout)
            assert c_res["card"]["gen_id"] == 1
            assert [c["id"] for c in json.loads(op("--json", "state").stdout)["cards"]] == ["c1"], "자동 카드가 겹쳐 남음"
            st_thread.join(timeout=4.0)
            assert any(any(c["id"] == "c1" for c in ev["memory"]["cards"]) for ev in sse_events)

            op("card", "update", "c1", "--gen", "1", "--type", "table", "--data",
               '{"headers":["항목","5070 Ti","9070 XT"],"rows":[["VRAM","16GB","16GB"]]}',
               "--sources", '[{"title":"벤치","url":"https://example.com"}]')
            op("goal", "PC 업그레이드")
            op("fact", "5070Ti전력", "300W", "--url", "https://example.com")
            op("decision", "16GB 이상으로 통일")

            seq2 = json.loads(op("--json", "status").stdout)["seq"]
            inject("상대", "내 파워가 750W인데 호환되는지 다시 봐줘")
            res_upd = json.loads(op("--json", "wait", "--after", str(seq2), "--timeout", "2", "--debounce", "0.1").stdout)
            assert res_upd["timeout"] is True, "일하던 워커가 받을 조건으로 메인을 깨움"
            told = op("card", "check", "c1", "--gen", "1").stdout
            assert "[새 조건] 파워 750W 추가" in told
            assert "새 조건" not in op("card", "check", "c1", "--gen", "1").stdout
            brief = op("brief", "c1").stdout
            assert "gen=1" in brief and "오늘은 20" in brief and "--session-file" in brief and "파워 750W 추가" in brief and "예산 130만 원" in brief and "750W인데" in brief
            assert "받아쓴 것이라" in brief and "정처기(정보처리기사 자격증)" in brief  # 잘못 들은 이름을 워커가 바로잡을 실마리
            assert op("brief", "없는카드", check=False).returncode == 2
            stale = op("card", "update", "c1", "--gen", "9", "--status", "done", check=False)
            assert stale.returncode == 2 and "STALE_DISCARDED" in stale.stdout

            # 기본 협업 모드: 상대(친구) CANCEL도 즉시 허용
            seq3 = res_upd["seq"]
            inject("상대", "잠깐 멈춰")
            res_cancel = json.loads(op("--json", "wait", "--after", str(seq3), "--timeout", "4", "--debounce", "0.1").stdout)
            assert res_cancel["reason"] == "cancel" and res_cancel["control_allowed"] is True

            assert "PC 업그레이드" in op("state").stdout
            assert "16GB 이상으로 통일" in op("state").stdout
            assert "5070Ti전력" in op("context").stdout

            assert json.loads(op("stop").stdout)["ok"] is True
            proc.wait(timeout=5)
            assert proc.returncode == 0
            assert not sf.exists()
        finally:
            if proc.poll() is None:
                proc.kill()
            srv.shutdown()

    # --owner-only-control 옵션 검증
    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "owner_only.json"
        proc = subprocess.Popen(
            [
                sys.executable, str(SCRIPTS / "voice_feed.py"), "--no-stage",
                "--port", "0", "--session-file", str(sf),
                "--no-audio", "--allow-inject", "--gate", "heuristic", "--owner-only-control",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        try:
            info = wait_session(sf)
            base = f"http://127.0.0.1:{info['port']}"
            csrf = {"Authorization": f"Bearer {info['token']}", "X-Call-Sidekick": "1"}
            http_req(f"{base}/inject", method="POST", body={"who": "상대", "text": "잠깐 멈춰"}, headers=csrf)
            code, w = http_req(f"{base}/wait?after=0&timeout=0.3&debounce=0.05", headers={"Authorization": f"Bearer {info['token']}"})
            assert code == 200 and json.loads(w)["timeout"] is True
            http_req(f"{base}/inject", method="POST", body={"who": "나", "text": "잠깐 멈춰"}, headers=csrf)
            code, w2 = http_req(f"{base}/wait?after=1&timeout=2.0&debounce=0.05", headers={"Authorization": f"Bearer {info['token']}"})
            assert code == 200 and json.loads(w2)["reason"] == "cancel"
            http_req(f"{base}/stop", method="POST", body={}, headers=csrf)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()


def test_gate_mode_does_not_wake_on_chatter():
    chatter = "오늘 날씨가 꽤 선선해서 한강공원으로 산책하기 정말 좋네 바람도 시원하고 하늘도 맑아서 기분이 너무 좋아졌다"
    ignore = {"action": "IGNORE", "target_card_id": "", "topic_key": "", "summary": "", "task": "", "confidence": 0.9}
    rt = runtime.SessionRuntime(gate_mode="local", stale_sec=0.3)
    for _ in range(20):
        rt.push("상대", chatter)
        batch, _cards = rt.get_unclassified(0)
        rt.apply_gate_decision(batch, ignore)
    time.sleep(0.35)
    quiet = rt.wait(after=0, timeout=0.5, debounce=0.05)
    assert quiet["reason"] == "timeout" and quiet["seq"] == rt.seq, quiet["reason"]

    # 실제 요청이 오면 깨우되, 앞선 잡담은 최근 것만 싣는다
    rt.push("나", "5070 Ti랑 9070 XT 비교해 줘")
    batch, _cards = rt.get_unclassified(0)
    rt.apply_gate_decision(batch, {**ignore, "action": "WAKE_AGENT", "task": "GPU 비교", "confidence": 0.95})
    woke = rt.wait(after=0, timeout=1.0, debounce=0.05)
    assert woke["reason"] == "wake_agent" and len(woke["items"]) == 12 and woke["skipped"] == 9, woke["skipped"]

    # 판별 중에 시간이 끝나면 그 발화를 건너뛰지 않는다
    before = rt.seq
    rt.push("나", "내일 비 오는지 찾아봐 줘")
    cut = rt.wait(after=before, timeout=0.1, debounce=0.05)
    assert cut["timeout"] is True and cut["seq"] == before
    batch, _cards = rt.get_unclassified(0)
    rt.apply_gate_decision(batch, {**ignore, "action": "WAKE_AGENT", "task": "날씨", "confidence": 0.65, "wake_at": 0.6})  # 구독 AI는 깨우는 기준이 낮다
    assert rt.wait(after=cut["seq"], timeout=1.0, debounce=0.05)["reason"] == "wake_agent"

    # 게이트가 멈춰 판별되지 않은 발화는 결국 넘긴다
    before = rt.seq
    rt.push("상대", chatter)
    assert rt.wait(after=before, timeout=2.0, debounce=0.05)["reason"] == "stale_batch"

    # 데몬이 다시 시작돼 번호가 처음부터여도 듣는다
    fresh = runtime.SessionRuntime(gate_mode="heuristic")
    fresh.push("나", "환율 찾아봐 줘")
    assert fresh.wait(after=57, timeout=1.0, debounce=0.05)["reason"] == "wake_agent"

    # 기다리기만 하는 것은 활동으로 치지 않는다
    idle = runtime.SessionRuntime(gate_mode="local")
    idle.last_active -= 100
    seen = idle.last_active
    idle.wait(after=0, timeout=0.05)
    assert idle.last_active == seen


def test_requests_are_not_lost_and_banter_is_not_control():
    d = {"action": "WAKE_AGENT", "target_card_id": "", "topic_key": "", "summary": "", "task": "", "confidence": 0.95}
    rt = runtime.SessionRuntime(gate_mode="local")

    def say(text, **decision):
        rt.push("상대", text)
        batch, _cards = rt.get_unclassified(0)
        rt.apply_gate_decision(batch, {**d, **decision})

    # 메인이 바쁜 사이 요청 두 개가 연달아 와도 둘 다 전달된다
    say("엔화 환율 찾아봐 줘", topic_key="jpy", task="엔화 환율 조사")
    say("내일 날씨도 찾아봐 줘", topic_key="weather", task="내일 날씨 조사")
    res = rt.wait(after=0, timeout=1.0, debounce=0.05)
    assert [c["title"] for c in res["todo"]] == ["엔화 환율 조사", "내일 날씨 조사"]
    assert rt.wait(after=res["seq"], timeout=0.1)["timeout"] is True, "같은 요청을 두 번 깨움"

    # 이미 넘긴 번호의 발화가 뒤늦게 요청으로 판별돼도 전달된다
    rt.push("나", "대구 막창집 찾아봐야겠다")
    batch, _cards = rt.get_unclassified(0)
    late = rt.seq
    rt.apply_gate_decision(batch, {**d, "topic_key": "makchang", "task": "대구 막창집 조사"})
    assert rt.wait(after=late, timeout=1.0, debounce=0.05)["todo"][0]["title"] == "대구 막창집 조사"

    # 작업을 가리키지 않은 취소는 하나뿐일 때만 자동으로 취소한다
    say("날씨는 됐어 그만 찾아", action="CANCEL", target_card_id="a2")
    res = rt.wait(after=0, timeout=1.0, debounce=0.05)
    assert res["reason"] == "cancel" and res["target_card_id"] == "a2" and rt.cards["a2"]["status"] == "cancelled"

    # 멈추라는 말이 없는데 게이트가 취소로 읽으면 카드를 지우지 않고 메인에 묻는다
    seq = rt.seq
    say("그 호텔 괜찮네 예약하고 결제까지 해줘", action="CANCEL", target_card_id="a1")
    res = rt.wait(after=seq, timeout=1.0, debounce=0.05)
    assert res["reason"] == "cancel" and res["target_card_id"] == "" and rt.cards["a1"]["status"] == "running"

    # 할 일이 없을 때 친구끼리 하는 말은 비서를 깨우지 않는다
    quiet = runtime.SessionRuntime(gate_mode="local")
    for text in ("야 그만해 진짜 웃겨 죽겠네", "나 어제 예약 취소해 버렸어", "한 판 다시 시작하자"):
        quiet.push("상대", text)
        assert quiet.items[-1]["kind"] == "pending", text
    quiet.apply_gate_decision(quiet.get_unclassified(0)[0], {**d, "action": "CANCEL"})
    assert quiet.wait(after=0, timeout=0.1)["timeout"] is True
    quiet.push("나", "잠깐 멈춰")
    assert quiet.wait(after=0, timeout=1.0)["reason"] == "cancel"
    quiet.set_paused(True)
    quiet.push("나", "이제 다시 들어 줘")
    assert quiet.wait(after=quiet.seq - 1, timeout=1.0)["reason"] == "cancel"


def test_grown_lines_and_two_requests_in_one_breath():
    cut = runtime.new_part
    assert cut("", "숙소 찾아줘") == ("", "숙소 찾아줘")
    assert cut("오후로 바꿔줘", "오후로 바꿔 줘. 렌터카도 알아봐줘") == ("오후로 바꿔 줘.", "렌터카도 알아봐줘")
    assert cut("오후로 바꿔줘", "오후로 바꿔 줘.")[1] == ""
    assert cut("오후로 바꿔줘", "오전으로 하자고 했잖아")[0] == "", "고쳐진 앞부분은 처음부터 다시 판단해야 한다"

    script = {
        "김포 제주 비행기 찾아봐줘": ("WAKE_AGENT", "jeju-flight", "김포-제주 항공권 조사", ""),
        "오후로 바꿔줘": ("UPDATE_RUNNING", "", "오후로 변경", ""),
        "렌터카도 알아봐줘. 날씨도 찾아줘": ("WAKE_AGENT", "rent", "제주 렌터카 조사", "날씨도 찾아줘"),
        "날씨도 찾아줘": ("WAKE_AGENT", "weather", "제주 날씨 조사", "없던 말을 지어낸 부탁"),
        "바다도 보고 싶다": ("IGNORE", "", "", ""),
    }
    asked = []

    class Gate:
        def classify(self, cards, batch, prior=None):
            said = " ".join(i["text"] for i in batch)
            asked.append((said, [i["text"] for i in prior]))
            action, topic, task, rest = script[said]
            return {"action": action, "target_card_id": "a1", "topic_key": topic, "summary": task, "task": task, "confidence": 0.95, "rest": rest}

        def close(self):
            pass

    rt = runtime.SessionRuntime(gate_mode="local")
    threading.Thread(target=gates.run_gate_loop, args=(rt, Gate()), daemon=True).start()

    def say(text, again=False):
        rt.push("상대", text, again=again)
        end = time.time() + 8
        while time.time() < end and (any(i["kind"] == "pending" for i in rt.items) or len(asked) < 1):
            time.sleep(0.05)
        time.sleep(0.2)

    say("김포 제주 비행기 찾아봐줘")
    say("오후로 바꿔줘")
    # 음성 인식이 앞줄에 뒷말을 이어 붙여 다시 보낸다: 늘어난 말만 판단하고, 부탁 둘은 둘 다 카드가 된다
    say("오후로 바꿔 줘. 렌터카도 알아봐줘. 날씨도 찾아줘", again=True)
    say("오후로 바꿔 줘. 렌터카도 알아봐줘. 날씨도 찾아줘. 바다도 보고 싶다", again=True)
    rt.stopping = True
    assert [a for a, _ in asked] == list(script), asked
    assert rt.cards["a1"]["notes"] == ["오후로 변경"], "같은 조건을 또 붙임"
    assert [c["title"] for c in rt.cards.values()] == ["김포-제주 항공권 조사", "제주 렌터카 조사", "제주 날씨 조사"]
    assert asked[2][1][-1] == "오후로 바꿔 줘.", "앞부분을 문맥으로 넘기지 않음"
    assert rt.items[-1]["kind"] == "wake_agent", "부탁이 들어 있던 줄이 잡담으로 바뀜"
    assert not any(k[0] == "_" for i in rt.wait(after=0, timeout=0.5, debounce=0.05)["items"] for k in i)


def test_condition_changes_and_silent_workers():
    base = {"action": "WAKE_AGENT", "target_card_id": "", "topic_key": "", "summary": "", "task": "", "confidence": 0.95}
    rt = runtime.SessionRuntime(gate_mode="local")

    def say(text, **decision):
        rt.push("상대", text)
        rt.apply_gate_decision(rt.get_unclassified(0)[0], {**base, **decision})

    say("부산 숙소 찾아봐 줘", topic_key="busan-hotel", task="부산 숙소 조사")
    # 같은 주제를 곧바로 덧붙여 말해도 잃지 않는다
    say("네 명이고 주차 돼야 해", topic_key="busan-hotel", task="4명 주차 가능 부산 숙소 조사")
    res = rt.wait(after=0, timeout=1.0, debounce=0.05)
    assert len(res["todo"]) == 1 and res["todo"][0]["notes"] == ["4명 주차 가능 부산 숙소 조사"]
    code, brief = rt.card_brief("a1")
    assert code == 200 and "상대: 부산 숙소 찾아봐 줘" in brief["card"]["said"]
    assert not any(k[0] == "_" for c in rt.status()["memory"]["cards"] for k in c)

    # 일하는 중에 바뀐 조건: 메인은 그대로 두고, 워커가 끝내려 할 때 받는다
    say("아 2박으로 하자", action="UPDATE_RUNNING", target_card_id="a1", summary="2박으로 변경")
    assert rt.wait(after=res["seq"], timeout=0.1)["timeout"] is True
    done = {"id": "a1", "expected_gen": 1, "status": "done", "payload": {"headline": "A호텔 18만 원"}}
    _, got = rt.card_update(done)
    assert got["new_conditions"] == ["2박으로 변경"] and got["card"]["status"] == "running"
    _, got = rt.card_update(done)
    assert got["new_conditions"] == [] and got["card"]["status"] == "done"

    # 끝난 뒤에 바뀐 조건: 새 워커가 앞 결과를 이어받는다
    say("역시 1박으로", action="UPDATE_RUNNING", target_card_id="a1", summary="1박으로 변경")
    res = rt.wait(after=0, timeout=1.0, debounce=0.05)
    assert res["reason"] == "update_running" and res["todo"][0]["gen_id"] == 2
    assert rt.card_update(done)[0] == 409, "앞 세대 결과가 새 카드를 덮음"
    assert rt.card_brief("a1")[1]["card"]["payload"]["headline"] == "A호텔 18만 원"

    # 소식이 끊긴 워커는 메인에 두 번 알리고, 그래도 없으면 실패로 끝낸다
    rt.attach_sec = rt.silent_sec = 0.1
    seq = rt.seq
    for _ in range(2):
        res = rt.wait(after=seq, timeout=2.0, debounce=0.05)
        assert res["reason"] == "worker_stalled" and res["todo"][0]["todo"] == "stalled", res["reason"]
    rt.wait(after=seq, timeout=0.4)
    assert rt.cards["a1"]["status"] == "failed" and rt.cards["a1"]["payload"]["headline"] == "A호텔 18만 원"

    # 되풀이한 약속은 하나만, 뜻이 다른 말은 둘 다 남긴다
    for text in ("토요일 부산 여행", "다음 주 토요일 부산 여행 4명", "부산 여행 토요일", "민수는 새우 알레르기", "지수는 새우 알레르기",
                 "예산 30만 원", "예산 40만 원", "수요일 회의 없음", "수요일 회의"):
        rt.update_memory("constraint", {"text": text})
    assert rt.status()["memory"]["constraints"] == [
        "다음 주 토요일 부산 여행 4명", "민수는 새우 알레르기", "지수는 새우 알레르기", "예산 40만 원", "수요일 회의 없음", "수요일 회의"]


def test_gate_server_dies_with_daemon():
    if os.name != "nt":
        return
    code = (
        "import subprocess,sys,os; sys.path.insert(0, sys.argv[1]); from brain import die_with_us\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "job = die_with_us(p); print(p.pid, flush=True); os._exit(1)"
    )
    pid = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, timeout=30).stdout.strip()
    time.sleep(0.5)
    listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, errors="replace").stdout
    assert pid and pid not in listed, "강제 종료된 데몬의 판별 서버가 남음"


def test_live_browser_screen():
    """비서가 웹에서 일하는 화면이 큰 자리에 나오고, 가릴 화면은 나오지 않고, 끝나면 열어 본 페이지가 남는다."""
    import live

    now = [100.0]
    lv = live.Live(clock=lambda: now[0])
    title = lambda cid: f"일 {cid}"
    page = lambda url, **k: {"url": url, "title": "쪽", "x": 1, "y": 2, "clicks": 0, "w": 1280, "h": 800, "masks": [], **k}
    assert lv.view(title)["items"] == []
    assert lv.take("a1", page("https://www.yeogi.com/list"), b"1") and lv.main == "a1"  # 시작하면 바로 큰 자리
    lv.take("a2", page("https://map.naver.com/p"), b"m")
    assert lv.main == "a1" and [i["site"] for i in lv.view(title)["items"]] == ["yeogi.com", "map.naver.com"]  # 둘째 일은 옆에
    assert not lv.take("a1", {"same": True}, b"")
    lv.take("a1", page("https://www.yeogi.com/room/1#top"), b"2")
    lv.take("a1", page("https://www.yeogi.com/room/1#price"), b"3")
    lv.take("a1", {"hidden": "secret"}, b"")
    shown = lv.view(title)["items"][0]
    assert shown["hidden"] == "secret" and lv.cards["a1"]["jpg"] == b""  # 로그인 화면은 앞 그림도 남기지 않는다
    lv.yield_to_topic()
    assert lv.main == "a1"  # 막 움직인 화면은 새 화제가 나와도 그대로
    now[0] += 60
    lv.yield_to_topic()
    assert lv.main is None
    lv.take("a1", page("https://www.yeogi.com/room/2"), b"4")
    assert lv.main == "a1"  # 다시 움직이면 돌아온다
    lv.pick(None)
    lv.take("a1", page("https://www.yeogi.com/room/2"), b"5")
    assert lv.main is None  # 사람이 다른 것을 골랐으면 뺏지 않는다
    lv.pick("a1")
    assert lv.finish("a1") and lv.main is None
    lv.take("a2", page("https://map.naver.com/p"), b"n")
    assert lv.main is None  # 막 펼친 답을 밀어내지 않는다
    now[0] += live.READ + 1
    lv.take("a2", page("https://map.naver.com/p"), b"o")
    assert lv.main == "a2"
    assert [s["jpg"] for s in lv.proof("a1", [{"url": "https://www.yeogi.com/room/1"}])] == [b"3", b"5", b"1"]  # 출처 먼저, 그다음 최근 것
    shop = "https://map.naver.com/p/place/7"
    lv.take("a3", page(shop), b"x" * 80)  # 가게 칸이 아직 빈 화면
    now[0] += 1
    lv.take("a3", page(shop + "?c=14.00"), b"y" * 100)
    now[0] += 9
    lv.take("a3", page(shop + "?c=15.00"), b"z" * 200)  # 오래 본 화면은 남긴다
    assert [s["jpg"][:1] for s in lv.proof("a3", [{"url": shop}])] == [b"z", b"y"]
    lv.switch(False)
    lv.take("a2", page("https://map.naver.com/p"), b"p")
    assert lv.main is None and lv.view(title)["items"] == []
    for t in ("작업 화면 좀 꺼줘", "브라우저 화면 가려봐", "비서 화면 내려"):
        assert live.VOICE_OFF.search(t), t
    for t in ("비서 하는 거 보여줘", "작업 화면 다시 켜줘"):
        assert live.VOICE_ON.search(t) and not live.VOICE_OFF.search(t), t
    for t in ("화면이 꺼졌어", "불 꺼줘", "브라우저 뭐 써?", "작업 끝났어?"):
        assert not live.VOICE_OFF.search(t) and not live.VOICE_ON.search(t), t

    script = Path(live.__file__).with_name("live.mjs").read_text("utf-8")
    private = re.compile(re.search(r"PRIVATE_URL =\s*/(.+)/i;", script)[1], re.I)
    for u in ("nid.naver.com/nidlogin.login", "accounts.google.com/v3/signin", "mail.naver.com/", "www.yeogi.com/my-page", "order.pay.naver.com/orderSheet/1", "m.coupang.com/checkout", "www.kbstar.com/"):
        assert private.search(u), u
    for u in ("map.naver.com/p/search/x", "www.yeogi.com/domestic-accommodations/57942", "www.letskorail.com/ebizprd/EbizPrdTicketPr21111_i1.do", "danawa.com/product/?code=1", "namu.wiki/w/payload", "www.coupang.com/vp/products/1"):
        assert not private.search(u), u
    assert script.count("page.cdp(\"") == 1  # cdp를 더 부르면 워커의 요소 번호가 무효가 되어 클릭이 실패한다


def test_shared_stage_shows_answers_not_work():
    import sidekick
    import stage

    rt = runtime.SessionRuntime(gate_mode="local")
    rt.card_start({"id": "a1", "title": "서울역-부산 KTX 요금 정보 조사"})
    rt.card_start({"id": "a2", "title": "해운대 4인 숙소 검색"})
    rt.card_start({"id": "a3", "title": "취소할 일"})
    rt.card_update({"id": "a1", "card_type": "calc", "payload": {"headline": "4명 왕복 478,400원", "items": [{"label": "편도", "value": "59,800원", "note": "일반실"}], "total": "478,400원"}})
    rt.card_update({"id": "a3", "payload": {"headline": "버릴 답"}})
    rt.card_cancel("a3")
    cards = list(rt.cards.values())
    shown = stage.answers_of(cards)
    assert [(a["id"], a["title"], a["checking"]) for a in shown] == [("a1", "서울역-부산 KTX 요금", True)], shown
    assert stage.board_of(rt.cards["a1"]) == {"layout": "facts", "items": [{"name": "편도", "text": "59,800원 · 일반실"}, {"name": "합계", "text": "478,400원"}]}
    assert stage.board_of(rt.cards["a2"]) is None
    for kind, payload, want in (
        ("table", {"headers": ["가", "나"], "rows": [["1", "2"]]}, "table"), ("summary", {"bullets": ["하나"]}, "list"),
        ("checklist", {"items": ["x"]}, "list"), ("links", {"items": [{"title": "t", "url": "https://e.com"}]}, "list"), ("summary", {"text": "글"}, "list"),
    ):
        rt.card_update({"id": "a2", "card_type": kind, "payload": payload})
        assert stage.board_of(rt.cards["a2"])["layout"] == want, kind

    names = [{"id": "a2", "title": "해운대 4인 숙소"}, {"id": "a1", "title": "서울역-부산 KTX"}]
    for said, want in (("숙소 비교 크게 띄워줘", "a2"), ("KTX 결과 다시 보여줘", "a1"), ("아까 비서 결과 보여줘", "a2"),
                       ("강아지 사진 띄워줘", None), ("숙소 다시 찾아봐줘", None), ("다음에 다시 보자", None)):
        assert stage.asked_answer(said, names) == want, said

    # hud는 공유 화면을, hud --board는 내부 작업 보드를 연다
    opened = []
    real, sidekick.subprocess.Popen = sidekick.subprocess.Popen, lambda cmd, **_k: opened.append(" ".join(cmd))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "s.json"
            sf.write_text(json.dumps({"stage_url": "http://127.0.0.1:5/?token=s"}), "utf-8")
            sidekick.open_hud(9, "b", sf)
            sidekick.open_hud(9, "b", sf, board=True)
    finally:
        sidekick.subprocess.Popen = real
    if opened:  # 크롬이나 엣지가 있는 PC
        assert "127.0.0.1:5/?token=s" in opened[0] and "127.0.0.1:9/?token=b" in opened[1]


def test_dead_local_gate_falls_back():
    class DeadGate:
        def __init__(self, error):
            self.error = error

        def classify(self, cards, batch, prior=()):
            raise self.error

    for error in (ConnectionRefusedError("llama-server 꺼짐"), ValueError("잘린 JSON")):
        rt = runtime.SessionRuntime(gate_mode="local")
        t = threading.Thread(target=gates.run_gate_loop, args=(rt, DeadGate(error)), daemon=True)
        t.start()
        try:
            rt.push("나", "5070 Ti랑 9070 XT 비교해 줘")
            res = rt.wait(after=0, timeout=4.0, debounce=0.05)
            assert res["reason"] == "wake_agent", res["reason"]
            assert "게이트 임시 폴백" in res["notice"]
        finally:
            rt.stop()
            t.join(timeout=3.0)

    rt = runtime.SessionRuntime(gate_mode="local")
    rt.push("나", "노트북 가격 비교해 줘")
    rt.use_heuristic(RuntimeError("VRAM 부족"))
    assert rt.wait(after=0, timeout=1.0, debounce=0.05)["reason"] == "wake_agent"
    assert rt.status()["gate_mode"] == "heuristic"


def test_cli_bom_file_and_stop_while_waiting():
    with tempfile.TemporaryDirectory() as td:
        sf = Path(td) / "s.json"
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPTS / "voice_feed.py"), "--no-stage", "--port", "0", "--session-file", str(sf),
             "--no-audio", "--gate", "heuristic"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        cli = [sys.executable, str(SCRIPTS / "sidekick.py"), "--session-file", str(sf)]
        kw = {"capture_output": True, "text": True, "encoding": "utf-8"}
        try:
            wait_session(sf)
            subprocess.run([*cli, "card", "start", "c1", "환율"], **kw)
            data = Path(td) / "data.json"
            data.write_text('{"bullets":["1,400원"]}', encoding="utf-8-sig")  # PowerShell 5.1이 붙이는 BOM
            r = subprocess.run([*cli, "card", "update", "c1", "--gen", "1", "--data-file", str(data)], **kw)
            assert r.returncode == 0, r.stderr
            waiting = subprocess.Popen(
                [*cli, "wait", "--after", "0"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8"
            )
            time.sleep(1.2)
            subprocess.run([*cli, "stop"], **kw)
            out, err = waiting.communicate(timeout=8)
            assert waiting.returncode == 0 and "STOPPED=True" in out, (out, err)
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()


def test_gate_auto_resolution():
    # 1) 로컬 12B 가능 -> 무조건 local
    assert gates.resolve_gate_mode("auto", "auto", True, "codex", {"codex": True}) == ("local", None)
    # 2) 로컬 없음 + settings.json 저장된 AI가 설치됨 -> 저장된 AI 우선
    assert gates.resolve_gate_mode("auto", "auto", False, "codex", {"claude-haiku": True, "codex": True}) == ("agent", "codex")
    # 자료화면에서 Claude(Sonnet)를 골랐어도 듣는 일은 Haiku가 한다
    assert gates.resolve_gate_mode("auto", "auto", False, "claude-sonnet", {"antigravity": True, "claude-haiku": True, "claude-sonnet": True}) == ("agent", "claude-haiku")
    # 3) 로컬 없음 + 저장값 없음 -> antigravity -> claude-haiku -> codex 우선순위
    assert gates.resolve_gate_mode("auto", "auto", False, None, {"antigravity": True, "claude-haiku": True}) == ("agent", "antigravity")
    assert gates.resolve_gate_mode("auto", "auto", False, None, {"claude-haiku": True, "codex": True}) == ("agent", "claude-haiku")
    assert gates.resolve_gate_mode("auto", "auto", False, None, {"codex": True}) == ("agent", "codex")
    # 4) 로컬 없음 + CLI 없음 -> heuristic
    assert gates.resolve_gate_mode("auto", "auto", False, None, {}) == ("heuristic", None)
    # 5) 명시적 --gate agent 인데 설치된 CLI 없음 -> RuntimeError
    try:
        gates.resolve_gate_mode("agent", "auto", False, None, {})
        raise AssertionError("expected RuntimeError when no agent CLI exists")
    except RuntimeError:
        pass


def test_agent_gate_saver_throttle_and_fallback():
    sys.path.insert(0, str(ROOT))
    from agent import AgentError

    class FakeBrain:
        label = "Fake CLI"

        def __init__(self):
            self.usage = {"calls": 0, "input": 0, "cached": 0, "output": 0}
            self.calls = []
            self.fail_next = False

        async def start(self):
            pass

        async def ask(self, system, question):
            self.calls.append(question)
            if self.fail_next:
                raise AgentError("한도 초과 테스트")
            self.usage["calls"] += 1
            self.usage["input"] += 120
            self.usage["output"] += 40
            if "예산" in question:
                return {"action": "REMEMBER", "target_card_id": "", "topic_key": "budget", "summary": "예산 80만원", "task": "", "confidence": 0.9}
            return {"action": "WAKE_AGENT", "target_card_id": "", "topic_key": "gpu-cmp", "summary": "", "task": "5070 Ti vs 9070 XT 비교", "confidence": 0.95}

        async def close(self):
            pass

    fake = FakeBrain()
    gate = gates.AgentGate("claude-haiku", repo=ROOT, words={"롤": "리그 오브 레전드"}, brain=fake)
    gate.coalesce_sec = 0.05
    rt = runtime.SessionRuntime(gate_mode="agent")
    init_ev = threading.Event()
    t = threading.Thread(target=gates.run_gate_loop, args=(rt, gate, init_ev), daemon=True)
    t.start()
    assert init_ev.wait(timeout=5.0)
    try:
        # 1) 짧은 잡담은 Saver 프리필터로 0토큰 (LLM 호출 0회)
        rt.push("상대", "응응")
        rt.push("나", "ㅋㅋㅋ")
        time.sleep(0.7)
        assert len(fake.calls) == 0, f"expected 0 calls for chitchat, got {len(fake.calls)}"

        # 2) 친구(상대) 취소 발화는 CONTROL_FAST_RE로 0ms 즉시 wake (LLM 호출 0회!)
        rt.push("상대", "잠깐 멈춰")
        w_cancel = rt.wait(after=0, timeout=1.0, debounce=0.05)
        assert w_cancel["reason"] == "cancel" and len(fake.calls) == 0

        # 3) 작업 발화 -> 정확히 1회 호출 -> WAKE_AGENT & gate_usage 반영
        seq_after_cancel = w_cancel["seq"]
        rt.push("상대", "5070 Ti랑 9070 XT 비교해 줘")
        w_wake = rt.wait(after=seq_after_cancel, timeout=3.0, debounce=0.1)
        assert w_wake["reason"] == "wake_agent"
        assert len(fake.calls) == 1
        assert rt.gate_usage["calls"] == 1

        # 4) 6초 Saver gap 안에는 연속 작업 발화도 즉시 재호출되지 않음
        rt.push("나", "마우스 추천도 해 줘")
        time.sleep(0.8)
        assert len(fake.calls) == 1

        # 5) Saver gap(6s) 경과 대신 last를 뒤로 돌려 REMEMBER 자동 기록 & AgentError 30초 폴백 검증
        gate.saver.last = -99.0
        rt.push("나", "내 예산은 80만원까지야")
        time.sleep(0.9)
        assert "예산 80만원" in rt.status()["memory"]["constraints"]
        assert len(fake.calls) == 2

        gate.saver.last = -99.0
        fake.fail_next = True
        seq_before_err = rt.seq
        rt.push("상대", "노트북 추천 비교해 줘")
        w_fb = rt.wait(after=seq_before_err, timeout=3.0, debounce=0.1)
        assert w_fb["reason"] == "wake_agent", w_fb
        assert "게이트 임시 폴백" in rt.error
    finally:
        rt.stop()
        t.join(timeout=3.0)


def test_install_skill_junction():
    sys.path.insert(0, str(ROOT))
    import install_skill

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target = base / "src_skill"
        target.mkdir()
        dest = base / "dst" / "call-sidekick"
        assert install_skill.link_junction(dest, target) == "linked"
        assert dest.resolve() == target.resolve()
        assert install_skill.link_junction(dest, target) == "already"

        manual = base / "manual_dir"
        manual.mkdir()
        assert install_skill.link_junction(manual, target) == "exists_manual"


def test_card_payload_variants_are_never_blank():
    """워커가 키 이름을 다르게 써도 보드에 내용이 보이고, 빈 결과는 완료로 끝내지 못하게 알린다."""
    t = runtime.tidy_payload
    r = t("table", {"title": "B 추천", "columns": ["모델", "가격"], "data": [{"model": "A", "price": 129}, {"model": "B", "price": None}]})
    assert r["headline"] == "B 추천" and r["headers"] == ["모델", "가격"] and r["rows"] == [["A", "129"], ["B", ""]], r
    good = {"headline": "h", "headers": ["a"], "rows": [["1"]]}
    assert t("table", good) == good
    assert t("checklist", {"items": [{"text": "x", "done": True}, "y", {"label": "z", "status": "warn"}]})["items"] == [
        {"text": "x", "status": "ok"}, {"text": "y", "status": "todo"}, {"text": "z", "status": "warn"}]
    assert t("calc", {"rows": [["숙박", "10만원"]], "total": 100000}) == {"rows": [["숙박", "10만원"]], "total": "100000", "items": [{"label": "숙박", "value": "10만원", "note": ""}]}
    assert t("links", ["https://a.kr", {"name": "B", "link": "https://b.kr"}])["items"] == [{"title": "", "url": "https://a.kr"}, {"title": "B", "url": "https://b.kr"}]
    assert t("summary", {"summary": "결론", "items": ["하나", {"a": "둘", "b": "셋"}]})["bullets"] == ["하나", "둘 · 셋"]
    rt = runtime.SessionRuntime()
    rt.card_start({"id": "a1", "title": "비교"})
    assert "warning" in rt.card_update({"id": "a1", "status": "done"})[1]
    assert "warning" not in rt.card_update({"id": "a1", "status": "done", "payload": {"summary": "결론"}})[1]
    rt.card_start({"id": "a2", "title": "초기값", "card_type": "table", "payload": {"columns": ["항목"], "data": [{"x": "1"}]}})
    assert rt.cards["a2"]["payload"]["rows"] == [["1"]]
    rt.cards["a2"]["_fresh"].append("조건 변경")
    code, res = rt.card_update({"id": "a2", "expected_gen": 1, "status": "failed", "payload": {"headline": "실패"}})
    assert code == 200 and res["card"]["status"] == "failed" and res["new_conditions"] == ["조건 변경"]
    import stage
    assert stage.board_of({"card_type": "calc", "payload": {"items": [{"label": "항목만"}]}}) == {"layout": "facts", "items": [{"name": "항목만", "text": ""}]}


if __name__ == "__main__":
    test_card_payload_variants_are_never_blank()
    test_install_skill_junction()
    test_heuristic_rules_on_labelled_talk()
    test_gate_starts_early_but_judges_the_same_batch()
    test_heuristic_domain_agnostic_and_bitemporal_and_lease()
    test_gate_auto_resolution()
    test_gate_mode_does_not_wake_on_chatter()
    test_requests_are_not_lost_and_banter_is_not_control()
    test_grown_lines_and_two_requests_in_one_breath()
    test_condition_changes_and_silent_workers()
    test_gate_server_dies_with_daemon()
    test_live_browser_screen()
    test_shared_stage_shows_answers_not_work()
    test_dead_local_gate_falls_back()
    test_cli_bom_file_and_stop_while_waiting()
    test_agent_gate_saver_throttle_and_fallback()
    test_security_watchdog_and_session_cleanup()
    test_local_gate_collaboration_and_owner_only_and_sse_cli()
    print("OK: test_call_sidekick passed")
