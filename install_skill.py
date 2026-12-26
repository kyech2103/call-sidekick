"""Call Sidekick 에이전트 스킬(총무 모드)을 현재 PC에 연결한다."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path.home() / ".call-sidekick"
SKILL_SRC = ROOT / "skills" / "call-sidekick"


def link_junction(dest: Path, target: Path) -> str:
    """Windows 교차점(junction)으로 스킬 폴더를 연결한다. 일반 폴더는 덮어쓰지 않는다."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    target_resolved = target.resolve()
    is_link = dest.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(dest))
    if is_link:
        try:
            if dest.resolve() == target_resolved:
                return "already"
        except OSError:
            pass
        subprocess.run(["cmd", "/c", "rmdir", str(dest)], check=True, capture_output=True)
    elif dest.exists():
        return "exists_manual"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(dest), str(target_resolved)], check=True, capture_output=True)
    return "linked"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not SKILL_SRC.exists():
        raise FileNotFoundError(f"스킬 폴더를 찾지 못했습니다: {SKILL_SRC}")

    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / "repo.txt").write_text(str(ROOT), "utf-8")
    print(f"[확인] 저장소 경로 기록: {DATA / 'repo.txt'} -> {ROOT}")

    home = Path.home()
    targets = [("Antigravity", home / ".gemini" / "config" / "skills" / "call-sidekick", True)]
    if (home / ".claude").exists():
        targets.append(("Claude Code", home / ".claude" / "skills" / "call-sidekick", False))
    if (home / ".codex").exists():
        targets.append(("Codex", home / ".codex" / "skills" / "call-sidekick", False))

    labels = {
        "linked": "연결 완료",
        "already": "이미 연결됨",
        "exists_manual": "기존 일반 폴더가 있어 건너뜀 (직접 확인 필요)",
    }
    for name, dest, _ in targets:
        status = link_junction(dest, SKILL_SRC)
        print(f"[{name}] {labels[status]}: {dest}")

    if shutil.which("ego-browser"):
        print("[브라우저 대행] ego-browser 감지됨 (실사이트 클릭·로그인 대행 사용 가능)")
    else:
        print("[브라우저 대행] ego-browser 미설치 — 웹 검색·계산·브리핑 보드는 그대로 동작하며,")
        print("                 실사이트 클릭·로그인 대행이 필요하면 ego-browser를 추가로 설치하세요.")

    print()
    print("=== 사용 방법 ===")
    print("1. 새 대화를 열고 가벼운 모델/노력 수준을 고르세요 (Antigravity: Gemini Helium Low~Medium / Claude: Haiku Low~Medium·Sonnet Low / Codex: 경량 Low~Medium).")
    print("2. '/call-sidekick' 또는 '통화 대행 시작해 줘'라고 입력하면 실시간 음성 총무가 켜집니다.")
    print("3. 고사양 PC(VRAM 12GB+)는 install-local-ai.bat으로 로컬 12B(0원), 없으면 저사양 모드로 자동 동작합니다.")


if __name__ == "__main__":
    main()
