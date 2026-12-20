---
status: in-progress
task: linux-port
---

# M3: claude-config 리눅스 이식과 ~/.claude 활성화 (1단계, claude-config 저장소 계획)

## Context
- 원본: `~/dev/_migrate/claude-home` (git, main `bbc51ca`), 작업 트리 `~/dev/_wt/claude-config`. 이 계획은 승인 뒤 그 저장소의 `docs/plans/2026-12-20-linux-port.md`에 저장한다.
- **사용자 결정(2026-12-20): 활성화 대상은 `/home/csh/.claude`.** 이 세션은 `root`로 돌지만 저장소 작업은 `runuser -u csh`로 해서 소유자를 csh로 유지한다.
- 기준 브랜치는 main(`deb0c76`, Windows의 활성 설정)이다. `devenv-final`(main보다 3커밋 앞, 미병합)은 건드리지 않는다.
- 기준선(수정 전, 리눅스, Python 3.13): 46개 모듈 중 23개 실패, 실패 127건(`/tmp/cc-baseline.log`).
- 리눅스에 uv·ruff·pwsh가 PATH에 없다(`/home/csh/.local/bin/uv`만 있음). python3 3.15, gh, node는 있다.

## 찾은 Windows 전용 부분 (읽기만 함)
- `settings.json`: 훅 명령 16개가 `C:/Users/user/AppData/.../python.exe -I C:/Users/user/.claude/hooks/*.py`. SessionStart의 인터프리터 확인은 `powershell -Command`.
- `hooks/approvals.py`, `hooks/session_store.py`: 파일 잠금 `msvcrt.locking`, 콘솔 판별 `ctypes.windll.kernel32.GetConsoleMode`.
- `hooks/notify.py`: PowerShell 토스트(`CREATE_NO_WINDOW`).
- `hooks/guard.py`(44곳), `shellparse.py`, `shellwrites.py`, `discipline.py`(20곳), `format_lint.py`, `inline_patch.py`, `session_context.py`, `usage_report.py`, `verification.py`, `worktree.py`: PowerShell 문법·경로 규칙, `C:/` 경로. Credential Manager 패턴(`Get-StoredCredential`)은 guard의 차단 목록이다.
- 스킬 6개(commit, debug, distill, new-project, recall 등), 에이전트 2개(security-auditor, test-runner), `rules/powershell.md`, `CLAUDE.md`, `tests/run_all.py`, CI(`windows-latest`, pwsh, PSScriptAnalyzer).

## 단계
- [x] 1. 계획 저장, 브랜치 `linux-port`를 작업 트리에 만든다. 기준선: 리눅스에서 `python -I tests/run_all.py`를 그대로 돌려 실패 목록을 기록한다(수정 전).
- [x] 2. 플랫폼 층 `hooks/platform_compat.py`(테스트 먼저): 잠금은 `fcntl.flock`/`msvcrt` 분기, 콘솔 판별은 `os.isatty`, 홈·인터프리터 경로는 `Path.home()`·`sys.executable` 기준. approvals·session_store가 이를 쓴다.
- [x] 3. notify: 리눅스는 `notify-send`가 있으면 쓰고 없으면 조용히 건너뜀(서버라 대개 없음). 판정 로직(`should_toast_on_stop`)은 그대로.
- [x] 4. guard·shellparse·shellwrites: PowerShell 규칙은 남기고(Windows 복귀 대비), bash 쪽 위험 경로를 리눅스 기준으로 추가: `~/dev/secrets`, `~/.claude/.credentials.json`, `secret-tool`/`pass`/`gh auth token` 같은 비밀 읽기를 Credential Manager 패턴의 대응으로 차단. `C:/dev` 하드코딩은 설정값(`CLAUDE_DEV_ROOT`, 기본 `~/dev`)으로.
- [x] 5. discipline·verification·worktree·format_lint 등의 `C:/` 경로와 `powershell` 호출을 플랫폼 분기로 교체. ruff는 `uv tool run ruff`/PATH 순으로 찾는다.
- [x] 6. `settings.json` 생성기: 템플릿 + `tools/render_settings.py --platform linux|windows`로 인터프리터·훅 경로를 채운다. 리눅스 SessionStart 확인은 `sh -c 'test -x ...'`.
- [x] 7. 스킬·에이전트·규칙·글로벌 `CLAUDE.md`: 경로와 도구 설명을 리눅스 기준으로(PowerShell은 "Windows에서만"으로 표시, `rules/powershell.md`는 유지).
- [x] 8. `tests/run_all.py`와 테스트: 플랫폼별 skip이 아닌 분기 테스트로. CI에 `ubuntu-latest` 잡 추가(windows 유지, PSScriptAnalyzer는 windows 잡만).
- [ ] 9. 게이트 통과(리눅스) → `code-reviewer` → 커밋 → push → CI 두 잡 green 확인 → main으로 ff 병합.
- [ ] 10. 활성화: 기존 `/home/csh/.claude`(없음)·`/root/.claude`는 백업 후, claude-home을 활성 위치로(clone 또는 이동, `projects/`의 기억 경로 이름 `C--dev-auto-code` → `-home-csh-dev-auto-code` 매핑 포함). settings.json 렌더 결과 적용, 새 세션에서 SessionStart·guard·discipline이 동작하는지 확인.

## 변경 범위
- /home/csh/dev/_wt/claude-config/hooks/*.py, settings.json, CLAUDE.md, rules/*.md, skills/*/SKILL.md, agents/*.md, tests/*.py, .github/workflows/ci.yml, tools/render_settings.py, docs/plans/2026-12-20-linux-port.md

## 멈춤 조건 / 리스크
- 같은 게이트 2회 실패, 비밀 파일 접근이 필요한 일(사용자에게 넘김), `.credentials.json`은 다시 로그인.
- 활성화 직후 훅 오류로 세션이 막힐 수 있음 → 백업에서 즉시 되돌리는 명령을 먼저 준비.
- 2·3단계(M2, E1)는 이 단계 검증 뒤 각각 계획을 따로 제시한다.
