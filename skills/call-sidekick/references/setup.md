# 사양·모델·보안 참고

처음 설치하거나, 게이트가 안 뜨거나, 사용자가 모델·사양을 물을 때만 읽는다.

## 게이트 모드 (`voice_feed.py --gate`)

| 환경 | 옵션 | 동작 |
| :--- | :--- | :--- |
| VRAM 12~16GB 이상 | `auto`(기본) / `local` | 로컬 Gemma 4 12B + GPU Cohere 2.0. 게이트 토큰 0원, 판별 약 1.2초, VRAM 약 10.7GB |
| GPU 없음·VRAM 부족 | `auto`(자동 감지) / `agent [--gate-agent antigravity\|claude-haiku\|codex]` | Cohere `Q4_K_M`(1.34GB, 내장 그래픽과 CPU 중 빠른 쪽. `CALL_SIDEKICK_STT_CPU=1`이면 CPU만, 최대 4스레드) + 저가 에이전트 게이트. 우선순위 antigravity → claude-haiku → codex |
| 게이트 토큰 0원 | `heuristic` | 화행 규칙만 사용. 앞 대화와 진행 중인 일을 모르므로 AI 게이트보다 자주 틀린다 |

- 게이트 시작에 실패하거나 도중에 고장 나면 화행 규칙으로 바꿔 계속 듣고, `wait` 결과의 `[알림]`과 보드 상단에 이유를 표시한다.
- 낯선 사람이 있는 공개방은 `--owner-only-control`(상대의 취소·제어를 무시).
- 유휴 30분(`--idle-timeout 1800`)이면 마이크와 VRAM을 비우고 스스로 종료한다. 말이나 카드 작업만 활동으로 치고, `wait`와 보드 새로고침은 치지 않는다.

## 권장 모델

듣는 AI(저사양 게이트)는 코드에 정해져 있다: Claude Haiku(Medium), Gemini Helium(Low), 코덱스 기본 모델(Low). 아래는 일하는 AI로, 사용자가 에이전트에서 고른다.

| 런타임 | 메인(통화 내내) | 워커(단발) |
| :--- | :--- | :--- |
| Antigravity | Gemini Helium (Medium) | `inherit` (메인과 같은 모델) |
| Claude Code | Sonnet (Low) | 메인과 같은 모델 |
| Codex | 가벼운 모델 (Medium) | 메인과 같은 모델 |

High·XHigh·Neon·Carbon·Orchestrator는 메인으로 쓰지 않는다. 말이 들어올 때마다 생각이 길어져 느리고 한도를 빨리 쓴다.

## 상태와 보안

- 대화와 기억은 메모리에만 있고 디스크에 저장하지 않는다. `clear`로 비운다.
- 임의 로컬 포트 + Bearer 토큰 + Host/Origin/CSRF 검사. 세션 정보는 `~/.call-sidekick/sidekick_session.json`.
- 카드의 `gen`은 조건이 바뀌거나 취소될 때 오른다. 옛 `gen`의 결과는 `STALE_DISCARDED`(종료 코드 2)로 버려진다.
- 게이트 품질 확인: 저장소에서 `python tests/check_gate.py --unseen -v`.
