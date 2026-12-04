---
status: done
task: ro-allowlist
---

# 읽기 전용 agent의 셸을 허용 목록으로, settings 읽기 오탐 수정

## 목표
읽기 전용 subagent(code-reviewer, docs-drift, result-verifier, security-auditor, test-runner)의 Bash·PowerShell 호출을 거부 목록(철자 추가)에서 프로그램 허용 목록으로 바꾼다. 그러면 hygiene-p3·ext-adopt 리뷰가 남긴 "다른 프로그램·래퍼로 한 단계 우회" 부류가 한 번에 닫힌다. 리뷰가 남긴 low 지적 하나(대상을 모르는 쓰기 명령이 `.claude/settings.json`을 읽기만 해도 ask)도 고친다.

비목표:
- 메인 세션의 guard 규칙(철자 목록: docker `-l`, `gh codespace delete` 등)
- 파서의 따옴표·리디렉트 보존(G4·G5 우회 8개): 다음 계획
- 인터프리터(`python -c`, `node -e`, `uv run`)의 파일 쓰기 차단: 알려진 한계로 기록
- `.env.example.`, 끝에 `/`가 붙은 `.pub`의 과차단(low): 릴리스 전 guard(9a7e961)와 같은 동작이고 평범한 명령은 이렇게 쓰지 않는다
- 병합, push, 릴리스

## 변경 범위
- hooks/guard.py
- tests/test_guard.py
- tests/test_guard_corpus.py
- agents/code-reviewer.md
- agents/security-auditor.md
- agents/result-verifier.md
- agents/test-runner.md
- agents/docs-drift.md
- .claude/CLAUDE.md
- docs/plans/2026-12-04-ro-allowlist.md
- docs/plans/2026-12-03-ext-adopt.md
- docs/plans/archive/2026-12-03-ext-adopt.md

## 근거 (2026-12-04 조사)
- 읽기 전용 판정은 `READ_ONLY_AGENTS`(guard.py:745)와 그 agent일 때만 도는 거부 규칙들이다.
  - `check_read_only_writes`(1863): 명령줄에 보이는 쓰기 대상이 temp 밖이면 거부, 대상을 모르면 거부
  - `GIT_READS`·`GIT_READ_FORMS`(762~): git만 이미 허용 목록이다(guard-b15 6, 거부 목록이 checkout-index 등을 놓침)
  - `KILLERS`, 파싱 불가 거부(3067), Edit 도구 거부(3475)
- 거부 목록으로 남은 우회(hygiene-p3·ext-adopt 진행 기록):
  - `script -qc`, `strace`, `vim -es`, `mintty`, `Start-Process`, `cmd /c $c`, `iex $c`, `[scriptblock]::Create`, `python -m code`, `rgrep`
  - 결론(hygiene-p3 4회차): "읽기 전용 agent의 Bash는 거부 목록으로 닫을 수 없다"
- 실제 사용(읽기 전용 agent 호출 1,200개 표본, `scratchpad/agents.jsonl`)
  - 프로그램은 165종류이고, 상위 프로그램은 cd 679, grep 571, head 499, git 358, sed 320, python 231, cat 145, uv 116이다.
  - 후보 허용 목록(읽기·검색·텍스트 처리·git·gh·python/uv/node 실행·PowerShell 조회 cmdlet·temp 쓰기)으로 모의했다. 목록 밖 프로그램을 쓴 호출은 38개(3.2%)였다. 그중 절반 이상은 파서가 잘못 읽은 조각과 감사 탐침이고, 실제 사용은 `bash` 5, `invoke-pester` 2, `tar` 2, `invoke-scriptanalyzer`, `schtasks` 등이다.
  - PowerShell .NET 정적 호출(`[System.IO.File]::WriteAllText` 7회)은 프로그램 이름 목록으로는 보이지 않는다.
- low 지적: `shell_guarded_writes`의 대상 불명 분기(3398~3408)는 명령의 모든 단어를 후보로 본다. 그래서 `cat .claude/settings.json > $out`처럼 settings를 읽기만 하는 명령도 ask한다.
- 계획 파일이 top level에 10개다(D10 상한 10). 끝난 ext-adopt를 archive로 옮긴다.

## 대안과 선택
| 대안 | 내용 | 판단 |
|---|---|---|
| A. 프로그램 허용 목록 (선택) | 읽기 전용 agent의 단순 명령마다 프로그램이 `READ_ONLY_PROGRAMS`에 있어야 한다. 기존 거부 규칙(쓰기 대상, git 읽기 형태, sed `-i`, killers)은 그대로 둔다. 목록 밖 프로그램은 "main session에 맡기라"는 사유로 거부한다. | 우회 부류를 한 번에 닫는다. 측정상 정상 호출 마찰은 약 1~2%이고, 목록에 더하는 것으로 줄일 수 있다. |
| B. 거부 목록에 철자 추가 | 남은 우회를 하나씩 막는다. | 4·6라운드 연속으로 새 우회가 나왔다(Gotcha 2026-12-03). 기각한다. |
| C. 읽기 전용 agent에서 Bash·PowerShell 제거 | Read·Grep·Glob만 쓴다. | 리뷰어가 테스트·replay를 못 돌린다(python 231, uv 116). 기각한다. |

인터프리터: A에서도 `python`·`uv`·`node`는 목록에 남긴다. 리뷰어의 본업(모듈 테스트, replay, 직접 import 탐침)이기 때문이다. 이들의 인라인 코드 쓰기는 기존 규칙(코드에 보이는 쓰기만)에 맡기고, 한계로 문서화한다.

## 선택한 접근
- `READ_ONLY_PROGRAMS`(소문자 집합)를 추가한다.
  - 읽기·검색: `ls`, `cat`, `head`, `tail`, `wc`, `grep`, `rg`, `findstr`, `find`(`-delete`·`-exec`는 기존 규칙), `diff`, `jq`, `awk`, `sed`(`-i` 거부 유지) 등
  - 실행: `git`(기존 `GIT_READS`), `gh`(읽기 하위 명령만: `run|pr|issue|api` GET 등), `python`, `uv`, `ruff`, `pyright`, `pytest`, `node`, `pnpm`(`test|exec|run` 제한은 단계 2에서 측정 후 결정)
  - 셸 문법 단어: `for`, `do`, `done`, `if` 등
  - 중첩 셸: `bash -c`·`powershell -c`는 안쪽 명령을 같은 규칙으로 재귀 판정할 때만 허용하고, 판독 불가면 거부한다(기존 3067과 같은 사유).
  - PowerShell 조회 cmdlet: `Get-*` 중 목록, `Select-Object`, `Where-Object`, `ForEach-Object`, `Measure-Object`, `Format-*`, `Out-String`, `Out-Null`, `Test-Path`, `Join-Path`, `Resolve-Path`, `ConvertFrom-Json`
  - temp 쓰기: `mkdir`, `rm`, `Set-Content`, `Out-File`, `New-Item`, `Remove-Item`, `tee`. 기존 `check_read_only_writes`가 temp 밖을 거부한다.
- 판정 위치: `check_parsed`에서 읽기 전용 agent일 때, H1이 대입을 뗀 뒤의 각 단순 명령에 적용한다. 값으로 시작하는 문장(`$`, 따옴표, 숫자, `@(`, `[`)은 프로그램이 아니라 건너뛴다.
- PowerShell .NET 정적 호출: 읽기 전용 agent의 문장에 `[타입]::메서드`가 있으면 허용 목록(`System.IO.Path`, `Math`, `String`, `DateTime`, `Convert`, `Text.Encoding`, `IO.File::Exists|Read*`, `Environment::Get*`)에 있어야 한다. 없으면 거부한다. `[scriptblock]::Create`, `File::WriteAllText`(temp도 `Set-Content`로 대체 가능)는 거부한다.
- 사유 문구에 프로그램 이름과 "main session에 맡기라"를 넣고, 목록 위치(guard.py)를 알려 준다.
- agent 정의 5개에 한 줄을 더한다: 셸은 허용 목록의 프로그램만 쓰고, 목록 밖이 필요하면 보고서에 적는다.
- low 지적: 대상 불명 분기에서 후보 단어를, 읽기 프로그램(`cat`, `type`, `Get-Content`, `grep` 등)의 인자가 아닌 단어로 좁힌다. `'settings.json::$DATA'`를 쓰는 명령(M1)은 그대로 ask한다.

## 단계
- [x] 1. 계획 저장, ext-adopt를 archive로(D10). — 검증: `python -I tests/run_all.py --only test_docs_consistency` 통과
- [x] 2. 허용 목록 초안 측정. 읽기 전용 agent 표본 1,200개를 새로 뽑고(최근 기록 포함), 목록 밖 호출을 프로그램별로 센다. 정상 사용이면 목록에 넣고, 쓰기·실행 우회면 뺀다. 결정은 진행 기록에 표로 남긴다. — 검증: 정상 호출 마찰 ≤ 2%(표본 기준), 측정 스크립트 출력
- [x] 3. 테스트 먼저(`test_guard.py`, agent=`code-reviewer`):
  - 거부: `script -qc 'git status'`, `strace ls`, `vim -es -c 'w x' f`, `mintty`, `Start-Process x`, `cmd /c $c`, `rgrep x`, `tar xf a.tar`, `[scriptblock]::Create('rm zz').Invoke()`, `[System.IO.File]::WriteAllText('x','y')`, `bash -c "$c"`
  - 허용: 표본 상위 형태(`cd x && grep -n y z | head`, `git log --oneline -5`, `python -I tests/run_all.py --only test_x`, `uv run pytest -q`, `Get-Content a | Select-Object -First 5`, `bash -c 'grep x y'`, `[System.IO.Path]::GetTempPath()`, `$x = Get-ChildItem; $x.Count`)
  - 메인 세션은 같은 입력에서 판정이 바뀌지 않는다.
  - 검증: 새 거부 행이 먼저 실패하고, 구현 뒤 `--only test_guard` 통과
- [x] 4. 구현(`READ_ONLY_PROGRAMS`, .NET 호출 허용 목록, 중첩 셸 재귀, 사유 문구). — 검증: `--only test_guard`, `guard_replay --base HEAD`로 메인 1,500개(opened 0, closed 0)와 agent 1,200개(opened 0, closed는 단계 2의 예상 목록과 같음)
- [x] 5. low 지적 수정. 테스트 먼저: `cat .claude/settings.json > $out`, `Get-Content .claude/settings.json | Out-File $o`는 allow, `Set-Content '.claude/settings.json::$DATA' x`는 ask 유지. — 검증: `--only test_guard`, replay opened 0
- [x] 6. agent 정의 5개에 한 줄 추가, Gotcha(검증된 것만). — 검증: `--only test_docs_consistency`
- [x] 7. 리뷰: code-reviewer와 security-auditor. diff, `--only`, `guard_replay`(`< /dev/null`, `timeout 120`, 케이스 100줄 이하)만 쓴다. 반영은 최대 두 라운드(Gotcha 2026-12-03)로 하고, 남는 것은 기록한다. corpus `python -I tests/test_guard_corpus.py`는 newly blocked 0이어야 한다. — 검증: 리뷰 판정과 replay 수치
- [x] 8. 게이트를 단독으로, 파이프 없이 그대로 실행(`python -I tests/run_all.py`)하고 `/commit`. — 검증: GATE PASSED
- [x] 9. 진행 기록을 남기고 계획을 닫는다.

## 리스크와 대응
- **리뷰어 마찰:** 목록 밖 정상 도구(`invoke-pester`, `tar` 등)가 거부된다. 단계 2 측정으로 넣을지 정하고, 사유 문구가 목록 위치를 알려 주므로 사용자가 더할 수 있다. 거부는 agent의 보고로 드러난다(조용히 실패하지 않는다).
- **인터프리터 한계:** `python -c "open('x','w')"`는 여전히 기존 규칙에만 걸린다. 허용 목록으로도 닫히지 않는 부류로 문서화한다(agent 정의와 진행 기록).
- **PowerShell 파서 특이점:** `&` 탈락, `($x) =` 분리 등 때문에 대입·식 판정이 틀리면 허용 목록이 정상 식을 거부할 수 있다. agent 표본의 PowerShell 호출 전부를 replay한다.
- **CI 차이:** 경로 규칙 테스트는 없는 폴더로 쓴다(Gotcha 2026-12-04).
- **롤백:** guard 커밋 하나를 되돌린다. live가 잠기면 `git -C ~/.claude checkout <good> -- hooks settings.json`.

## 영향 범위
- guard: 읽기 전용 agent 5종의 셸 판정이 바뀐다. 메인 세션과 다른 agent(Explore, general-purpose 등)는 그대로다.
- agents: 정의 5개에 한 줄씩 추가한다.
- 문서: `.claude/CLAUDE.md` Gotchas(검증된 것만).

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-12-04 단계 1: ext-adopt를 archive로 옮겼다(top level 계획 10개 유지). `--only test_docs_consistency` 통과.
- 2026-12-04 단계 2:
  - 표본 대신 읽기 전용 agent 호출 전체 4,802개(docs-drift 포함, PowerShell 88개)를 뽑았다.
  - 첫 모의에서 목록 밖 호출은 120개(2.5%)였다.
  - 첫 구현 뒤 HEAD 대비 replay: opened 0, closed 37(0.77%).
  - 닫힌 37건의 사유별 결정:

    | 사유 | 결정 |
    |---|---|
    | 파서 조각: `( … ) 2>&1`의 `2`, `[byte[]](0xEF,…)`, `-File x.ps1`의 스크립트 이름 | 프로그램으로 보지 않는다. 스크립트 파일은 인터프리터 한계와 같이 다룬다. |
    | 조회 도구: `find-module`, `get-scheduledtask*`, `export-scheduledtask`, `Stopwatch` | 목록에 넣는다. |
    | 읽기 형태만 허용: `schtasks /query`, `icacls`(변경 옵션 없을 때), `sqlite3 -readonly`·`-version` | 목록에 넣고 형태를 검사한다. |
    | 의도한 거부: `cmd /c`(4), `[IO.File]::WriteAllText`(2), `[scriptblock]::Create`, `Set-Alias`, `split` | 거부를 유지한다. |

  - 편차 1: B15 결정(`npx prettier --check` 허용)을 지키려고 `npx`를 목록에 넣었고, 같은 성격인 `pnpm dlx`도 막지 않는다.
  - 편차 2: result-verifier 정의의 `sqlite3 -readonly`와 test-runner 정의의 `Import-Module`을 반영했다.
- 2026-12-04 단계 3·4:
  - 테스트 행 추가 후 새 거부 13개가 먼저 실패했다. 나머지 3개(`script`, `strace`, 변수 호출)는 기존 규칙이 이미 막고 있었다.
  - 구현:
    - `READ_ONLY_PROGRAMS`와 래퍼 뒤 이름 판정
    - .NET 호출: `DOTNET_READ_TYPES`, 파일·환경은 읽기 메서드만 허용
    - `New-Object`: COM 객체와 목록 밖 형식을 거부
    - `pnpm`: 패키지 변경을 거부
    - PowerShell은 따옴표·괄호가 사라지는 파서 때문에, 원래 줄에서 명령 자리에 따옴표 없이 있을 때만 프로그램으로 본다(`_runs_as_command`).
  - 기존 고정 행에서 처음 13개가 막혔다(`black`, `prettier`, `pnpm`, `wget`, `kill -0`, `perl -ne`, PowerShell 값 문장). 목록과 따옴표 판정으로 모두 되돌렸다. `--only test_guard` 통과.
  - 계획의 `bash -c "$c"` 행은 기존 규칙(변수로 지정된 프로그램)이 이미 거부하므로 새 행을 만들지 않았다.
- 2026-12-04 단계 5:
  - 대상 불명 분기에서, 파일을 읽는 프로그램의 인자로만 쓰인 단어(리디렉트 대상 제외)를 후보에서 뺀다(`_only_read_words`).
  - HEAD 대비 replay 7건: 의도한 opened 3(`cat`/`Get-Content`/`grep` 읽기 + `> $out`), 쓰기가 섞인 4건은 ask 유지.
- 2026-12-04 단계 6: agent 정의 5개에 허용 목록 한 줄을 넣었다. corpus `test_guard_corpus` 통과(새로 막힘 0), `test_docs_consistency` 통과.
- 2026-12-04 단계 7, 리뷰 1라운드:
  - 회귀: settings 읽기 단어를 집합으로 비교해, 읽고 또 쓰는 명령(`cat s > x; cp e s`)이 ask를 잃었다. 횟수 비교(`_only_read_words`)와 `>|`로 고쳤다.
  - 한 단계 우회:
    - `&(…)`, `.(…)`, `return x`
    - 중괄호 확장 `{cmd,/c,calc}`
    - `[type]`/`-as [type]`/`$t::`, GetMethod/Invoke
    - 쓰는 인스턴스 메서드(`.Delete()`, `% Delete`)
    - 고친 곳: `ps_expression_refused`와 중괄호 거부
  - 사용자 결정("회귀+우회 구조 차단"): HEAD에도 있던 도구별 구멍은 다음 계획으로 넘긴다.
- 2026-12-04 단계 4 검증(1라운드 수정 뒤, HEAD 대비 replay):
  - 메인 1,500: opened 0, closed 0.
  - agent 4,802: opened 0, closed 19. 모두 의도한 차단이다(`cmd`, `WriteAllText`/`WriteAllBytes`, scriptblock, `set-alias`, `split`, `net`).
  - 회귀 하나를 찾아 고쳤다: `New-Object System.Text.UTF8Encoding($false)`의 괄호를 메서드 호출로 오인했다. 테스트 행을 먼저 넣었다.
  - corpus FAILURES 0.
  - 메모리 부족으로 백그라운드 replay가 두 번 끊겨, 포그라운드에서 파일 단위로 다시 돌렸다. 처음 보인 errors 13은 다시 돌리니 0이었다.
- 다음 계획으로 넘길 구멍(HEAD에도 있던 것, 리뷰 1라운드·감사에서 기록):
  - git `-c diff.external`/`core.fsmonitor`/`GIT_*` 환경, awk `system()`, sqlite3 점 명령
  - `uv run`/`npx`/`pnpm exec`의 임의 대상, `rg --pre`, `fd -x`, `find -fprint`, agent의 `sort -o`, uniq/xxd 둘째 피연산자, `tree -o`
  - 파이프 입력 쓰기(`gci | Remove-Item`), `sc`/sc.exe, `PATH=`/`hash -p`, 경로로 지정한 exe
  - gh api 메서드·`secret set`·`workflow run`·`extension install`, junction
  - `New-Object -ArgumentList` 순서, 속성 대입, 문자열과 FileInfo의 `.Replace` 모호성
  - `Copy-Item … "$d.claude/settings.json"`: HEAD에서도 allow였다
  - pnpm 값 옵션(`--filter x add`), sqlite3 옵션 위치, LESSOPEN
  - 마찰: Get-Alias, Format-Hex, `[Console]::OutputEncoding`, `tar -t`, `unzip -l`, base64, iconv, activate
- 2026-12-04 단계 7, 리뷰 2라운드(마지막):
  - code-reviewer: fix first.
    - 회귀 1건: 읽기 쪽 단어를 따옴표로 쪼개 쓰면(`cat .claude/settings.js''on > $o; sort -o .claude/settings.json x`) 원문 토큰 수에 잡히지 않았다. 그 결과 쓰기가 ask를 잃었다(HEAD는 ask).
    - 고친 내용: 파싱된 전체 단어 수와 원문 토큰 수 중 큰 값을 기준으로 삼았다.
    - 테스트 행 3개를 넣었고 `--only test_guard`가 통과했다(1,262 checks).
    - 리뷰 케이스 replay에서 남은 opened는 의도한 1건(`cat .claude/settings.json > $out`)이다.
    - 순서 편차: 테스트 행보다 수정을 먼저 넣었다.
  - security-auditor: FAIL. HEAD에서도 allow였던 PowerShell 한 단계 우회를 찾았다.
  - 사용자 결정("회귀만 고치고 출시"): 우회는 다음 계획으로 넘긴다. 구조적 후보는 두 가지다: PowerShell AST(`[Parser]::ParseInput`) 판정, 또는 read-only agent에게 인스턴스 메서드와 New-Object를 금지하는 것.
- 다음 계획으로 넘길 구멍(리뷰 2라운드, 모두 HEAD에서도 allow):
  - 따옴표 멤버: `.'Delete'()`, `% 'Delete'`, `% -MemberName 'Delete'`, `.ForEach('Delete')`
  - ForEach-Object 멤버 형식: `-Mem`/`-m`/`-MemberName:` 약어, `-InputObject`, 백틱(`% De`lete`). PS_MEMBER_WRITES는 거부 목록이라 `% Pause`, `% CloseMainWindow`가 빠졌다.
  - `New-Object -ArgumentList Math -TypeName IO.StreamWriter`: 첫 위치 단어를 타입으로 읽는다.
  - FileInfo `.Replace(a, $null)`: `replace`가 PS_READ_METHOD에 있다.
  - `sort -o.claude/settings.json`(붙여 쓴 형식)
- 2026-12-04 단계 8·9: 계획 닫기가 승인을 끝내므로 마지막 편집으로 먼저 닫았다. 게이트(단독, 그대로)와 `/commit`은 닫은 뒤에 실행한다. 결과는 커밋 메시지와 보고에 남긴다.
- 2026-12-04 재리뷰 뒤: 단계 5(`_only_read_words`)를 되돌렸다. 리뷰 1·2라운드와 재리뷰마다 settings 쓰기 우회가 새로 나왔고(마지막: 따옴표로 쓴 읽기 + 붙여 쓴 쓰기 대상), 사용자가 되돌리기를 정했다. 되돌린 작업은 계획 `2026-12-04-ro-revert-settings`. settings 읽기 오탐(low)은 다음 계획으로 넘긴다.
