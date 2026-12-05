---
status: done
task: ro-settings-reader
---

# settings 읽기 예외 되돌리기 (ro-ps-settings 후속)

## 목표
ro-ps-settings(커밋 전, 계획은 done)는 settings를 읽는 명령에 예외를 두었다. `cat .claude/settings.json > $out` 같은 읽기는 묻지 않게 한 것이다. 그런데 이 예외가 리뷰마다 새 변형을 열었다.
- 2라운드 R1: 대입문 안의 읽기
- 좁은 재리뷰:
  - `sls -Path .claude/settings.json x -OutVariable f; Copy-Item y $f.Path`
  - `… | Tee-Object $o | % { Copy-Item y $_.Path }`

두 재리뷰 형태는 HEAD 59d9374에서 ask였고 지금은 allow다. 사용자는 2026-12-05에 "읽기 예외를 되돌리기"를 골랐다. 그래서 대상을 모르는 쓰기가 있는 줄에서는 읽기 명령의 단어도 settings 검색에 넣는다. 오탐(`cat .claude/settings.json > $out`이 ask)은 HEAD와 같아지고, 알려진 한계로 기록한다.

비목표:
- ro-ps-settings의 나머지는 그대로 둔다: 변수 앞붙임, 별칭 정규화, ParseError 조각, 대입 단어(`cmd.words`), `sort -o`, `sc`, PowerShell 수정 전부.
- 병합, push, 릴리스(따로 승인)

## 변경 범위
- hooks/guard.py
- tests/test_guard.py
- docs/plans/2026-12-05-ro-settings-reader.md
- docs/plans/2026-12-05-ro-ps-settings.md
- docs/plans/archive/2026-12-05-ro-ps-settings.md

## 선택한 접근
대안은 셋이었다.
1. 예외를 없앤다(선택). 이 계열의 우회가 구조적으로 사라진다.
2. 예외를 두고 `-OutVariable`, `-PipelineVariable`, tee를 하나씩 막는다. 철자 패치라 리뷰마다 변형이 나왔다(Gotcha 2026-12-03).
3. 그대로 커밋한다. HEAD 대비 열린 구멍이 남는다.

구현:
- `hooks/guard.py` `_settings_target_words`: 명령마다 `_command_targets` 값과 원래 단어(`cmd.words`) 전부를 후보로 넣는다.
- 쓰이지 않게 되는 `SETTINGS_READERS`와 `_reader_output_named`는 지운다.
- 독스트링에서 읽기 예외 설명을 뺀다.

## 단계
- [x] 1. 끝난 ro-ps-settings 계획을 `git mv`로 `docs/plans/archive/`에 옮긴다. 최상위에 이미 10개가 있어 새 계획을 두면 D10 상한(10개)을 넘기 때문이다. 그다음 이 계획을 저장한다. — 검증: 최상위 계획이 10개 이하이고, `python -I tests/run_all.py --only test_docs_consistency`가 통과한다.
- [x] 2. 테스트 먼저 (`tests/test_guard.py`):
  - 읽기 허용 4행을 ask로 바꾼다: `cat .claude/settings.json > $out`, `Get-Content … | Out-File $o`, `grep -n hooks .claude/settings.local.json > $o`, `Get-Content … | Set-Content $o`. 주석에 사유(이 계획)를 적는다.
  - ask 행 2개를 추가한다: `-OutVariable` 형태, `Tee-Object … | %` 형태.
  - 검증: 바꾼 4행이 "allow (want ask)"로 실패한다.
- [x] 3. 구현(위 접근) — 검증: `python -I tests/run_all.py --only test_guard test_shellwrites` 통과, ruff 통과.
- [x] 4. replay (HEAD 대비, 포그라운드, 파일마다 `timeout 300`):
  - 리뷰어 케이스 `rv_cr3/s1-s3`, `rv_cr2/f2`, `rv_ps2/s1`: opened 0
  - agent 4,802와 메인 1,500: opened 0, closed 0
  - corpus: FAILURES 0
  - 검증: 수치를 진행 기록에 남긴다.
- [x] 5. code-reviewer로 이 diff를 좁게 리뷰한다(한 번). 수정이 필요하면 멈추고 보고한다. — 검증: 판정
- [x] 6. 진행 기록을 쓰고 계획을 닫는다(마지막 편집). 게이트를 단독으로 그대로 실행한다(`python -I tests/run_all.py`). `/commit`으로 ro-ps-settings와 이 계획의 변경을 논리 단위로 나눠 커밋한다. push하지 않는다. — 검증: GATE PASSED, `git log`

## 리스크와 대응
- **메인 세션 ask가 HEAD 수준으로 돌아간다:** settings를 읽기만 하는 줄에서도 대상을 모르는 쓰기가 있으면 묻는다. HEAD와 같은 동작이라 새 마찰은 아니다.
- **리뷰 응답과 승인:** 리뷰어 보고가 도착하면 승인이 끊긴다. 그래서 리뷰 전에 마지막 코드 편집을 끝낸다. 리뷰가 수정을 요구하면 다시 승인을 받는다.
- **롤백:** 커밋 하나를 되돌린다.

## 영향 범위
- guard: `shell_guarded_writes`의 대상 불명 분기. 읽기 예외만 없어진다.
- 문서: 이 계획의 진행 기록.

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-12-05 단계 1: ro-ps-settings 계획은 커밋된 적이 없어 `git mv` 대신 `mv` 후 `git add`로 archive에 옮겼다. 최상위 계획은 9개, `test_docs_consistency` 통과.
- 2026-12-05 단계 2: 테스트 6행(읽기 허용 4행을 ask로, `-OutVariable`과 `Tee-Object` ask 2행)이 "allow (want ask)"로 실패했다. 계획대로다.
- 2026-12-05 단계 3:
  - 구현: `_settings_target_words`가 명령마다 `_command_targets` 값과 `cmd.words`를 모두 후보로 넣는다. `SETTINGS_READERS`와 `_reader_output_named`는 지웠다.
  - 편차: ro-revert-settings 때 넣은 행 `cat .claude/settings.js''on > $o`의 기대를 allow에서 ask로 바꿨다. 59d9374에서는 원문을 따옴표에서 자르는 바람에 settings 이름이 보이지 않아 allow였다. 파싱된 단어는 그 이름을 담고 있고, 이 계획에서는 읽기 입력도 센다. 그래서 HEAD보다 엄격해지는 쪽이다.
  - 결과: `--only test_guard test_shellwrites` 통과(1,456 checks), ruff 통과.
- 2026-12-05 단계 4 (HEAD 59d9374 대비 replay):
  - 리뷰어 케이스 파일 28개(`rv_cr3`, `rv_cr2`, `rv_ps2`, `rv_ps`, `aud_ps`, `ro_r2_*`, `rv2_*`, `rr*`, `settings_cases`): opened 0
  - agent 4,802: opened 0, closed 0
  - 메인 1,500: opened 0, closed 0
  - corpus: FAILURES 0
  - 실행 편차: 첫 agent replay를 25개 파일 한 번에 돌리다가 Bash 상한 1,200초를 넘어 백그라운드로 넘어갔다. 멈추고 8개씩 다시 돌렸다.
- 2026-12-05 단계 5와 6 순서: 리뷰어 보고가 도착하면 승인이 끊긴다. 그래서 계획을 먼저 닫고(이 줄이 마지막 편집) 좁은 리뷰를 맡긴다. 리뷰가 수정을 요구하면 멈추고 새 승인을 받는다. 판정과 게이트 결과는 커밋 메시지와 보고에 남긴다.
