---
status: done
task: claude-md-gotchas
---

# CLAUDE.md 정리: 이 저장소의 Gotchas를 저장소 전용 파일로 옮김

## 목표
`CLAUDE.md`가 D5 한도(100줄, `tests/test_docs_consistency.py:28`)에 차 있어 학습 루프(§2a)가 Gotchas를 더 적을 수 없다. 이 파일은 `~/.claude/CLAUDE.md`, 즉 모든 프로젝트의 모든 세션이 읽는 전역 규칙이다. 그런데 `## Gotchas`(이 설정 저장소 전용, 5줄·약 1.1KB)는 이 저장소에서 일할 때만 필요하다. 이를 저장소 전용 프로젝트 파일 `.claude/CLAUDE.md`로 옮겨 전역 파일의 자리를 되찾고, 미뤄 둔 교훈 한 줄(2026-12-01 guard 작업)을 그곳에 남긴다.
비목표: D5 한도 상향(검사 약화), 규칙 본문(§0–§9) 압축이나 이동(backlog B.1의 다른 후보), `## Release`와 `## Verification` 이동, Gotchas 내용 수정(그대로 옮김), 병합과 push(다른 세션 작업이 끝난 뒤 `/release-hooks`).

## 변경 범위
- CLAUDE.md
- .claude/CLAUDE.md
- .gitignore
- tests/test_docs_consistency.py
- tests/final_check.py
- docs/plans/2026-12-01-claude-md-gotchas.md
- docs/plans/2026-11-27-format-lint-fix-only.md
- docs/plans/archive/2026-11-27-format-lint-fix-only.md
- docs/plans/2026-11-18-devenv-backlog.md

## 근거 (2026-12-01 조사)
- `CLAUDE.md`는 100줄, 19,051바이트다. `## Gotchas`부터 `## Verification` 앞까지는 11줄·1,896바이트이고, 그중 Gotchas는 헤더 포함 4줄과 빈 줄 하나다.
- 공식 문서(code.claude.com/docs/en/memory)에 따르면:
  - "A project CLAUDE.md can be stored in either `./CLAUDE.md` or `./.claude/CLAUDE.md`."
  - "All discovered files are concatenated into context rather than overriding each other."
  - `@path` import는 컨텍스트를 줄이지 않는다("imported files load with the CLAUDE.md importing them"). 그래서 import 방식은 쓰지 않는다.
- 작업 트리 `C:\dev\_wt\claude-config`에서 세션을 열면 `.claude/CLAUDE.md`가 프로젝트 지침으로 붙는다. 다른 프로젝트의 세션에는 붙지 않는다.
  - live `~/.claude`가 작업 폴더일 때 `~/.claude/.claude/CLAUDE.md`가 프로젝트 파일로 읽히는지는 문서에 없다(미확인). 이 저장소의 개발은 작업 트리에서 하므로 영향은 작다.
- `## Release`는 옮기지 않는다. guard가 실패해 모든 도구 호출이 막힐 때 어느 프로젝트에서든 복구 방법이 필요하고, `hooks/guard.py:2247`의 메시지가 "~/.claude/CLAUDE.md (Release)"를 가리킨다.
- `## Verification`도 옮기지 않는다. `hooks/verification.py:122`의 `find_policy`가 루트 `CLAUDE.md`만 읽는다.
- `.gitignore`는 화이트리스트 방식(`/*` 다음에 `!/...`)이라 `.claude/CLAUDE.md`를 따로 허용해야 한다. 지금 live와 작업 트리 어디에도 `.claude/` 폴더는 없다.
- `tests/final_check.py:234`가 루트 `CLAUDE.md`에 "## Gotchas"가 있는지 확인한다(게이트 밖의 수동 점검).
- 게이트 D10(`docs/plans` 맨 위 계획 10개 이하): 지금 10개라 새 계획을 넣으려면 끝난 계획 하나를 archive로 옮겨야 한다.

## 선택한 접근
- 루트 `CLAUDE.md`에서 `## Gotchas` 절을 빼고, `## Release` 절 끝에 한 줄을 넣는다: "이 저장소의 Gotchas는 `.claude/CLAUDE.md`에 둔다". §2a를 따르는 세션이 루트에 Gotchas를 다시 만들지 않게 하려는 것이다. 순감은 4줄이다.
- `.claude/CLAUDE.md`를 새로 만든다. 첫 줄은 무엇을 위한 파일인지 밝히는 제목이고, 그 아래 `## Gotchas`에 기존 세 줄을 글자 그대로 옮긴 뒤 미뤄 둔 교훈 한 줄을 더한다.
- 테스트로 고정한다:
  - 루트에 `## Gotchas` 제목이 없다.
  - `.claude/CLAUDE.md`에 `## Gotchas`가 있고, 기존 세 줄이 바뀌지 않은 채 들어 있다.
  - `.gitignore`가 `.claude/CLAUDE.md`를 추적 대상으로 둔다(`git check-ignore`로 확인).
- 대안과 버린 이유:
  - (a) 한도를 올린다: 검사를 약화한다.
  - (b) 줄을 합쳐 줄 수만 줄인다: 바이트는 그대로라 한도의 취지(모든 세션의 컨텍스트)에 맞지 않는다.
  - (c) Release까지 옮긴다: 잠김을 복구하는 안내가 다른 프로젝트 세션에서 사라지고, guard 메시지도 바꿔야 한다(위험 경로).

## 단계
- [x] 1. 끝난 계획 `2026-11-27-format-lint-fix-only.md`를 archive로 옮긴다(D10).
  - 검증: `python -I tests/test_docs_consistency.py` → FAILURES: 0
- [x] 2. 테스트 먼저: `test_docs_consistency.py`에 위 세 검사를 추가하고, 지금 실패하는지 확인한다.
- [x] 3. 옮긴다.
  - `.claude/CLAUDE.md`를 새로 만든다(옮긴 세 줄 + 새 교훈 한 줄).
  - `CLAUDE.md`에서 Gotchas 절을 빼고, Release 절에 안내 한 줄을 넣는다.
  - `.gitignore`에 `!/.claude/`, `/.claude/*`, `!/.claude/CLAUDE.md`를 넣는다.
  - `final_check.py`의 "## Gotchas" 확인을 `.claude/CLAUDE.md` 대상으로 바꾼다.
  - backlog B.1에 진행 한 줄을 남긴다.
  - 검증: `python -I tests/test_docs_consistency.py` → FAILURES: 0(D5 포함). `git status`에 `.claude/CLAUDE.md`가 추적 후보로 보인다.
- [x] 4. 전체 게이트, `code-reviewer` 리뷰, 커밋.
  - 검증: `python -I tests/run_all.py` → GATE PASSED
- [x] 5. 진행 기록을 남기고 계획을 닫는다. Gotchas는 이번에 옮긴 파일에 이미 더했으므로 따로 없다.

## 리스크와 대응
- **live에서 이 파일이 읽히는지 미확인:** live `~/.claude`를 작업 폴더로 연 세션에서 `~/.claude/.claude/CLAUDE.md`가 로드되는지는 문서에 없다. 이 저장소의 개발은 작업 트리에서 하므로 그쪽에서 확인한다.
  - 사용자 확인 항목(validate): 병합 뒤 작업 트리에서 새 세션을 열고 `/context all`의 "Memory files"에 `.claude/CLAUDE.md`가 있는지 본다.
- **D5 여유가 4줄뿐이다:** 규칙 본문의 다른 정리는 backlog B.1에 남긴다.
- **롤백:** 커밋을 하나 되돌리면 된다(데이터 변경 없음).

## 영향 범위
- **병합 뒤 모든 세션의 전역 규칙:** 약 1.1KB가 줄고, Release 절에 안내 한 줄이 늘어난다.
- **이 저장소의 세션:** `.claude/CLAUDE.md`가 함께 붙는다.

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-12-01 단계 1: `2026-11-27-format-lint-fix-only.md`를 archive로 옮김. 계획대로.
- 2026-12-01 단계 2: D5에 세 검사를 추가하고 실패를 확인함(3건). 편차: "기존 세 줄이 바뀌지 않음"은 테스트에 세 줄 전문을 복제하지 않고, 각 교훈의 특징 문구로 고정했다. 글자 그대로인지는 단계 3에서 `cmp`로 한 번 확인했다(VERBATIM).
- 2026-12-01 단계 3: `.claude/CLAUDE.md` 생성(세 줄 그대로 + 2026-12-01 guard 교훈 한 줄), 루트에서 Gotchas 절 제거와 Release 절 안내 한 줄 추가(100 → 96줄), `.gitignore` 허용 목록, `final_check.py`, backlog B.1 한 줄. 편차: 기존 검사 D4가 import 정렬 Gotcha 문구를 루트에서 찾고 있어, 읽는 대상을 `.claude/CLAUDE.md`로 옮겼다(검사 내용은 그대로).
- 2026-12-01 단계 4: code-reviewer 판정 ship. low 지적 1건 반영: `git check-ignore`에 `--no-index`를 붙였다(없으면 커밋 뒤 추적 파일은 늘 "무시 안 됨"으로 나옴; 임시 저장소에서 index 1 / no-index 0으로 확인). 재리뷰 추가 지적 없음. 전체 게이트 통과(2869 checks). 범위 밖으로 남김: 테스트 주석 3곳의 "(CLAUDE.md Gotchas)" 표기(`tests/bench_hooks.py:49`, `tests/test_ci_classify.py:39`, `tests/test_session_context.py:13`). 프로젝트 CLAUDE.md를 가리키는 말이라 틀리지는 않지만 이제 정확한 위치는 `.claude/CLAUDE.md`다. 커밋 71e4473.
- 2026-12-01 단계 5: 따로 더할 Gotchas는 없다(교훈 한 줄은 단계 3에서 새 파일에 넣음). 병합과 push는 비목표로 남긴다. 병합 뒤 확인할 것(validate, 미확인): 작업 트리에서 새 세션을 열고 `/context all`의 Memory files에 `.claude/CLAUDE.md`가 있는지 본다.
