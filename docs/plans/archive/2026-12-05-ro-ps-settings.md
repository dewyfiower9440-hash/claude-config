---
status: done
task: ro-ps-settings
---

# 읽기 전용 agent의 PowerShell 우회와 settings 쓰기 판정 두 건

## 목표
ro-allowlist 리뷰 2라운드와 재리뷰가 남긴 구멍을 닫는다(모두 4002e26에도 있던 것, `docs/plans/archive/2026-12-04-ro-allowlist.md` 진행 기록).
1. 읽기 전용 agent의 PowerShell 한 단계 우회 4종:
   - 따옴표 멤버 호출: `.'Delete'()`, `.ForEach('Delete')`
   - ForEach-Object 멤버 형식: `% 'Delete'`, `-Mem Delete`, `-InputObject … -MemberName Delete`, 백틱 `% De`lete`, `% Pause`, `% CloseMainWindow`
   - `New-Object -ArgumentList Math -TypeName IO.StreamWriter`(첫 위치 단어를 타입으로 읽음)
   - FileInfo `.Replace(a, $null)`(`replace`가 읽기 메서드 목록에 있음)
2. settings 두 건(메인 세션과 agent 공통, `shell_guarded_writes`):
   - 오탐: `cat .claude/settings.json > $out`처럼 settings를 읽기만 해도 ask.
   - 누락: 변수가 앞에 붙은 쓰기 대상(`cat e > $o.claude/settings.json`, `cp e $d/.claude/settings.json`)은 allow. `sort -o.claude/settings.json x`도 allow(shellwrites가 `sort -o`를 쓰기로 보지 않음).

비목표:
- 그 밖의 도구별 구멍: git `-c`, awk `system()`, `uv run`/`npx` 대상, `rg --pre`, `fd -x`, `find -fprint`, uniq/xxd 둘째 피연산자, `tree -o`, 파이프 입력 쓰기, 속성 대입, 인터프리터의 파일 쓰기
- PowerShell AST(`[Parser]::ParseInput`) 도입(훅 지연이 커진다. 이번은 shellparse 단어 기반)
- 병합, push, 릴리스(따로 승인)

## 변경 범위
- hooks/guard.py
- hooks/shellwrites.py
- tests/test_guard.py
- tests/test_shellwrites.py
- agents/security-auditor.md
- .claude/CLAUDE.md
- docs/plans/2026-12-05-ro-ps-settings.md
- docs/plans/2026-12-04-ro-revert-settings.md
- docs/plans/archive/2026-12-04-ro-revert-settings.md

## 근거 (2026-12-05 조사)
- shellparse는 PowerShell 단어에서 따옴표와 백틱을 벗긴다:
  - `% 'Delete'` → `('%', ['Delete'])`
  - `% De`lete` → `('%', ['Delete'])`
  - `ForEach-Object -InputObject (Get-Item a) -MemberName Delete` → `('foreach-object', ['-InputObject', '-MemberName', 'Delete'])`
  - `(Get-Item a).'Delete'()` → 프로그램 `.delete`
- `ps_expression_refused`(guard.py:944)는 원문에서 문자열을 `''`로 지운 뒤 정규식으로 본다. 그래서 따옴표 멤버 이름이 사라진다. `% Member` 판정은 거부 목록 `PS_MEMBER_WRITES`(937)라 `Pause`, `CloseMainWindow`가 빠진다.
- new-object 규칙(guard.py:2788): `next(a for a in rest if not a.startswith("-"))`가 `-ArgumentList`의 값을 타입으로 읽는다.
- `shell_guarded_writes`(guard.py:3616) 대상 불명 분기:
  - 원문을 따옴표로 잘라 단어를 `as_path`에 넣는다.
  - `$`가 든 단어는 버린다. 그래서 `$o.claude/settings.json`을 놓친다.
  - 읽기 인자도 후보로 본다. 그래서 `cat .claude/settings.json > $out`이 ask다.
- 파싱 결과(probe): `cat e > $o.claude/settings.json` → `_command_targets` = `['$o.claude/settings.json']`. `sort -o…`는 `_command_targets`가 비어 있다(shellwrites에 sort가 없음).
- 지난 계획의 교훈: 원문 토큰과 파싱 단어의 개수를 맞추는 방식은 리뷰마다 새 우회가 나왔다(ro-revert-settings). 이번에는 원문 토큰을 쓰지 않고 파싱 단어만 쓴다.

## 선택한 접근
### settings (shell_guarded_writes 대상 불명 분기)
- `SETTINGS_TEXT` 정규식을 만든다: `\.claude[\\/]+settings(?:\.local)?\.json`(대소문자 무시). 끝의 Windows 별칭(`.`, 공백, `::$DATA`)도 잡는다. 판정은 같음 비교가 아니라 검색이다. 그래서 `$o.claude/settings.json`, `-o.claude/settings.json` 같은 앞붙임도 걸린다.
- 후보 단어(모두 shellparse가 따옴표를 벗긴 단어):
  - 모든 명령의 `_command_targets` 값(해석 불가 대상 포함)
  - 엄격한 읽기 프로그램(`cat`, `head`, `tail`, `grep`, `egrep`, `fgrep`, `get-content`, `gc`, `type`, `select-string`, `sls`, `wc`, `jq`)이 아닌 명령의 모든 단어(프로그램 이름 포함)
  - 읽기 프로그램 명령에서 `>`가 든 첫 단어와 그 뒤 단어 전부
- 대상 불명 분기에서 후보 단어가 `SETTINGS_TEXT`에 걸리면 ask한다. 파싱 실패(ParseError)면 따옴표를 지운 원문 전체를 검색한다(지금보다 보수적).
- `shellwrites`가 `sort -o FILE`, `-oFILE`, `--output=FILE`, `--output FILE`을 쓰기 대상으로 본다. 그러면 `sort -o.claude/settings.json x`가 대상이 보이는 쓰기가 되어 기존 규칙으로 ask한다. agent의 `sort -o`도 temp 밖이면 거부된다.

### PowerShell (읽기 전용 agent)
- ForEach-Object(`%`, `foreach-object`, 파이프 뒤 `foreach`)는 파싱 단어로 판정한다.
  - 스크립트블록(`{`)과 매개변수 이름(`-…`)이 아닌 단어, 그리고 `-m…`/`-me…`/`-membername`(`:` 붙인 형식 포함)의 값을 모두 멤버 이름 후보로 본다.
  - 후보는 허용 목록 `PS_READ_MEMBERS`에 있어야 한다. 목록은 `PS_READ_METHOD`에 읽기 속성 이름(Name, FullName, Length, Count 등, 단계 2에서 agent 호출로 측정)을 더한 것이다.
  - 거부 목록 `PS_MEMBER_WRITES`는 지운다.
- 따옴표 멤버 호출: 문자열을 지우기 전에 원문에서 `\.\s*(?:'[^']*'|"[^"]*")\s*\(`를 거부한다. `.ForEach('x')`/`.Where('x')`의 문자열 첫 인자는 그 이름을 `PS_READ_MEMBERS`로 판정한다.
- New-Object 매개변수를 PowerShell 규칙대로 읽는다.
  - `-t…`(TypeName 접두): 값이 타입이다.
  - `-a…`(ArgumentList), `-p…`(Property): 값을 건너뛴다.
  - `-c…`(ComObject): 거부한다.
  - 그 밖의 `-` 단어: 거부한다.
  - TypeName이 없으면 첫 위치 단어가 타입이다. 타입이 없으면 거부한다.
- `.Replace(`: `PS_READ_METHOD`에서 `replace`를 뺀다. 받는 쪽이 문자열 리터럴(`'a'.Replace(`)일 때만 허용한다. 변수의 `.Replace(`는 거부하고 `-replace` 연산자를 쓰게 한다. 단계 2 측정에서 마찰이 크면 진행 기록에 남기고 다시 묻는다.

### 문서
- `agents/security-auditor.md`의 "known gaps" 줄이 가리키는 `docs/plans/2026-12-04-ro-allowlist.md`는 archive로 옮겨졌다. 새 위치로 고친다.

## 단계
- [x] 1. 계획 저장. 끝난 ro-revert-settings를 archive로 옮긴다(top level 상한 10). security-auditor 정의의 경로를 고친다. — 검증: `python -I tests/run_all.py --only test_docs_consistency` 통과
- [x] 2. 측정: agent 호출 4,802개(scratchpad `agall_*`)에서 `%`/ForEach-Object 멤버 이름, `.Replace(` 사용, New-Object 형태를 센다. `PS_READ_MEMBERS` 속성 목록을 정한다. 결정은 진행 기록에 표로 남긴다. — 검증: 측정 스크립트 출력
- [x] 3. 테스트 먼저:
  - `test_guard.py`, agent=code-reviewer:
    - 거부: 위 PowerShell 우회 전부(리뷰 2라운드 보고서와 감사 보고서의 줄)
    - 허용: `% Name`, `% { $_.Name }`, `'a-b'.Replace('-','_')`, `$s -replace 'a','b'`, `New-Object System.Text.UTF8Encoding($false)`, `New-Object -TypeName Text.StringBuilder -ArgumentList 'x'`
  - `test_guard.py`, 메인 세션:
    - ask: `cat e > $o.claude/settings.json`, `cat e > "$o".claude/settings.js''on`, `cp e $d/.claude/settings.json`, `sort -o.claude/settings.json x`, `cat .claude/settings.js''on > $o; sort -o'.claude/settings.json' x`, `::$DATA` 행들, 리뷰 1·2라운드의 기존 ask 행 전부
    - allow: `cat .claude/settings.json > $out`, `Get-Content .claude/settings.json | Out-File $o`, `grep -n hooks .claude/settings.local.json > $o`
  - `test_shellwrites.py`: `sort -o f`, `-of`, `--output=f`, `--output f` → 대상 f
  - 검증: 새 행이 먼저 실패하고, 실패 사유가 맞다.
- [x] 4. 구현(위 접근). — 검증: `--only test_guard test_shellwrites` 통과, ruff 통과
- [x] 5. replay(HEAD 대비, 포그라운드, 파일 8개씩 `timeout 300`, 다른 작업 없이):
  - 메인 1,500: opened 0
  - agent 4,802: opened 0, closed는 의도한 것만
  - 리뷰 케이스 파일(`ro_r2_cases*.jsonl`, `rv2_*.jsonl`, scratchpad `rr*.jsonl`, `settings_cases.jsonl`): opened는 settings 읽기 오탐 3행만
  - corpus `python -I tests/test_guard_corpus.py`: newly blocked 0
  - 검증: 수치를 진행 기록에 남긴다.
- [x] 6. 리뷰: code-reviewer와 security-auditor, 최대 두 라운드(Gotcha 2026-12-03). 리뷰어에게 `timeout 120`, `< /dev/null`, 케이스 100줄 이하, 병렬 실행 금지(메모리)를 알린다. 두 라운드 뒤에 남는 것은 기록하고 멈춘다. — 검증: 리뷰 판정과 replay 수치
- [x] 7. 진행 기록과 Gotcha(검증된 것만)를 쓰고 계획을 닫는다(마지막 편집). 게이트를 단독으로, 파이프 없이 그대로 실행한다(`python -I tests/run_all.py`). 리뷰가 본 내용으로 `/commit`한다. — 검증: GATE PASSED

## 리스크와 대응
- **settings 판정을 파싱 단어로 옮기는 것:** 파서가 대상을 놓치는 쓰기(shellwrites가 모르는 도구)는 읽기 프로그램이 아닌 명령의 모든 단어를 검색하는 것으로 덮는다. 읽기 프로그램 목록은 쓰기 옵션이 없는 것만 둔다. 리뷰에서 우회가 나오면 두 라운드 안에서만 고친다. 그래도 남으면 이 부분만 되돌리고(지난번과 같다) 기록한다.
- **ForEach-Object 허용 목록의 마찰:** 목록 밖 속성 이름(`% SomeProp`)이 거부될 수 있다. 단계 2 측정으로 목록을 정하고, 단계 5 agent replay에서 closed를 사유별로 확인한다.
- **`.Replace(` 거부의 마찰:** 문자열 변수의 `.Replace(`가 거부된다. 측정 결과를 보고 판단한다.
- **메모리:** replay와 게이트는 포그라운드에서 하나씩 돌린다(Gotcha 2026-12-04).
- **롤백:** guard 커밋 하나를 되돌린다. live가 잠기면 `git -C ~/.claude checkout <good> -- hooks settings.json`.

## 영향 범위
- guard:
  - 읽기 전용 agent의 PowerShell 판정이 바뀐다.
  - 메인 세션과 agent 모두 settings 쓰기 판정이 바뀐다: 읽기만 하는 경우는 덜 묻고, 변수 앞붙임 대상과 `sort -o`는 더 묻는다.
- shellwrites: `sort -o`가 쓰기 대상으로 잡힌다. 그래서 agent의 temp 밖 `sort -o`가 거부되고, 메인 세션 판정에도 반영된다.
- 문서: security-auditor 정의의 경로, Gotchas.

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-12-05 단계 1: ro-revert-settings를 archive로 옮겼고(top level 10), security-auditor 정의의 known gaps 경로를 archive로 고쳤다. `--only test_docs_consistency` 통과.
- 2026-12-05 단계 2(agent 호출 4,802개 측정):

  | 형태 | 건수 | 결정 |
  |---|---|---|
  | `%`/ForEach-Object 멤버 이름 형식 | 0 | 모든 단어를 판정하는 허용 목록(`PS_READ_PROPERTIES` + `PS_READ_METHOD`) |
  | 따옴표 멤버 호출, `.ForEach('x')` | 0 | 거부 |
  | New-Object | 5, 모두 위치 인자 | PowerShell 바인딩대로 매개변수를 읽는다 |
  | `.Replace(` | 5: `(Get-Content … -Raw)` 4, `$src` 1 | 받는 쪽이 문자열 리터럴, `(Get-Content …)`, 문자열 속성·메서드 결과면 허용 |

  - 편차: 계획은 문자열 리터럴만 허용이었다. 측정 4건과 기존 고정 행 `$_.Name.Replace(…)`를 지키려고 넓혔다. 남는 마찰은 `$src.Replace(` 1건(0.02%)이다.
- 2026-12-05 단계 3: 테스트를 먼저 추가했다(guard 거부·허용 행, settings ask·allow 행, shellwrites `sort -o` 5행). 구현 전 guard 32건, shellwrites 4건이 실패했다.
- 2026-12-05 단계 4: 구현했다.
  - shellwrites: `sort -o`/`-oF`/`--output`
  - guard: `_settings_target_words` + `SETTINGS_TEXT`, `foreach_member_refused`, `new_object_type`, `_replace_on_string`, 따옴표 멤버와 `.ForEach('x')` 거부
  - `PS_MEMBER_WRITES`는 지웠다.
  - 결과: `--only test_guard test_shellwrites` 통과(1,394 checks), ruff 통과.
- 2026-12-05 단계 5(HEAD 59d9374 대비 replay, 포그라운드):
  - 메인 1,500: opened 0, closed 0.
  - agent 4,802: opened 0, closed 0. 정상 호출 마찰 없음.
  - 리뷰 케이스(`ro_r2_cases*`, `rv2_*`, `rr*`, `settings_cases`):
    - opened는 의도한 settings 읽기 3행(`cat … > $out`, `Get-Content … | Out-File $o`, `grep … settings.local.json > $o`)뿐이다.
    - closed 32: 리뷰어가 찾은 PowerShell 우회 전부, 변수 앞붙임 settings 쓰기, `sort -o` 붙여 쓰기.
  - corpus: newly blocked 0.
- 2026-12-05 단계 6 리뷰 1라운드: code-reviewer와 security-auditor 모두 fix first.
  - 회귀 3건:
    - settings 철자 별칭: `.claude./`, `.claude/./`, `x/../`. 파싱 실패 줄에서 정규식이 정규화 없이 원문을 봤다.
    - PowerShell 대입 `$p='.claude/settings.json'; '{}' > $p`: 프로그램 칸이 basename이라 경로가 빠졌다.
    - New-Object `-Property @{} IO.StreamWriter 'Collections./../x'`: 파서가 `@{}`의 단어를 남기지 않아, 형식 이름이 값으로 읽혔다.
  - HEAD에도 있던 우회:
    - `%`의 와일드카드, 스플래팅, 괄호와 하위식으로 쓴 멤버 이름, `Delete.x`
    - 캐스트 생성자 `[IO.StreamWriter]'x'`
    - `.Replace(`에 파이프나 계산 속성을 낀 형태
    - `sort --out=` 약어
  - 2라운드 수정 (테스트 33행을 먼저 넣어 실패를 확인한 뒤 구현):
    - settings: 단어마다 `windows_path_aliases`로 다시 검색한다. ParseError 줄은 구분자로 자른 조각을 본다. 읽기 프로그램이 아니면 원래 단어(`cmd.words`)를 본다.
    - `_ps_values_refused`:
      - ForEach-Object 단계에서 스크립트 블록 밖에 식이 오면 거부한다.
      - New-Object의 형식이나 `-a…`/`-p…` 값이 식이면 거부한다.
      - 캐스트는 `PS_CAST_TYPES`에 있는 형식만 허용한다.
    - New-Object 형식 이름은 `[\w.]` 모양만 받는다.
    - `.Replace(`: Get-Content 하나만 문자열로 본다. `@{`, Add-Member, pscustomobject가 있는 줄은 속성을 문자열로 보지 않는다.
    - `sort`의 `--o…` 접두를 쓰기 대상으로 잡는다.
    - 테스트 행 `[pscustomobject]@{ a = 1 }`은 HEAD에서도 거부된다(`a`를 명령으로 읽음). 그래서 `[pscustomobject]$o` 행으로 바꿨다.
  - replay (HEAD 대비):
    - agent 4,802: opened 0, closed 0.
    - 메인 1,500: opened 0, closed 0.
    - 리뷰 케이스 파일(1라운드 `rv_ps/c1-3`, `aud_ps/cases1` 포함): opened는 의도한 settings 읽기 행뿐이다(`cat a .claude/./settings.json > $x` 포함).
    - corpus FAILURES 0. `--only test_guard test_shellwrites` 통과(1,430 checks).
- 2026-12-05 단계 6 리뷰 2라운드 (마지막): security-auditor는 PASS WITH FIXES, code-reviewer는 fix first.
  - 회귀 R1 (low): 대입문 안의 읽기, 또는 대상을 이름으로 주지 않는 단계로 파이프되는 읽기가 settings 쓰기를 가렸다. 예: `$f = (sls -Path .claude/settings.json …).Path; Copy-Item x $f`.
  - 마찰:
    - 괄호 안의 `% Name`: `(gci | % Name) -join ','`, `@(…)`, `$(…)`
    - 캐스트: `[ref]`, `[short]`, `[cultureinfo]`, `[T[]]`, 그리고 `"$($i): [OK] …"`의 문자열 안 텍스트
    - `% Name -ErrorAction X`, 속성 `Sum`/`Group`/`Message`
    - `if ((New-Object T) -and (…))`
    - `sort -to -k2`
  - 사용자 결정: 회귀와 마찰, 그리고 `sc`(5.1에서 Set-Content alias, 메인 세션에서 `sc ~/.claude/settings.json`이 묻지 않았다)만 고친다. 나머지는 다음 계획으로 넘긴다.
  - 수정 (테스트 22행을 먼저 넣어 실패를 확인한 뒤):
    - `_reader_output_named`: 읽기 예외는 중첩되지 않고, 대입이 아니며, 파이프의 다음 단계가 대상을 가진 경우에만 준다.
    - ForEach 단계 끝에 `)`를 넣는다.
    - 값을 받는 공통 매개변수의 값은 건너뛴다.
    - `PS_READ_PROPERTIES`와 `PS_CAST_TYPES`를 늘린다. `T[]`도 받는다.
    - 하위식 문자열은 `$( … )`만 본다.
    - New-Object 값 정규식은 `)`에서 멈춘다.
    - `sort`의 `-[ktTS]…o`는 출력 옵션이 아니다.
    - shellwrites `PS_ONLY_ALIASES`에 `sc`를 넣는다.
  - replay (HEAD 대비):
    - agent 4,802: opened 0, closed 0.
    - 메인 1,500: opened 0, closed 0.
    - 리뷰 케이스(`rv_cr2`, `rv_ps2`): opened는 의도한 settings 읽기 행뿐이다.
    - 마찰 파일 f1의 closed는 의도한 `.Replace` 2행(변수, 파이프를 낀 Get-Content)뿐이다.
    - corpus FAILURES 0. `--only test_guard test_shellwrites` 통과(1,454 checks).
  - 남은 구멍 (HEAD에도 있던 것, 다음 계획 "PowerShell 토크나이저"로 넘긴다):
    - F1: `|%(`, `& %`, `(%`, `= %`, 모듈 이름을 붙인 ForEach-Object
    - F2: `$f.$m()`, `$f.$('Delete')()`
    - F3: 문자열 지우기 정규식이 백틱 따옴표, 주석, `"it's"`, 하위식이 든 here-string에 속는다. 그 뒤의 검사가 모두 우회된다.
    - F4: `-as '형식 이름'`
    - F5: `New-Object Math -TypeName (식)`
    - F6: generic collection의 element 형식 생성자
    - F7: hashtable 속성에 대한 `.Replace(`, `gc` 함수 재정의
    - F8: `[ T ]`, `[T]<#c#>'x'`
    - S2: bash `\` 이스케이프 (ParseError 줄)
    - S3: glob 대상 `settings.j?on`
    - 이로써 목표 1은 리뷰가 찾은 형태까지만 닫혔다. 정규식 방식에는 한계가 있다.
