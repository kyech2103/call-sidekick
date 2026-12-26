"""Call Sidekick 범용 통합 CLI (표준 라이브러리 전용, 도메인 무관).

session_file(~/.call-sidekick/sidekick_session.json)에서 랜덤 포트·Bearer 토큰을 자동 발견해:
- 음성 대기: wait / peek / pause / resume / flush / stop
- 바이템포럴 메모리: goal / constraint / decision / fact / clear / state / context
- 범용 브리핑 카드(gen_id): card start / update / cancel
- 브라우저 1슬롯 락: lease acquire / release
- 선택적 도메인 레시피 실행: recipe <name> --data '<json>' (../recipes/<name>.mjs)
- 라이브 브리핑 HUD 창 실행: hud
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DATA = Path.home() / ".call-sidekick"
DEFAULT_SESSION_FILE = DATA / "sidekick_session.json"
RECIPES_DIR = Path(__file__).resolve().parents[1] / "recipes"
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]
SAFE_RECIPE_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def load_session(args):
    port = args.port
    token = args.token
    sf = Path(args.session_file) if args.session_file else DEFAULT_SESSION_FILE
    if (port is None or not token) and sf.exists():
        try:
            info = json.loads(sf.read_text("utf-8"))
            if port is None:
                port = int(info["port"])
            if not token:
                token = str(info.get("token", ""))
        except Exception:
            pass
    if port is None:
        raise RuntimeError(f"실행 중인 Call Sidekick 세션을 찾지 못했습니다 ({sf}). 먼저 voice_feed.py를 시작하세요.")
    return port, token or ""


def req(url, method="GET", body=None, token="", timeout=315):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if method != "GET":
        headers["X-Call-Sidekick"] = "1"
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"ok": False, "error": raw}


def wait_ready(base, token, max_wait):
    deadline = time.monotonic() + max_wait
    last_err = None
    while time.monotonic() < deadline:
        try:
            code, st = req(f"{base}/status", token=token, timeout=5)
            if code == 403:
                raise RuntimeError(f"토큰/권한 오류(403): {st}")
            if st.get("error"):
                raise RuntimeError(f"voice_feed 오류: {st['error']}")
            if st.get("ready"):
                return st
        except (urllib.error.URLError, OSError) as e:
            last_err = e
        time.sleep(0.4)
    raise TimeoutError(f"voice_feed가 {max_wait}초 안에 준비되지 않았습니다 ({last_err})")


def print_memory_summary(mem, include_done=False):
    if mem.get("goal"):
        print(f"[목표] {mem['goal']}")
    if mem.get("constraints"):
        print("[제약조건] " + " | ".join(mem["constraints"]))
    if mem.get("decisions"):
        print("[합의사항] " + " | ".join(mem["decisions"]))
    cards = mem.get("cards") or []
    running = [c for c in cards if c.get("status") == "running"]
    if running:
        print("[진행중 카드] " + " | ".join(f"{c['id']}(gen={c['gen_id']}):{c['title']}" for c in running))
    if include_done:
        others = [c for c in cards if c.get("status") != "running"]
        if others:
            print("[완료/취소/실패 카드]")
            for c in others[-8:]:
                print(f"  - [{c['status']} gen={c['gen_id']}] {c['id']}:{c['title']}")
    facts = (mem.get("facts") or [])[-8:]
    if facts:
        print("[핵심 사실]")
        for f in facts:
            tail = f" ({f['url']})" if f.get("url") else ""
            print(f"  - {f['key']}: {f['value']}{tail}")
    if mem.get("lease"):
        ls = mem["lease"]
        print(f"[브라우저 락] {ls.get('holder')} (card={ls.get('card_id') or '-'})")


def print_wait_result(data):
    print(
        f"NEXT_SEQ={data['seq']} REASON={data.get('reason', '')} "
        f"TIMEOUT={data['timeout']} STOPPED={data['stopped']} PAUSED={data.get('paused', False)} "
        f"CONTROL_ALLOWED={data.get('control_allowed', True)}"
    )
    if data.get("task_hint"):
        print(f"[게이트 힌트] {data['task_hint']}")
    if data.get("target_card_id"):
        print(f"[대상 카드] {data['target_card_id']}")
    print_memory_summary(data.get("memory") or {}, include_done=False)
    ctx = data.get("context") or []
    if ctx:
        print("[직전 문맥]")
        for i in ctx[-6:]:
            print(f"  [{i['ts']}] {i['who']}: {i['text']}")
    items = data.get("items") or []
    if items:
        print("[새 발화]")
        for i in items:
            tag = "(보정)" if i.get("again") else ""
            mark = f"<{i['kind']}> " if i.get("kind") in ("cancel", "wake_agent", "update_running", "remember") else ""
            print(f"  [{i['ts']}] {mark}{i['who']}{tag}: {i['text']}")


def open_hud(port, token):
    url = f"http://127.0.0.1:{port}/?token={urllib.parse.quote(token, safe='')}"
    exe = next((b for b in BROWSERS if Path(b).exists()), None)
    if not exe:
        print(f"브라우저에서 {url} 을 여세요.")
        return
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    subprocess.Popen(
        [
            exe,
            f"--app={url}",
            f"--user-data-dir={DATA / 'browser'}",
            "--window-size=1180,760",
            "--no-first-run",
            "--no-default-browser-check",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    print(f"HUD_OPENED http://127.0.0.1:{port}/")


def run_recipe(name, data_json, card_id, timeout, args):
    if not SAFE_RECIPE_RE.match(name):
        print(f"ERROR: 잘못된 레시피 이름: {name}", file=sys.stderr)
        sys.exit(2)
    recipe_path = (RECIPES_DIR / f"{name}.mjs").resolve()
    if recipe_path.parent != RECIPES_DIR.resolve() or not recipe_path.exists():
        print(f"ERROR: 레시피를 찾지 못했습니다: {recipe_path}", file=sys.stderr)
        sys.exit(2)
    ego_bin = shutil.which("ego-browser")
    if not ego_bin:
        print("ERROR: ego-browser 명령을 PATH에서 찾지 못했습니다.", file=sys.stderr)
        sys.exit(127)

    cmd_obj = json.loads(data_json)
    lease_id = ""
    base, token = "", ""
    # 실행 중인 데몬이 있으면 자동으로 브라우저 1슬롯 락 획득/해제
    try:
        port, token = load_session(args)
        base = f"http://127.0.0.1:{port}"
        code, lres = req(
            f"{base}/lease/acquire",
            method="POST",
            body={"holder": f"recipe:{name}", "card_id": card_id, "ttl": max(30, timeout + 15), "wait": 30},
            token=token,
            timeout=35,
        )
        if code == 409:
            print(f"ERROR: 브라우저가 다른 작업({lres.get('holder')})에서 사용 중입니다.", file=sys.stderr)
            sys.exit(3)
        lease_id = lres.get("lease_id", "")
    except (RuntimeError, urllib.error.URLError, OSError):
        pass

    DATA.mkdir(exist_ok=True)
    tmp_cmd = DATA / f"recipe_cmd_{os.getpid()}_{int(time.time() * 1000)}.json"
    tmp_cmd.write_text(json.dumps(cmd_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    recipe_url = recipe_path.as_posix()
    cmd_param = urllib.parse.quote(tmp_cmd.as_posix(), safe="")
    expr = f"await import(new URL('file:///{recipe_url}?cmd={cmd_param}').href)"
    try:
        proc = subprocess.run(
            [ego_bin, "nodejs", "-e", expr],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(f"ERROR: recipe '{name}' 실행이 {timeout}초 제한을 초과했습니다.", file=sys.stderr)
        sys.exit(124)
    finally:
        try:
            tmp_cmd.unlink(missing_ok=True)
        except OSError:
            pass
        if lease_id and base:
            try:
                req(f"{base}/lease/release", method="POST", body={"lease_id": lease_id}, token=token, timeout=5)
            except Exception:
                pass
    if proc.stdout:
        print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="")
    sys.exit(proc.returncode)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="Call Sidekick 범용 제어 CLI")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--token", default="")
    p.add_argument("--session-file", default=str(DEFAULT_SESSION_FILE))
    p.add_argument("--wait-ready", type=float, default=90.0)
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sub.add_parser("state")
    sub.add_parser("context")
    sub.add_parser("hud")
    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("flush")
    sub.add_parser("clear")
    sub.add_parser("stop")

    pw = sub.add_parser("wait")
    pw.add_argument("--after", type=int, default=0)
    pw.add_argument("--timeout", type=float, default=300.0)
    pw.add_argument("--debounce", type=float, default=1.2)
    pw.add_argument("--raw", action="store_true")

    pp = sub.add_parser("peek")
    pp.add_argument("--after", type=int, default=0)

    pg = sub.add_parser("goal")
    pg.add_argument("text")

    pc = sub.add_parser("constraint")
    pc.add_argument("text")
    pc.add_argument("--who", default="")
    pc.add_argument("--rm", action="store_true")

    pd = sub.add_parser("decision")
    pd.add_argument("text")
    pd.add_argument("--who", default="")
    pd.add_argument("--rm", action="store_true")

    pf = sub.add_parser("fact")
    pf.add_argument("key")
    pf.add_argument("value", nargs="?", default="")
    pf.add_argument("--url", default="")
    pf.add_argument("--who", default="")
    pf.add_argument("--rm", action="store_true")

    pcard = sub.add_parser("card")
    pc_sub = pcard.add_subparsers(dest="card_cmd", required=True)
    pcs = pc_sub.add_parser("start")
    pcs.add_argument("id")
    pcs.add_argument("title")
    pcs.add_argument("--topic", default="")
    pcs.add_argument("--subagent", default="")
    pcu = pc_sub.add_parser("update")
    pcu.add_argument("id")
    pcu.add_argument("--title", default="")
    pcu.add_argument("--type", choices=["summary", "table", "calc", "checklist", "links"], default="")
    pcu.add_argument("--data", default="")
    pcu.add_argument("--data-file", default="")
    pcu.add_argument("--sources", default="")
    pcu.add_argument("--sources-file", default="")
    pcu.add_argument("--status", choices=["running", "done", "failed"], default="")
    pcu.add_argument("--gen", type=int, default=None)
    pcc = pc_sub.add_parser("cancel")
    pcc.add_argument("id")

    pl = sub.add_parser("lease")
    pl_sub = pl.add_subparsers(dest="lease_cmd", required=True)
    pla = pl_sub.add_parser("acquire")
    pla.add_argument("holder")
    pla.add_argument("--card", default="")
    pla.add_argument("--ttl", type=float, default=120.0)
    pla.add_argument("--wait", type=float, default=30.0)
    plr = pl_sub.add_parser("release")
    plr.add_argument("lease_id", nargs="?", default="")
    plr.add_argument("--force", action="store_true")

    pr = sub.add_parser("recipe")
    pr.add_argument("name")
    pr.add_argument("--data", default="")
    pr.add_argument("--data-file", default="")
    pr.add_argument("--card", default="")
    pr.add_argument("--timeout", type=int, default=90)

    args = p.parse_args()

    if args.cmd == "recipe":
        raw_data = Path(args.data_file).read_text("utf-8") if args.data_file else args.data
        if not raw_data:
            print("ERROR: --data 또는 --data-file 중 하나가 필요합니다.", file=sys.stderr)
            sys.exit(2)
        run_recipe(args.name, raw_data, args.card, args.timeout, args)
        return

    port, token = load_session(args)
    base = f"http://127.0.0.1:{port}"

    if args.cmd == "hud":
        open_hud(port, token)
        return

    if args.cmd == "stop":
        try:
            _, res = req(f"{base}/stop", method="POST", token=token, timeout=5)
            print(json.dumps(res, ensure_ascii=False))
        except (urllib.error.URLError, OSError):
            print('{"ok": true, "already_stopped": true}')
        return

    if args.cmd in ("pause", "resume", "flush"):
        _, res = req(f"{base}/{args.cmd}", method="POST", token=token, timeout=5)
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.cmd == "clear":
        _, res = req(f"{base}/memory", method="POST", body={"op": "clear"}, token=token, timeout=5)
        print(json.dumps(res, ensure_ascii=False))
        return

    if args.cmd == "status":
        st = wait_ready(base, token, args.wait_ready)
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return

    if args.cmd == "state":
        _, mem = req(f"{base}/state", token=token, timeout=5)
        if args.json:
            print(json.dumps(mem, ensure_ascii=False, indent=2))
        elif not any(mem.get(k) for k in ("goal", "constraints", "decisions", "facts", "cards", "lease")):
            print("(비어 있음)")
        else:
            print_memory_summary(mem, include_done=True)
        return

    if args.cmd == "context":
        _, ctx = req(f"{base}/context", token=token, timeout=5)
        print(json.dumps(ctx, ensure_ascii=False, indent=2 if not args.json else None))
        return

    if args.cmd == "wait":
        wait_ready(base, token, args.wait_ready)
        raw_q = "&raw=1" if args.raw else ""
        url = f"{base}/wait?after={args.after}&timeout={args.timeout}&debounce={args.debounce}{raw_q}"
        _, data = req(url, token=token, timeout=args.timeout + 15)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            print_wait_result(data)
        return

    if args.cmd == "peek":
        wait_ready(base, token, args.wait_ready)
        _, data = req(f"{base}/wait?after={args.after}&timeout=0&debounce=0", token=token, timeout=5)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            print_wait_result(data)
        return

    if args.cmd == "goal":
        _, res = req(f"{base}/memory", method="POST", body={"op": "goal", "text": args.text}, token=token)
    elif args.cmd == "constraint":
        op = "rm_constraint" if args.rm else "constraint"
        _, res = req(f"{base}/memory", method="POST", body={"op": op, "text": args.text, "who": args.who}, token=token)
    elif args.cmd == "decision":
        op = "rm_decision" if args.rm else "decision"
        _, res = req(f"{base}/memory", method="POST", body={"op": op, "text": args.text, "who": args.who}, token=token)
    elif args.cmd == "fact":
        if args.rm:
            _, res = req(f"{base}/memory", method="POST", body={"op": "rm_fact", "key": args.key}, token=token)
        else:
            _, res = req(
                f"{base}/memory",
                method="POST",
                body={"op": "fact", "key": args.key, "value": args.value, "url": args.url, "who": args.who},
                token=token,
            )
    elif args.cmd == "card":
        if args.card_cmd == "start":
            _, res = req(
                f"{base}/card/start",
                method="POST",
                body={"id": args.id, "title": args.title, "topic_key": args.topic, "subagent_id": args.subagent},
                token=token,
            )
        elif args.card_cmd == "update":
            body = {"id": args.id}
            if args.title:
                body["title"] = args.title
            if args.type:
                body["card_type"] = args.type
            if args.data_file:
                body["payload"] = json.loads(Path(args.data_file).read_text("utf-8"))
            elif args.data:
                body["payload"] = json.loads(args.data)
            if args.sources_file:
                body["sources"] = json.loads(Path(args.sources_file).read_text("utf-8"))
            elif args.sources:
                body["sources"] = json.loads(args.sources)
            if args.status:
                body["status"] = args.status
            if args.gen is not None:
                body["expected_gen"] = args.gen
            code, res = req(f"{base}/card/update", method="POST", body=body, token=token)
            if code == 409:
                print(f"STALE_DISCARDED {json.dumps(res, ensure_ascii=False)}")
                sys.exit(2)
        elif args.card_cmd == "cancel":
            _, res = req(f"{base}/card/cancel", method="POST", body={"id": args.id}, token=token)
    elif args.cmd == "lease":
        if args.lease_cmd == "acquire":
            code, res = req(
                f"{base}/lease/acquire",
                method="POST",
                body={"holder": args.holder, "card_id": args.card, "ttl": args.ttl, "wait": args.wait},
                token=token,
                timeout=max(10, args.wait + 5),
            )
            if code == 409:
                print(f"LEASE_BUSY {json.dumps(res, ensure_ascii=False)}")
                sys.exit(3)
        elif args.lease_cmd == "release":
            _, res = req(
                f"{base}/lease/release",
                method="POST",
                body={"lease_id": args.lease_id, "force": args.force},
                token=token,
            )
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
