"""실시간 범용 음성 작업 비서(Call Sidekick) 런타임 데몬 (순수 RAM, 디스크 저장 없음).

call-sidekick의 ears.py(소리 캡처 + 말 자르기 + 받아쓰기)를
그대로 재사용하며, 4계층 구조로 동작한다:
1. Local Gate Plane: 이미 설치된 Gemma 4 12B(llama-server, 평면 json_schema, max_tokens=224)로
   도메인 편향 없이 IGNORE / REMEMBER / UPDATE_RUNNING / WAKE_AGENT / CANCEL 5분류 수행.
   (모델 부재·장애 시 도메인 무관 화행 휴리스틱으로 폴백. 기본은 나+상대 전원 협업 허용.)
2. Pure-RAM Bitemporal Ledger: SQLite 3.45.3 WAL-Reset 손상 버그 회피 + 디스크 저장 0 원칙.
   valid_from_seq / invalidated_at_seq 로 오래된 제약·사실 오염(Context Rot) 방지.
3. Concurrency Plane: 카드별 gen_id(구세대 늦은 커밋 409 폐기) + 1슬롯 browser_lease(락) +
   유휴 자동 종료 워치독(HUD/SSE 폴링은 활동으로 치지 않음).
4. Security & SSE Briefing HUD: 랜덤 루프백 포트 + Bearer 토큰 + Host/Origin/Sec-Fetch-Site/
   X-Call-Sidekick CSRF 가드 + 범용 브리핑 카드(summary/table/calc/checklist/links) SSE 푸시.
"""
import argparse
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from gate import AgentGate, discover_agents, LocalGate, resolve_gate_mode, run_gate_loop
from runtime import SessionRuntime
from server import make_handler, shutdown_soon

DATA = Path.home() / ".call-sidekick"
SETTINGS = DATA / "settings.json"
DEFAULT_SESSION_FILE = DATA / "sidekick_session.json"
APP_PORT = 8790


def find_repo(explicit=None):
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    if env := os.environ.get("CALL_SIDEKICK_DIR"):
        candidates.append(Path(env))
    here = Path(__file__).resolve()
    candidates.extend([here.parents[3], here.parents[2], Path.cwd()])
    marker = DATA / "repo.txt"
    if marker.exists():
        candidates.append(Path(marker.read_text("utf-8").strip()))
    for p in candidates:
        if (p / "audio.py").exists() and (p / "stt.py").exists():
            return p
    raise FileNotFoundError("call-sidekick 저장소(audio.py, stt.py)를 찾지 못했습니다. --repo 또는 CALL_SIDEKICK_DIR을 지정하세요.")


def port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def load_words(repo):
    words = {}
    for path in (repo / "words.txt", DATA / "words.txt"):
        if not path.exists():
            continue
        try:
            for line in path.read_text("utf-8-sig").splitlines():
                word, _, meaning = (x.strip() for x in line.partition("="))
                if word and not word.startswith("#"):
                    words[word] = meaning
        except OSError:
            continue
    return words


def start_audio(runtime, allowed):
    from ears import WHO, Ears

    def on_text(source, text, again, ended):
        seq = runtime.push(WHO[source], text, again)
        print(f"[{seq}] {WHO[source]}{'(보정)' if again else ''}: {text}", flush=True)

    ears = Ears(on_text, lambda: runtime.stopping, json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}, allowed)
    ears.load()
    runtime.captures.update(ears.captures)
    ears.start()


def check_existing_session(session_file):
    if not session_file or not session_file.exists():
        return None
    try:
        info = json.loads(session_file.read_text("utf-8"))
        port = int(info["port"])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=0.6) as r:
            if r.status == 200:
                return info
    except Exception:
        pass
    return None


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="Call Sidekick 범용 실시간 음성 비서 런타임")
    p.add_argument("--port", type=int, default=0, help="0이면 OS 랜덤 루프백 포트 할당")
    p.add_argument("--session-file", default=str(DEFAULT_SESSION_FILE))
    p.add_argument("--no-session-file", action="store_true")
    p.add_argument("--repo", default=None)
    p.add_argument("--gate", choices=["auto", "local", "agent", "heuristic"], default="auto")
    p.add_argument("--gate-agent", choices=["auto", "claude-haiku", "codex", "antigravity"], default="auto")
    p.add_argument("--gate-exe", default=None)
    p.add_argument("--gate-model", default=None)
    p.add_argument("--gate-url", default=None, help="테스트/외부 OpenAI 호환 게이트 서버 URL")
    p.add_argument("--gate-port", type=int, default=0)
    p.add_argument("--batch-chars", type=int, default=120)
    p.add_argument("--stale-sec", type=float, default=25.0)
    p.add_argument("--cooldown-sec", type=float, default=15.0)
    p.add_argument("--idle-timeout", type=float, default=1800.0)
    p.add_argument("--owner-only-control", action="store_true", help="공개방용: 본인(나) 음성만 CANCEL/제어 허용")
    p.add_argument("--no-me", action="store_true")
    p.add_argument("--no-others", action="store_true")
    p.add_argument("--no-audio", action="store_true")
    p.add_argument("--no-stage", action="store_true", help="공유 화면 없이 작업 보드만 쓴다")
    p.add_argument("--allow-inject", action="store_true")
    args = p.parse_args()

    session_file = None if args.no_session_file else Path(args.session_file)
    if session_file:
        if existing := check_existing_session(session_file):
            print(f"ALREADY_RUNNING port={existing['port']} hud={existing.get('hud_url', '')}", flush=True)
            return
    if port_open(APP_PORT):
        print(f"[경고] 통화 사이드킥(포트 {APP_PORT})이 실행 중입니다. VRAM·장치 충돌을 피하려면 먼저 닫아 주세요.", file=sys.stderr, flush=True)

    repo = find_repo(args.repo)
    sys.path.insert(0, str(repo))
    DATA.mkdir(exist_ok=True)
    (DATA / "repo.txt").write_text(str(repo), "utf-8")
    words = load_words(repo)

    from brain import MODEL, SERVER_EXE

    gate_exe = args.gate_exe or SERVER_EXE
    gate_model = args.gate_model or MODEL
    has_local = bool(args.gate_url) or (Path(gate_exe).exists() and Path(gate_model).exists())
    saved_cfg = json.loads(SETTINGS.read_text("utf-8")) if SETTINGS.exists() else {}
    available_agents = {} if (args.gate in ("local", "heuristic") or (args.gate == "auto" and has_local)) else discover_agents(repo)
    gate_mode, gate_agent = resolve_gate_mode(args.gate, args.gate_agent, has_local, saved_cfg.get("ai"), available_agents)

    token = secrets.token_urlsafe(24)
    runtime = SessionRuntime(
        batch_chars=args.batch_chars,
        idle_timeout=args.idle_timeout,
        stale_sec=args.stale_sec,
        cooldown_sec=args.cooldown_sec,
        gate_mode=gate_mode,
        owner_only_control=args.owner_only_control,
    )
    runtime.words = words

    server_ref = [None]
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(runtime, server_ref, token, args.allow_inject))
    server.daemon_threads = True
    server_ref[0] = server
    actual_port = server.server_address[1]
    hud_url = f"http://127.0.0.1:{actual_port}/?token={token}"

    def write_session(stage_url=""):
        if not session_file:
            return
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text(
            json.dumps({
                "port": actual_port,
                "token": token,
                "pid": os.getpid(),
                "hud_url": hud_url,
                "stage_url": stage_url,
                "space": runtime.space,
                "gate_mode": gate_mode,
                "gate_agent": gate_agent,
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    write_session()
    gate = None
    if gate_mode == "local":
        gate = LocalGate(exe=gate_exe, model=gate_model, url=args.gate_url, port=args.gate_port, words=words)
    elif gate_mode == "agent":
        gate = AgentGate(gate_agent, repo=repo, words=words)
        runtime.gate_label = gate.label

    def boot():
        try:
            if not args.no_audio:
                start_audio(runtime, [s for s, off in (("me", args.no_me), ("others", args.no_others)) if not off])
            if gate_mode == "local" and gate is not None:
                try:
                    gate.start()
                    threading.Thread(target=run_gate_loop, args=(runtime, gate), daemon=True, name="gate-worker").start()
                except Exception as e:
                    print(f"[voice_feed] 로컬 게이트 시작 실패: {e}", file=sys.stderr, flush=True)
                    gate.close()
                    runtime.use_heuristic(e)
            elif gate_mode == "agent" and gate is not None:
                init_ev = threading.Event()
                threading.Thread(target=run_gate_loop, args=(runtime, gate, init_ev), daemon=True, name="gate-worker").start()
                init_ev.wait(timeout=30)
            if not args.no_stage and not args.gate_url:
                from stage import Stage

                # 로컬 모델이 없으면 자동 자료 화면은 쉬고 비서의 답만 띄운다. 에이전트에 두 번 묻지 않으려는 것
                stage = Stage(repo, runtime, gate if runtime.gate_mode == "local" else None, hud_url)
                write_session(stage.start())
                if stage.url:
                    runtime.stage = stage
            runtime.ready = True
            with runtime.cond:
                runtime._bump_state()
            print(f"VOICE_FEED_READY port={actual_port} gate={gate_mode} agent={gate_agent or '-'} hud={hud_url}", flush=True)
        except Exception as e:
            runtime.error = f"{type(e).__name__}: {e}"
            with runtime.cond:
                runtime._bump_state()
            print(f"VOICE_FEED_ERROR: {runtime.error}", file=sys.stderr, flush=True)

    def watchdog():
        if args.idle_timeout <= 0:
            return
        interval = min(5.0, max(0.2, args.idle_timeout / 4))
        while not runtime.stopping:
            time.sleep(interval)
            if not runtime.stopping and time.monotonic() - runtime.last_active >= args.idle_timeout:
                print("[voice_feed] 유휴 시간 초과로 자동 종료합니다.", file=sys.stderr, flush=True)
                runtime.stop()
                shutdown_soon(server)
                break

    threading.Thread(target=boot, daemon=True, name="voice-boot").start()
    threading.Thread(target=watchdog, daemon=True, name="idle-watchdog").start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        runtime.stop()
        if gate_mode == "local" and gate is not None:
            gate.close()
        server.server_close()
        if session_file:
            try:
                cur = json.loads(session_file.read_text("utf-8"))
                if cur.get("pid") == os.getpid():
                    session_file.unlink(missing_ok=True)
            except Exception:
                pass


if __name__ == "__main__":
    main()
