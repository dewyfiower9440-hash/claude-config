---
status: done
task: mcp-skills-review
---

# MCP·스킬 점검: GitHub MCP 전역 제거, 문서 대조 결과 기록

## 목표
`C:\dev\auto\working\claude_mcp_skills.md`(MCP 10종, 스킬 10종, 운용 원칙)를 이 환경의 실제 사용량과 대조한 결과를 반영한다. 사용자 결정(2026-12-01)에 따라 쓰지 않는 GitHub MCP를 전역에서 빼고, 대조 결과와 미사용 스킬을 `skills/SKILLS.md`에 근거로 남긴다.
비목표: Playwright 이동(사용자 결정: 전역 유지), 새 스킬이나 MCP 설치, 미사용 자체 스킬 삭제, claude.ai 연결 앱(Chrome 확장·Gmail·Drive 등) 설정(계정 쪽이라 사용자가 직접), `C:\dev\tools\github-mcp-server` 삭제(다시 붙일 수 있게 남김), `~/.claude`로 병합과 push(다른 세션 작업이 끝난 뒤 `/release-hooks`).

## 변경 범위
- settings.json
- tests/mcp_inventory.py
- tests/mcp_tools.json
- tests/test_mcp_permissions.py
- tests/final_check.py
- docs/guides/working-in-a-new-session.md
- skills/SKILLS.md
- docs/plans/2026-12-01-mcp-skills-review.md
- docs/plans/2026-11-25-rule-and-state-ttl.md
- docs/plans/archive/2026-11-25-rule-and-state-ttl.md

## 데이터 변경 범위
- `C:\Users\user\.claude.json`의 `mcpServers.github` 항목 하나(`claude mcp remove github -s user`). 지금 값은 `{"type":"stdio","command":"C:\\dev\\tools\\github-mcp-server\\github-mcp.cmd","args":[],"env":{}}`이다(비밀 값 없음). 되돌리기: `claude mcp add-json github '<그 JSON>' -s user`.

## 근거 (2026-12-01 조사)
- 사용량(`python -I hooks/usage_report.py calls --since 2026-11-01`, 세션 52개):
  - MCP: playwright 105, context7 25, 내장 브라우저(Claude_Browser) 22, **github 1**(`get_me`). 같은 기간 `gh` CLI는 `gh run` 547, `gh api` 28, `gh repo` 25, `gh pr` 18.
  - 스킬: commit 23, implement 9, plan 8, release-hooks 3, debug 1, new-project 1. deep-review, predeploy, refactor, watch-job, distill, recall은 0. 에이전트 result-verifier도 0.
- GitHub MCP는 `~/.claude.json`의 user 범위에 있다. `settings.json`에는 그 서버의 ask 규칙 18개와 deny 규칙 1개(`delete_repository`)가 있다. 도구 기록 `tests/mcp_tools.json`(github 48, playwright 26)과 `test_mcp_permissions.py` M6가 두 서버를 고정한다. `final_check.py`(게이트 밖, 수동 환경 점검)는 `claude mcp list`에서 github의 Connected와 `smoke_gh_mcp.py`를 확인한다.
- 문서 대조:
  - MCP: GitHub(제거 대상), Context7·Playwright(유지), Chrome DevTools(브라우저 3종 중복: 계정 쪽 Chrome 확장은 0회), Serena(`pyright-lsp`·LSP 도구와 겹침), DB(`tools/db-mcp`가 이미 프로젝트 단위), Supabase·Sentry·검색·클라우드(해당 스택 없음).
  - 스킬: Superpowers·TDD·디버깅은 `/plan`·`/implement`·`/debug`와 훅, Handoff는 `handoff.py`·`/distill`, 보안은 `security-auditor`가 맡는다. Vercel React는 해당 없음. Caveman은 보고 형식 규칙과 겹친다. Frontend Design·Webapp Testing은 dashboard 후보로만 둔다.

## 선택한 접근
- 서버 등록은 공식 CLI(`claude mcp remove`)로 뺀다. `~/.claude.json`을 직접 고치지 않는다.
- `settings.json`에서는 GitHub의 ask 규칙 18개를 지운다. 등록 안 된 서버의 규칙은 쓸모가 없고, 다시 붙여도 MCP 도구는 규칙이 없으면 기본으로 확인을 묻는다.
- deny 규칙 `mcp__github__delete_repository` 하나는 남긴다. 다시 붙였을 때의 안전망이고, `problems()`는 deny가 어떤 이름이든 허용한다(`mcp_inventory.py`).
- 도구 기록과 테스트는 playwright만 남기도록 바꾼다. `mcp_inventory.py`의 `SERVERS`에서 github을 뺀다. `smoke_gh_mcp.py`는 다시 붙일 때 쓰도록 남기되, `final_check.py`에서는 부르지 않는다.
- 게이트 D10(`docs/plans` 맨 위 계획 10개 이하) 때문에, 끝난 계획 하나를 `archive/`로 옮긴다.

## 단계
- [x] 1. 끝난 계획 `2026-11-25-rule-and-state-ttl.md`를 `docs/plans/archive/`로 옮긴다(D10).
  - 파일: docs/plans/2026-11-25-rule-and-state-ttl.md → archive
  - 검증: `python -I tests/test_docs_consistency.py` → FAILURES: 0
- [x] 2. GitHub MCP를 기록·테스트·권한 규칙에서 뺀다.
  - 파일: tests/test_mcp_permissions.py, tests/mcp_inventory.py, tests/mcp_tools.json, settings.json
  - 테스트 먼저: M6의 기대를 `["playwright"]`, `{"playwright": 26}`로 바꾸고 실패를 확인한다. "settings에 `mcp__github__` ask/allow 규칙이 없고 deny `delete_repository`는 남는다"는 검사를 추가한다.
  - 구현:
    - `mcp_tools.json`에서 github 항목을 지운다(playwright 항목은 그대로).
    - `mcp_inventory.py`의 `SERVERS`에서 github을 뺀다.
    - `settings.json`에서 ask 규칙 18개를 지운다.
  - 검증: `python -I tests/test_mcp_permissions.py` → FAILURES: 0
- [x] 3. 수동 환경 점검과 안내 문서를 맞춘다.
  - 파일: tests/final_check.py, docs/guides/working-in-a-new-session.md
  - `final_check.py`: MCP 목록 검사를 context7·playwright로 바꾸고, GitHub MCP 두 검사(`get_me`, 서버 쪽 제외 도구)와 github ask 기대를 뺀다.
  - 안내 문서: 20행과 74행을 "GitHub 조회는 `gh` CLI"로 바꾼다.
  - 검증: `ruff check`, `python -I tests/test_docs_consistency.py` → FAILURES: 0
- [x] 4. `skills/SKILLS.md`에 문서 대조 결과와 미사용 스킬·에이전트를 사용량 근거와 함께 기록한다.
  - 짧게 한 절로 쓴다: 도입하지 않은 항목과 이유, 미사용 목록, 다음 정리 때 볼 것.
  - 검증: `python -I tests/test_docs_consistency.py` → FAILURES: 0
- [x] 5. 전체 게이트, `code-reviewer` 리뷰, 커밋.
  - 권한 변경이므로 `security-auditor`도 함께 돌린다.
  - 검증: `python -I tests/run_all.py` → GATE PASSED
- [x] 6. user 범위에서 GitHub MCP 등록을 뺀다(데이터 변경 범위).
  - 실행: `claude mcp remove github -s user`
  - 검증: `claude mcp list`에 github이 없고, context7·playwright는 Connected
  - 영향: 실행 뒤 새로 여는 세션부터 GitHub MCP 도구가 없다(지금 열린 세션은 시작할 때 이미 붙어 있음).
- [x] 7. 진행 기록과 Gotchas(검증된 교훈이 있고 D5 한도 안일 때만)를 남기고 계획을 닫는다.

## 리스크와 대응
- **live 설정과 어긋나는 기간:** live `settings.json`은 병합 전까지 GitHub ask 규칙을 그대로 갖는다. 서버가 없으니 그 규칙은 아무 일도 하지 않는다(무해).
- **GitHub MCP가 다시 필요할 때:** 데이터 변경 범위의 되돌리기 명령으로 다시 붙인다. `tools/github-mcp-server`와 `smoke_gh_mcp.py`는 남아 있다. 도구 기록은 `tests/mcp_inventory.py`로 다시 만든다(`tools/CLAUDE.md`에 절차가 있다).
- **`final_check.py`는 게이트 밖이라 CI가 보지 않는다:** 6단계 뒤 직접 한 번 돌려 MCP 줄을 확인한다(전체 실행이 아니라 그 검사만).

## 영향 범위
- **권한:** GitHub MCP ask 규칙이 빠진다. deny 규칙은 유지한다.
- **MCP 구성:** 새 세션부터 user 범위 MCP는 context7·playwright 두 개다.
- **문서:** 안내서 두 줄과 `SKILLS.md`의 한 절.

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-12-01 단계 1: `2026-11-25-rule-and-state-ttl.md`를 archive로 옮김. 계획대로.
- 2026-12-01 단계 2: M6 기대를 playwright만으로, 새 검사 M9(github allow/ask 없음, deny 유지; code-reviewer 지적으로 M8 → M9로 바꿈, M8은 다른 검사 묶음이 씀). `mcp_tools.json`에서 github 제거(playwright 항목 바이트 동일), `SERVERS`에서 제거, ask 18개 제거. 편차: security-auditor(PASS WITH FIXES)의 권고와 사용자 결정(2026-12-01)에 따라 deny에 서버 전체 `mcp__github`를 더했다(계획은 `delete_repository` 하나만 남기는 것이었음). github이라는 이름으로 서버가 다시 붙어도 쓰기 도구가 확인 없이 열리지 않게 하려는 것이다. `final_check.py`도 그 deny를 확인한다. 감사의 MEDIUM(반영 순서)은 단계 6(등록 제거)을 병합보다 먼저 하는 이 계획의 순서로 충족된다.
- 2026-12-01 단계 3: `final_check.py` MCP 목록을 context7·playwright로 바꾸고, github 등록이 남아 있으면 WARN. 안내서 두 줄을 `gh` CLI로 바꿈. 계획대로.
- 2026-12-01 단계 4: `SKILLS.md`에 문서 대조 절을 추가함. 계획대로.
- 2026-12-01 단계 5: 전체 게이트 통과(2866 checks). code-reviewer 판정 ship(지적 M8 → M9 반영). security-auditor는 PASS WITH FIXES였고, 서버 전체 deny를 반영한 뒤 재확인에서 PASS. code-reviewer 재리뷰의 low 지적(`mcp_inventory.py` 복원 안내에 deny 해제가 빠짐)도 고쳤다. 공식 문서 확인(claude-code-guide; code.claude.com/docs/en/permissions, /permission-modes): `mcp__<server>`는 그 서버의 모든 도구에 일치하고, deny는 `bypassPermissions`를 포함한 모든 모드에서 먼저 적용된다. 규칙 없는 MCP 도구의 기본 동작은 문서에 명시되어 있지 않다(미확인; 서버 전체 deny가 있어 이번 변경에는 영향 없음). 전체 게이트 통과(2866 checks). 커밋 4a19378.
- 2026-12-01 단계 6: `claude mcp remove github -s user` → "Removed MCP server github from user config"(rc 0). `claude mcp list`: context7·playwright Connected, github 없음.
- 2026-12-01 단계 7: Gotchas 추가 없음. 새로 검증된 일반 교훈이 없고, `CLAUDE.md`가 D5 한도(100줄)에 차 있다. 병합(`/release-hooks`)과 push는 비목표로 남김. 병합할 때는 등록 제거가 이미 끝났으므로 반영 순서 위험은 없다.
