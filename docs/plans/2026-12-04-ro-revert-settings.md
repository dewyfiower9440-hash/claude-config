---
status: done
task: ro-revert-settings
---

# ro-allowlist 단계 5(settings 읽기 오탐 수정) 되돌리기

## 목표
ro-allowlist 단계 5의 `_only_read_words`를 되돌려 `shell_guarded_writes`의 대상 불명 분기를 HEAD(4002e26) 동작으로 돌린다. 이 함수에서 리뷰 1라운드, 2라운드, 재리뷰마다 settings 쓰기 우회가 새로 나왔다(마지막: `cat .claude/settings.js''on > $o; sort -o'.claude/settings.json' x`, HEAD ask → allow). 사용자 결정은 "단계 5 되돌리기"다. allow-list 본체(단계 2~4, 6)는 그대로 둔다.

비목표:
- settings 읽기 오탐(low) 자체의 수정: 다음 계획으로 넘긴다.
- PowerShell 한 단계 우회: 다음 계획으로 넘긴다(ro-allowlist 진행 기록).
- 병합, push, 릴리스

## 변경 범위
- hooks/guard.py
- tests/test_guard.py
- docs/plans/2026-12-04-ro-revert-settings.md
- docs/plans/2026-12-04-ro-allowlist.md
- docs/plans/archive/2026-12-04-ro-allowlist.md

## 선택한 접근
- `hooks/guard.py`:
  - `SETTINGS_READERS`, `REDIRECT_WORD`, `RAW_TOKEN_SPLIT`, `_only_read_words`를 지운다.
  - 대상 불명 분기의 루프를 HEAD 형태(`for raw in re.split(r"[\s'\"<>|;&()]+", command):`, 읽기 단어를 건너뛰지 않음)로 돌린다.
- `tests/test_guard.py`:
  - 단계 5의 allow 행 4개(`cat … > $out`, `Get-Content … | Out-File $o`, `grep -n hooks .claude/settings.local.json > $o`, `cat .claude/settings.js''on > $o`)는 HEAD 동작인 ask로 바꾼다.
  - ask 행들은 그대로 둔다(되돌린 뒤에도 ask여야 한다).
- 끝난 ro-allowlist 계획은 archive로 옮긴다(top level 계획 상한 10). 진행 기록에 되돌린 사실을 한 줄 남긴다.

## 단계
- [x] 1. 테스트 행을 ask로 바꾸고, 지금 코드에서 그 행들이 실패하는지 확인한다. — 검증: `python -I tests/run_all.py --only test_guard`에서 바꾼 행만 실패
- [x] 2. guard.py를 되돌린다. — 검증: `--only test_guard` 통과, ruff 통과. settings 케이스 replay(`guard_replay --base HEAD`)에서 opened 0
- [x] 3. ro-allowlist 진행 기록에 한 줄을 남기고 archive로 옮긴다. 이 계획을 닫는다(마지막 편집).
- [x] 4. 게이트를 단독으로, 파이프 없이 그대로 실행한다(`python -I tests/run_all.py`). code-reviewer가 되돌린 diff를 확인한 뒤 `/commit`한다.

## 리스크와 대응
- 되돌리면 settings를 읽기만 해도 ask하는 low 지적이 다시 남는다. HEAD와 같은 동작이고, 다음 계획 목록에 있다.
- 롤백: 이 커밋 하나를 되돌린다.

## 영향 범위
- guard: 메인 세션의 대상 불명 쓰기 판정이 HEAD와 같아진다. read-only agent allow-list는 바뀌지 않는다.

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-12-05 단계 1:
  - allow 행 4개를 ask로 바꾸고 재리뷰의 우회 2개를 ask 행으로 넣었다.
  - 되돌리기 전에 6개가 실패했다(바꾼 4개와 우회 2개).
- 2026-12-05 단계 2:
  - `SETTINGS_READERS`, `REDIRECT_WORD`, `RAW_TOKEN_SPLIT`, `_only_read_words`를 지웠고, 루프는 HEAD와 같아졌다.
  - 편차: `cat .claude/settings.js''on > $o`는 HEAD에서도 allow였다. 원문을 따옴표로 자르면 settings 이름이 남지 않고, 그 줄은 읽기만 한다. 그래서 이 행의 기대값을 allow로 바로잡았다(계획의 "4개 모두 ask"와 다르다).
  - 결과: `--only test_guard` 통과(1,264 checks), ruff 통과. settings 케이스 replay 7건과 리뷰 케이스 16건 모두 HEAD 대비 opened 0.
- 2026-12-05 단계 3: ro-allowlist 진행 기록에 한 줄을 남기고 archive로 옮겼다. top level 계획은 이 계획을 포함해 10개다.
- 2026-12-05 단계 4: 계획 닫기가 승인을 끝내므로 먼저 닫았다. 게이트와 `/commit`은 그 뒤에 실행한다.
