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
import voice_feed  # noqa: E402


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


def test_heuristic_domain_agnostic_and_bitemporal_and_lease():
    assert voice_feed.classify_heuristic("어디 가?") == "chatter"
    assert voice_feed.classify_heuristic("얼마?") == "chatter"
    assert voice_feed.classify_heuristic("5070 Ti랑 9070 XT 실성능 차이 얼마야?") == "wake_agent"
    assert voice_feed.classify_heuristic("롤 이번 패치 너프 내용 진짜야?") == "wake_agent"
    assert voice_feed.classify_heuristic("회의 다음 주 화요일로 확정하자") == "remember"
    assert voice_feed.classify_heuristic("잠깐 멈춰 봐") == "cancel"
    assert voice_feed.classify_heuristic("잠깐 그거 취소해") == "cancel"
    assert voice_feed.classify_heuristic("그거 취소해 줘") == "cancel"
    assert voice_feed.classify_heuristic("방금 거 취소") == "cancel"
    assert voice_feed.classify_heuristic("비행기 예약 취소 수수료가 얼마인지 알아봐 줘") == "wake_agent"

    rt = voice_feed.SessionRuntime(gate_mode="heuristic", batch_chars=80, stale_sec=0.35)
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
    solid_len = len(voice_feed.SOLID.findall(long_chatter))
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
                sys.executable, str(SCRIPTS / "voice_feed.py"),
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
                http_req(f"{base}/status?meters=1", headers=auth)
                time.sleep(0.25)
            assert proc.poll() == 0, f"watchdog failed (code={proc.poll()})"
            assert not sf.exists(), "session_file was not cleaned up"
        finally:
            if proc.poll() is None:
                proc.kill()


def test_local_gate_collaboration_and_owner_only_and_sse_cli():
    def responder(prompt):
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
                sys.executable, str(SCRIPTS / "voice_feed.py"),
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
            c_res = json.loads(op("card", "start", "c1", "GPU 비교", "--topic", "gpu-cmp").stdout)
            assert c_res["card"]["gen_id"] == 1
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
            res_upd = json.loads(op("--json", "wait", "--after", str(seq2), "--timeout", "6", "--debounce", "0.1").stdout)
            assert res_upd["reason"] == "update_running", res_upd
            assert res_upd["target_card_id"] == "c1"
            stale = op("card", "update", "c1", "--gen", "1", "--status", "done", check=False)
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
                sys.executable, str(SCRIPTS / "voice_feed.py"),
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


def test_gate_auto_resolution():
    # 1) 로컬 12B 가능 -> 무조건 local
    assert voice_feed.resolve_gate_mode("auto", "auto", True, "codex", {"codex": True}) == ("local", None)
    # 2) 로컬 없음 + settings.json 저장된 AI가 설치됨 -> 저장된 AI 우선
    assert voice_feed.resolve_gate_mode("auto", "auto", False, "codex", {"claude-haiku": True, "codex": True}) == ("agent", "codex")
    # 3) 로컬 없음 + 저장값 없음 -> antigravity -> claude-haiku -> codex 우선순위
    assert voice_feed.resolve_gate_mode("auto", "auto", False, None, {"antigravity": True, "claude-haiku": True}) == ("agent", "antigravity")
    assert voice_feed.resolve_gate_mode("auto", "auto", False, None, {"claude-haiku": True, "codex": True}) == ("agent", "claude-haiku")
    assert voice_feed.resolve_gate_mode("auto", "auto", False, None, {"codex": True}) == ("agent", "codex")
    # 4) 로컬 없음 + CLI 없음 -> heuristic
    assert voice_feed.resolve_gate_mode("auto", "auto", False, None, {}) == ("heuristic", None)
    # 5) 명시적 --gate agent 인데 설치된 CLI 없음 -> RuntimeError
    try:
        voice_feed.resolve_gate_mode("agent", "auto", False, None, {})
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
    gate = voice_feed.AgentGate("claude-haiku", repo=ROOT, words={"롤": "리그 오브 레전드"}, brain=fake)
    gate.coalesce_sec = 0.05
    rt = voice_feed.SessionRuntime(gate_mode="agent")
    init_ev = threading.Event()
    t = threading.Thread(target=voice_feed.run_gate_loop, args=(rt, gate, init_ev), daemon=True)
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


if __name__ == "__main__":
    test_install_skill_junction()
    test_heuristic_domain_agnostic_and_bitemporal_and_lease()
    test_gate_auto_resolution()
    test_agent_gate_saver_throttle_and_fallback()
    test_security_watchdog_and_session_cleanup()
    test_local_gate_collaboration_and_owner_only_and_sse_cli()
    print("OK: test_call_sidekick passed")
