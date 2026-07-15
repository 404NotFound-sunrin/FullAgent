# FullAgent 효율 극대화 방안

`fullagent.py`(3,337줄), `fullagent.example.json`, `prompts/`, `scripts/run_tests.py`,
`pm_dashboard.py`를 전부 읽고 실제 실행 경로를 따라가며 분석한 결과다.
모든 항목에 근거 코드 위치를 달았다. 라인 번호는 현재 커밋 기준이므로 수정 전 반드시 해당 함수를 다시 확인할 것.

---

## 0. TL;DR — 우선순위 요약

| # | 개선안 | 아끼는 것 | 규모(추정) | 난이도 | 선행 조건 |
|---|--------|-----------|-----------|--------|-----------|
| 1 | 토큰·비용 계측 (관측성 기반) | — (다른 모든 최적화의 근거) | — | 하 | 없음 |
| 2 | 샤드 자식의 계획 단계 재사용 | AI 비용 + wall time | 샤드당 최대 30분 상한, 계획 토큰 ×N 중복 제거 | 중 | 없음 |
| 3 | visual_verifier ∥ codex_reviewer 병렬화 | wall time | 리뷰 라운드당 최대 10분 × 최대 5라운드 | 중 | 없음 |
| 4 | `--resume` (infra_interrupted 재개) | wall time + AI 비용 | 죽은 지점까지의 전체 파이프라인 (수 시간) | 중 | 없음 |
| 5 | 리뷰어 diff 위생 (lock/바이너리 제외) | 토큰 | diff 크기의 수십 % (lock 파일 규모에 따라) | 하 | 없음 |
| 6 | 스테이지별 모델 라우팅 | AI 비용 | 계획·답변 스테이지 비용 50%+ | 하 | 없음 |
| 7 | 아레나 계획 공유 포크 | AI 비용 | 후보당 계획 파이프라인 1회분 × (N−1) | 중 | 2와 같은 메커니즘 |
| 8 | 프론트엔드 미변경 시 visual 재검증 스킵 | wall time | 리뷰 라운드당 최대 10분 | 하 | 없음 |
| 9 | 워크트리 풀스캔 수리 (node_modules 제외, 1패스) | wall time | 통합 워크트리 크기에 비례 (분 단위) | 하 | 없음 |
| 10 | 샤드 fail-fast (형제 조기 종료) | AI 비용 + 부하 | 실패 확정 후 낭비되던 자식 실행 전량 | 하 | 없음 |
| 11 | 계획 산출물 캐시 (반복 실험용) | AI 비용 + wall time | 재실험당 brainstorm+plan+arch ≈ 45분 상한 | 중 | 1 권장 |
| 12 | `--budget` 비용·동시성 상한 | 안전장치 | 폭주 방지 | 중 | 1 필수 |
| 13 | 질문 라운드의 스테이지 전체 재시작 완화 | AI 비용 + wall time | 라운드당 implementer 재실행 1회분 | 상 | 없음 |
| 14 | 아레나 결과 합성 | 산출물 품질 | 버려지던 후보 (N−1)개의 가치 회수 | 상 | 없음 |

원칙: **1(계측)을 먼저 깔고, 측정값으로 2~14의 실제 효과를 검증하면서 진행한다.**
추측으로 최적화하지 않는다.

---

## 0.5 구현 현황 (2026-07-14 반영)

이 문서의 14개 항목이 전부 구현되어 저장소에 반영됐다. 기존 테스트 107개 전체 통과 +
신규 테스트 44개(`tests/test_efficiency.py`) 추가. 아래는 구현하면서 이 문서와 달라진
지점과, 문서에 없던 추가 개선 사항의 기록이다.

### 구현 요약

| # | 항목 | 상태 | 켜는 방법 |
|---|------|------|-----------|
| §3.1 | 토큰·비용 계측 | 구현 | 항상 켜짐. 단가는 설정 `pricing` (없으면 토큰만 기록) |
| §3.5 | 리뷰어 diff 위생 | 구현 | `diff-review.patch` 항상 생성. 리뷰 커맨드가 `{review_diff_file}` 참조 시 적용 (example 반영) |
| §3.6 | 스테이지별 모델 라우팅 | 구현 | `models.stage_overrides.<stage>.<provider>` |
| §3.9 | 풀스캔 수리 | 구현 | 항상 켜짐 (`git ls-files` 기반 1패스, node_modules 등 자연 배제) |
| §3.10 | 샤드 fail-fast | 구현 | 기본 켜짐, `--no-fail-fast` 또는 `shard_fail_fast: false`로 해제 |
| §3.8 | visual 재검증 스킵 | 구현 | `codex_quality.reuse_visual_evidence` (코드 기본 false, example true) |
| §3.2 | 샤드 계획 재사용 | 구현 | 샤드 모드에서 자동 (`--inherit-plan`은 내부 플래그) |
| §3.7 | 아레나 계획 공유 포크 | 구현 | `--arena-fork-at implementer` (기본 `task` = 현행 유지) |
| §3.4 | `--resume` | 구현 | `--resume <run-id>`. `completed_stages`가 state.json에 기록됨 |
| §3.3 | 검증 병렬화 | 구현 | `parallel_verification: true` (선행 락 작업 포함) |
| §3.11 | 계획 캐시 | 구현 | `cache.enabled: true` + `--no-cache` 해제. 저장소는 `.fullagent_cache/` |
| §3.12 | `--budget` | 구현 | `--budget <USD>` 또는 `budget.max_cost_usd`, 동시성은 `budget.max_concurrent_children` |
| §3.13 | 질문 라운드 개선 | 구현(대안) | 항상 켜짐 (답변 파일에 이어하기 지시 자동 첨부 + 프롬프트 규칙 강화) |
| §3.14 | 아레나 합성 | 구현 | `--arena-synthesize` + `commands.synthesizer` |

### 스펙과 달라진 지점 (의도적 변경)

1. **§3.7 포크 지점**: 문서는 "부모가 test_writer까지 실행"이라 했지만 test_writer는
   테스트를 **워크트리에** 쓰는 스테이지라 워크트리가 없는 아레나 부모가 실행할 수 없다.
   실제 포크 지점은 architect까지이고, 각 후보가 자기 워크트리에서 test_writer부터 시작한다.
2. **§3.10 기본값**: 문서 §4의 "모든 신기능은 opt-in" 원칙과 달리 fail-fast는 기본
   켜짐(opt-out)으로 구현했다. 근거: 성공 경로 동작은 바이트 동일하고, 실패가 확정된
   경우의 최종 상태(`shards_failed`)도 동일하며, 차이는 낭비되는 자식 실행 시간뿐이다.
   보수적으로 돌리려면 `--no-fail-fast`.
3. **§3.8 기본값**: 코드 기본은 재사용 꺼짐(기존 동작 유지), `fullagent.example.json`은
   켜짐 — 신규 `--init` 사용자만 자동 혜택.
4. **§3.13**: `codex exec resume`은 로컬 CLI 동작을 검증할 수 없어 도입하지 않았다.
   문서가 권장한 대안(재실행 시 "git status/diff 먼저 확인 후 이어서 작업" 지시)을
   두 겹으로 구현: 질문-답변 라운드마다 answers.md 끝에 이어하기 공지를 자동 첨부하고,
   `prompts/codex-implementer.md`의 재실행 규칙을 질문 라운드까지 포괄하게 확장했다.
5. **§3.14 합성 위치**: 문서는 "승자 워크트리에서" 합성이라 했지만, 실패 시 승자를
   오염 없이 보존하기 위해 **별도 합성 워크트리**(HEAD에서 생성 → 승자 diff 적용 →
   synthesizer 실행 → 전체 게이트 재통과)로 구현했다. 게이트 실패 시 합성 워크트리를
   버리고 승자를 그대로 쓴다. 심판 프롬프트는 확장본 `prompts/claude-judge-synthesize.md`,
   실행자는 `prompts/codex-synthesizer.md` + `commands.synthesizer`.
6. **§3.1 파싱 전략**: claude 커맨드에 `--output-format json`을 강제하면 산출물
   리다이렉트(`> plan.md`)가 JSON으로 오염되므로 커맨드는 건드리지 않았다. 대신
   stdout/stderr에 나타나는 토큰 사용 표기를 정규식(claude JSON usage, codex
   `tokens used:` 계열)으로 베스트에포트 파싱하고, 실패 시 입력 파일 크기·출력 크기
   기반 추정치를 `estimated_*` 필드로 기록한다. 실제 CLI 출력 형식 확인 후
   `TOKEN_*_PATTERN` 정규식만 조정하면 된다.
7. **§3.12 자식 예산**: 부모는 자식들의 비용 합계를 보고 새 자식 기동을 중단하고
   (`run_child_orchestrators`의 budget 체크), `--budget` 값을 자식에게도 전달해 자식이
   자기 실행 안에서 스테이지 단위로 중단한다. 실행 중인 자식을 예산 이유로 죽이지는
   않는다(진행 중 작업 보존).

### 문서에 없던 추가 개선 (구현하면서 발견)

- **A. 심판 입력 diff 위생**: 아레나 `candidates.md`가 전체 diff 대신
  `diff-review.patch`(lock/바이너리 제거본)를 사용 — §3.5의 효과가 심판 토큰에도 적용.
  합성 모드에서는 후보당 절단 상한을 15,000자 → 60,000자로 올려 합성 판단 정보를 보존.
- **B. state.json 원자적 쓰기**: `update_state`가 임시 파일 + `os.replace`로 쓰도록
  변경. 대시보드/부모 오케스트레이터가 절반만 쓰인 JSON을 읽는 크래시 케이스 제거.
  (§3.3 락과 함께 `add_message` 번호 경합도 해결.)
- **C. 스냅샷 중복 제거**: `snapshot_worktree`가 직전 스냅샷과 동일한 diff면 파일을
  쓰지 않는다. 계획 스테이지 구간에서 동일 스냅샷이 3~4회 반복 저장되던 디스크·메시지
  낭비 제거.
- **D. 죽인 자식의 상태 정리**: 스케줄러가 kill한 자식의 state.json을
  `timed_out`/`cancelled`/`interrupted`로 덮어써서 PM 대시보드에 유령 "running"이
  남지 않게 함 (`write_child_status`).
- **E. PM 대시보드 비용 탭**: run 상세에 "비용" 탭 추가 — 스테이지별 시간/토큰/비용/
  시도/폴백 표 + 합계. run 카드와 상세 헤더에도 누적 비용 표시. 실패 상태 목록에
  `timed_out`/`cancelled`/`budget_exhausted` 추가.
- **F. E2E 데모 테스트**: `--budget 2.5`로 시작 → planner가 $3.00 기록 → 예산 소진
  보존 종료(`budget_exhausted`) → `--resume <id> --budget 100`으로 planner 스킵 후
  `approved` 완주까지를 mock CLI로 검증하는 테스트
  (`test_e2e_budget_exhaustion_then_resume`), 그리고 샤드 자식들이 planner를 한 번도
  돌리지 않고 부모 architect 1회만으로 통합 승인까지 가는 테스트
  (`test_e2e_shard_children_inherit_plan`)를 추가.

### 남긴 것 (비채택 판단 기록)

- `add_message` O(n²) glob, `update_state` 전체 재기록 등 §2.10 항목은 그대로 두었다
  (락·원자화로 안전성만 보강). 실측상 AI 스테이지 비용 대비 무의미.
- 샤드 커밋의 git identity 미설정 문제(제품 repo에 user.name이 없으면 `git commit`
  실패 가능)는 효율과 무관한 견고성 이슈라 손대지 않았다. 후속 수정 후보.
- `wait_child_orchestrator`는 신규 스케줄러로 대체됐지만, 외부에서 참조할 수 있어
  함수 자체는 남겨 두었다.

---

## 1. 현재 비용 구조 (코드 기준)

### 1.1 단일 실행 파이프라인은 완전 직렬이다

`main()`(166줄~)의 실행 순서:

```
skill_detector → worktree → brainstormer → planner → architect
→ test_writer → implementer → [tester ↔ fixer]×≤4 → [quality_gate ↔ fixer]×≤4
→ [diff → visual_verifier → codex_reviewer → reviewer → review_fixer → 테스트/품질 재검]×≤5
→ commit/pr
```

`fullagent.example.json`의 `stage_timeouts` 기준 최악 상한(초):

| 구간 | 상한 | 비고 |
|------|------|------|
| 계획 (brainstorm+plan+arch) | 2,700 | Claude 3회 호출 |
| test_writer + implementer | 5,400 | Codex, 질문 라운드마다 전체 재실행 |
| 테스트/픽스 루프 | 1,200 + 1,800×3 | fixer 3회 |
| 품질 게이트 루프 | 1,200 + 1,800×3 | 별도 루프, fixer 또 3회 |
| 리뷰 라운드 1회 | 600 + 1,200 + 900 + 1,800 + 재검 | visual → codex_review → reviewer → review_fixer 순차 |

**직렬 구간 중 실제로 의존성이 없는 쌍은 visual_verifier와 codex_reviewer뿐이다**
(`run_review_loop` 1629–1630줄). 나머지는 진짜 데이터 의존이 있다
(reviewer는 두 결과물을 입력으로 받음 — 설정의 `reviewer` 커맨드가
`VISUAL_REPORT`, `CODEX_REVIEW`를 템플릿 인자로 받는 것 참조).

### 1.2 아레나·샤드는 이미 전부 병렬이다 — 문제는 다른 곳에 있다

- `run_arena()`(1881줄)와 `run_shards()`(2097줄) 모두 자식 N개를 **즉시 전부**
  `subprocess.Popen`으로 띄운다(2초 스태거만 있음). `wait_child_orchestrator`
  순차 대기는 이미 다 돌고 있는 프로세스들을 기다리는 것이라 wall time 손해가 없다.
  → "먼저 끝난 워커에게 다음 조각을 넘기는 동적 로드 밸런싱"은 **현재 구조에서는
  해결할 문제가 없다.** (동시 실행 개수 상한이 없다는 것이 진짜 문제다 → §3.12)
- 진짜 낭비는: **자식마다 계획 파이프라인을 통째로 다시 돌린다**(§2.1),
  실패가 확정돼도 형제들이 끝까지 돈다(§2.6), 지는 후보 (N−1)개가 통째로 버려진다(§3.14).

### 1.3 재시도·폴백 인프라는 이미 잘 갖춰져 있다

`run_stage()`(2352줄)는 capacity 오류 시 짧은 재시도 → codex⇄claude 교차 폴백
(`build_fallback_command`, 2561줄) → `InfraInterrupted`로 실행 보존까지 한다.
`HANDOFF.md`(`write_handoff`, 2618줄)와 `stage_metrics`(`record_stage_metrics`, 2604줄)도
이미 기록된다. **없는 것은 이것들을 소비하는 쪽이다**: resume 커맨드가 없고(§3.4),
stage_metrics를 대시보드 어디에도 표시하지 않으며(`render_dashboard` 3027줄,
`pm_dashboard.py` 전체에 stage_metrics 참조 0건), 토큰·비용은 아예 계측하지 않는다.

---

## 2. 낭비 지점 진단 (근거 포함)

### 2.1 샤드 자식이 계획을 처음부터 다시 세운다 — 가장 큰 구조적 중복

`run_shards()`는 부모가 architect를 돌려 `architecture.md`를 만들고(2123–2126줄),
splitter가 그걸 기반으로 조각을 나눈 뒤, **각 자식 태스크에 architecture 전문을
"Shared Architecture Contract"로 삽입**한다(2149–2157줄). 그런데 자식은
`--fast`(brainstormer 스킵)만 받고 일반 파이프라인을 타므로 **planner와 architect를
또 돌린다**(241–251줄). 결과:

- 계획 토큰 비용이 (N+1)배 (부모 1회 + 자식 N회).
- 자식의 architect가 부모 계약과 미묘하게 다른 구조를 낼 수 있음 —
  `warn_if_implementation_ignores_architecture`(1162줄)가 경고하는 바로 그 드리프트를
  오케스트레이터 스스로 유발한다.
- wall time: 자식 크리티컬 패스에 planner(900s)+architect(900s) 상한이 얹힌다.

### 2.2 visual_verifier와 codex_reviewer의 순차 실행

`run_review_loop()` 1629–1630줄:

```python
run_visual_verifier(ctx, config, base=diff_base)
run_codex_reviewer(ctx, config)
```

둘 다 같은 diff를 검증하고 서로의 출력을 읽지 않는다(visual은 워크트리+스크린샷 디렉토리,
codex_reviewer는 read-only 샌드박스). 타임아웃 상한 600s+1,200s가 직렬로 붙고,
리뷰 라운드는 최대 `max_review_attempts+1`=5회.

### 2.3 질문-답변 라운드가 스테이지 전체를 재시작한다

`run_stage_with_answers()`(1241줄)는 QUESTION 감지 시 answerer를 돌린 뒤
**동일 스테이지를 처음부터 다시 실행**한다(1310–1312줄). implementer는 상한 3,600초,
최대 4라운드이므로 최악의 경우 5회 전체 실행. 워크트리는 유지되므로 작업이 0에서
시작하진 않지만, Codex는 매번 컨텍스트 탐색부터 다시 한다. `codex exec`의 세션
재개(`codex exec resume`)를 쓰면 라운드당 재탐색 비용이 사라진다.

### 2.4 리뷰어 입력 diff에 위생 처리가 없다

`write_diff()`(1674줄)는 `git diff --binary`를 통째로 `diff.patch`에 쓰고, 설정의
`reviewer`/`codex_reviewer` 커맨드가 이 파일 전문을 프롬프트에 넣는다.
`package-lock.json`, 빌드 산출물, 바이너리 blob이 그대로 Claude/Codex 입력 토큰이 된다.
대시보드용 미리보기만 `read_preview`(3018줄)로 자르고 있고 **모델 입력은 무제한**이다.
컨텍스트 초과로 스테이지가 실패하면 재시도 비용까지 이중으로 발생한다.

### 2.5 워크트리 풀스캔이 node_modules를 걷는다 (2회)

`find_conflict_marker_file()`(1198줄)과 `verify_integration_complete()`(1212줄) 모두
`worktree.rglob("*")`로 **모든 파일을 읽는데** 제외 조건이 `.git`뿐이다.
통합 워크트리에서 npm install이 이미 실행됐다면 수만 개 파일을 읽는다.
게다가 `verify_integration_complete`는 conflict 마커 검사(1패스)와 `TODO(integration)`
검사(2패스)를 따로 돌아 **같은 트리를 두 번** 스캔한다.

### 2.6 샤드 실패가 확정돼도 형제들이 끝까지 돈다

`run_shards()`는 자식들을 순서대로 기다린 뒤에야(2178–2197줄) 실패를 집계한다
(2199–2205줄). 샤드 하나라도 `approved`/`review_rejected` 밖 상태면 전체가
`shards_failed`로 버려지는데, 첫 자식이 초반에 죽어도 나머지는 최대 4시간
(`child_process_timeout_seconds`) 동안 API를 계속 태운다. 아레나는 반대로
1개만 살아남으면 되므로 이 논리가 다르다(전원 대기가 맞음 — 단 §3.14 참조).

### 2.7 테스트 루프와 품질 게이트 루프가 분리돼 있다

`run_tests_with_fixes()`(1346줄)가 green을 만든 뒤 `run_quality_gates_with_fixes()`
(1404줄)가 **별도의 fixer 루프**를 돈다. fixer 프롬프트는 이미 `TEST_RESULTS`와
`QUALITY_RESULTS`를 동시에 받도록 설계돼 있으므로(설정 74줄), 한 루프에서 둘 다
검사하고 실패 묶음을 한 번의 fixer 호출로 넘기면 fixer 호출 횟수가 줄어든다.
부수 효과로, 현재는 품질 fixer가 테스트를 깨도 리뷰 루프 전까지 아무도 재확인하지
않는 구멍(274줄 이후 테스트 재실행 없음)도 함께 막힌다.

### 2.8 프론트엔드가 안 바뀌어도 visual 재검증이 돈다

`run_visual_verifier()`(1435줄)의 필요 판정은 `touches_frontend(base)` —
**base 대비 누적** 판정이라, 리뷰 fixer가 백엔드만 고쳐도 프론트가 한 번이라도
바뀐 실행에서는 매 라운드 브라우저 검증(상한 600초)이 다시 돈다.
`revision_fingerprint`(1488줄)는 전체 diff 해시라 이 목적에 못 쓴다.

### 2.9 관측성 공백

- `record_stage_metrics`가 남기는 duration/attempts/fallback은 state.json에만 있고
  `render_dashboard`, `pm_dashboard.py` 어디에도 안 나온다.
- 토큰·비용은 어디에도 없다. `claude --print`는 `--output-format json`으로 usage를
  반환하고 codex는 stdout에 토큰 사용 라인을 찍으므로 파싱 가능하다
  (CLI 버전별 확인 필요 — 안 되면 문자수 기반 추정치로 폴백하고 필드명에 `estimated_` 명시).
- README 스스로 "Costs scale with N"(445줄)이라고 쓰면서 N을 정할 근거 데이터가 없다.

### 2.10 사소하지만 알아둘 것 (당장 고칠 필요 없음)

- `add_message()`(2907줄)가 호출마다 messages 디렉토리를 glob → 실행 전체로는 O(n²)이지만
  n≤수백이라 무의미. 카운터 유지로 바꿀 수 있으나 우선순위 없음.
- `update_state()`(2869줄)가 매번 state.json 전체를 읽고 다시 쓴다. AI 스테이지 비용 대비 0에 수렴.
- 자식 기동 스태거 `time.sleep(2)`(1945, 2175줄): N=8이어도 14초. 무시.
- `wait_child_orchestrator` 순차 대기의 타임아웃이 자식별로 리셋되므로 이론상 전체 상한이
  N×4시간까지 늘어난다. 전역 데드라인 하나로 바꾸면 더 타이트하지만 실효는 작음.

---

## 3. 개선안 상세

### Tier 1 — 즉효, 저위험 (하루 안에 가능)

#### 3.1 토큰·비용 계측 [최우선, 다른 항목의 전제]

- **무엇**: `run_stage()`의 `execute()` 결과에서 토큰 사용량을 파싱해
  `record_stage_metrics`에 `tokens_in`, `tokens_out`, `cost_usd` 추가.
  claude 스테이지는 `--output-format json`(usage 필드), codex는 stdout의 토큰 라인 정규식.
  파싱 실패 시 `estimated_cost_usd`(프롬프트+출력 문자수 기반)로 폴백.
- **어디**: `run_stage()` 2483–2490줄의 metrics dict, 모델 단가는
  `fullagent.example.json`에 `pricing` 섹션 신설(하드코딩 금지).
- **표시**: `render_dashboard()`(3027줄) 헤더 pill에 누적 비용,
  `pm_dashboard.py`의 run 상세에 스테이지별 표. 아레나/샤드 부모는 자식 state.json의
  `stage_metrics`를 합산해 "총 실험 비용"을 보고서에 기입(`report_shards` 2320줄, 아레나 report 2052줄).
- **효과**: "이 기능을 $X/Y분에 만들었다"는 심사용 수치 + 이하 모든 항목의 효과 검증 수단.

#### 3.5 리뷰어 diff 위생

- **무엇**: `write_diff()`에서 diff를 두 벌 생성 — ① 기존 `diff.patch`(전체, 보존·머지용),
  ② `diff-review.patch`: `git diff base -- . ':(exclude)package-lock.json'
  ':(exclude)*.lock' ':(exclude)pnpm-lock.yaml'` + 바이너리 요약(`--stat`으로 대체).
  reviewer/codex_reviewer 커맨드의 `DIFF` 인자만 ②로 교체.
- **어디**: `write_diff()`(1674줄), `template_values()`(2720줄)에 `review_diff_file` 추가,
  `fullagent.example.json`의 reviewer/codex_reviewer 커맨드.
- **효과**: 리뷰 토큰 비용 절감 + 컨텍스트 초과 실패→재시도 루프 예방. 위험도 매우 낮음.

#### 3.6 스테이지별 모델 라우팅

- **무엇**: `models`에 스테이지별 오버라이드 허용:
  ```json
  "models": {
    "claude": {"name": "sonnet", "effort": "medium"},
    "codex": {"name": "gpt-5.4", "effort": "high"},
    "stage_overrides": {
      "skill_detector": {"claude": {"name": "haiku", "effort": "low"}},
      "answerer": {"claude": {"effort": "low"}},
      "brainstormer": {"claude": {"effort": "low"}},
      "reviewer": {"claude": {"effort": "high"}}
    }
  }
  ```
- **어디**: `template_values()`가 지금은 실행 전역 모델만 렌더하므로(2780–2783줄),
  `run_stage()`에서 스테이지명 기반으로 `{claude_model}` 등을 덮어쓰면 된다.
  `validate_models`(652줄) 확장 필요. `build_fallback_command`(2561줄)도 오버라이드를 존중해야 함.
- **효과**: brainstorm/답변/스킬감지 같은 저부가 스테이지의 비용을 절반 이하로.
  구현·리뷰 품질은 그대로.

#### 3.8 프론트엔드 미변경 시 visual 재검증 스킵

- **무엇**: visual 통과 시점에 **프론트엔드 파일만의 지문**
  (`git diff base -- <FRONTEND_SUFFIXES 경로들>` 해시)을 state에 저장.
  다음 라운드에서 지문이 같으면 직전 `visual_report.md`를 재사용하고
  `visual_gate_passed=True` 유지, "reused" 표시.
- **어디**: `run_visual_verifier()`(1435줄). `FRONTEND_SUFFIXES`(1395줄) 재사용.
  전체 지문 검증(`revision_fingerprint` 일치 요건, 1468줄)은 최초 통과 판정에만 적용.
- **효과**: 백엔드-only 리뷰 픽스 라운드마다 브라우저 세션(상한 600초 + Codex 호출 1회) 절약.
- **주의**: 지문 계산에 CSS/에셋 등 렌더링에 영향 주는 파일을 빠짐없이 포함할 것.
  의심스러우면 재검증으로 폴백(보수적 기본값).

#### 3.9 워크트리 풀스캔 수리

- **무엇**: `find_conflict_marker_file`(1198줄)과 `verify_integration_complete`(1212줄)를
  하나의 스캔 함수로 합치고(마커·`TODO(integration)` 동시 검사),
  `git ls-files --cached --others --exclude-standard`로 **git이 추적하는 파일만** 순회
  (node_modules/.venv는 `.gitignore`로 자연 배제 — `ensure_product_gitignore` 892줄이 보장).
- **효과**: 통합 검증이 파일 수천 개 읽기 → 추적 파일만 읽기로. 2패스 → 1패스.

#### 3.10 샤드 fail-fast

- **무엇**: `run_shards()`의 대기 루프(2178줄)를 `poll()` 기반 폴링으로 바꾸고,
  자식 하나가 **회복 불가 상태**(state.json이 `failed`/`tests_missing`/
  `implementation_missing` 등 — `FAILED_STATUSES` 참조)로 끝나는 즉시 남은 형제를
  `kill_process_group`으로 종료 후 `shards_failed` 보고.
  `review_rejected`는 통합에서 구제되므로(2207–2220줄) 죽이면 안 됨.
- **어디**: 2177–2197줄. 옵션 플래그(`--no-fail-fast`)로 기존 동작도 유지.
- **효과**: 초반 실패 시 남은 자식들의 최대 4시간 × (N−1) API 소비를 차단.

### Tier 2 — 구조적 개선 (각 1~2일)

#### 3.2 샤드 자식의 계획 단계 재사용

- **무엇**: 자식 인자에 `--inherit-plan <run-id>` 신설. 자식은 시작 시 부모 run 디렉토리의
  `architecture.md`(그리고 splitter가 만든 조각 스펙 = plan 대체물)를 자기 run 디렉토리로
  복사하고 **brainstormer·planner·architect를 모두 스킵**, test_writer부터 시작.
- **어디**: `main()`의 스테이지 시퀀스(236–251줄)에 스킵 분기,
  `run_shards()`의 자식 커맨드(2158–2166줄)에서 `--fast` 대신 `--inherit-plan` 전달.
  자식 태스크에 architecture 전문을 중복 삽입하던 2149–2157줄은 참조 경로만 남기고 축소.
- **효과**: 샤드당 Claude 호출 2회(planner+architect) 제거, 크리티컬 패스에서 상한 30분 제거,
  아키텍처 드리프트(§2.1) 원천 차단.
- **주의**: 조각 스펙이 자식의 plan.md 역할을 대신하므로 `require_nonempty_artifact`
  (243, 249줄) 경로를 맞춰줄 것.

#### 3.3 visual_verifier ∥ codex_reviewer 병렬화

- **무엇**: `run_review_loop()`에서 두 검증을 동시에 시작하고 둘 다 끝난 뒤 reviewer 진행.
  `run_stage()`가 동기 함수이므로 가장 작은 침습은 두 호출을 `threading.Thread` 2개로
  감싸는 것 (`run_stage`는 서로 다른 log/state 키를 쓰지만 `update_state`가
  read-modify-write라 **경합 주의** — state 기록을 큐로 직렬화하거나 파일 락 필요).
- **어디**: 1629–1630줄, `update_state()`(2869줄)에 락.
- **효과**: 리뷰 라운드당 최대 min(600, 1200)=600초, 5라운드면 최대 50분.
- **주의**: 둘 다 Codex 호출이라 capacity 폴백이 동시에 터지면 같은 Claude로 몰릴 수 있음.
  폴백 동시 진입 시 한쪽을 지연시키는 게 안전.

#### 3.4 `--resume <run-id>`

- **무엇**: `InfraInterrupted` 경로(303–312줄)가 이미 상태를 보존하므로, 이를 소비하는
  재개 커맨드를 만든다. state.json의 `current_stage` + 산출물 존재 여부
  (plan.md, architecture.md, test-plan.md, 워크트리 브랜치)로 완료 스테이지를 판정하고
  그 다음부터 재실행.
- **어디**: `parse_args()`(338줄)에 `--resume`, `main()`에 상태 복원 분기.
  `ctx.run_dir.mkdir(parents=True, exist_ok=False)`(209줄)가 재사용 시 터지므로 분기 필요.
  워크트리·브랜치가 살아있는지 검증(`git worktree list`) 후 없으면 명확히 실패.
- **효과**: 밤샘 실행이 리뷰 단계에서 죽었을 때 3시간짜리를 처음부터 다시 돌리는 낭비 제거.
  capacity 소진(`infra_interrupted`)과 궁합이 가장 좋다 — 아침에 `--resume` 한 방.
- **선행**: 스테이지 완료 판정을 산출물 추론이 아니라 명시 기록으로 하려면
  `update_state`에 `completed_stages` 리스트를 추가하는 게 견고하다(권장).

#### 3.7 아레나 계획 공유 포크

- **무엇**: `--arena-fork-at {task|implementer}` 옵션. 기본(`task`)은 현행 유지.
  `implementer`이면 부모가 brainstorm→plan→architect→test_writer를 1회 실행하고,
  후보들은 §3.2의 `--inherit-plan` 메커니즘으로 구현부터 분기. approach_hints(87줄)는
  구현 지시로만 주입.
- **어디**: `run_arena()`(1881줄) 앞단에 공유 계획 실행 추가.
- **효과**: 후보당 계획 파이프라인 1회분 비용 절감 × (N−1). N=3이면 Claude 호출 6회 제거.
- **트레이드오프**: 후보 간 다양성이 구현 수준으로 좁아진다. 접근 자체가 갈려야 하는
  탐색적 태스크에는 기본값(task 분기)을 쓰고, 스펙이 명확한 태스크에 implementer 분기를 쓴다.
  **이 선택지가 있다는 것 자체가 비용 조절 수단이다.**

#### 3.11 계획 산출물 캐시

- **무엇**: `run_stage()`에 opt-in 캐시. 키 = SHA-256(스테이지명 + 렌더된 커맨드의 프롬프트
  입력 파일들 내용 + 모델명/effort). 값 = 스테이지 산출물 파일. 저장소는
  `.fullagent_cache/`(gitignore 추가). 적용 대상은 설정의 `cacheable_stages`
  (기본 `["brainstormer", "planner", "architect"]`) — 워크트리를 변경하는 스테이지는
  절대 캐시하지 않는다(implementer/fixer류는 산출물이 파일이 아니라 워크트리 상태이므로 부적합).
- **어디**: `run_stage()` 진입부(2361줄 이후), `--no-cache` 플래그.
- **효과**: 같은 brief로 반복 실험(대회 중 매우 흔함) 시 회당 최대 45분 + Claude 3회 절약.
- **주의**: 캐시 히트도 `record_stage_metrics`에 `cached: true, cost_usd: 0`으로 기록해
  대시보드 수치가 왜곡되지 않게.

#### 3.12 `--budget` 상한

- **무엇**: `--budget <USD>` + 설정 `budget: {max_cost_usd, max_concurrent_children}`.
  §3.1의 비용 계측을 누적해 상한 도달 시: 새 스테이지/자식 기동 중단 → 진행 중인 것 완료
  → `infra_interrupted`와 동일한 보존 종료(§3.4의 resume으로 이어짐).
  `max_concurrent_children`은 아레나/샤드 기동 루프(1916, 2149줄)를 세마포어식 폴링으로 변경.
- **효과**: N을 키워도 비용·부하가 통제됨. "안심하고 크게 돌릴 수 있는" 심사 포인트.

### Tier 3 — 실험적 (효과 크지만 검증 필요)

#### 3.13 질문 라운드 세션 재개

- **무엇**: `run_stage_with_answers()`(1241줄)의 재실행을 `codex exec resume` 기반으로 교체.
  스테이지 커맨드에 세션 ID를 남기고, 답변 후 재실행 시 새 프롬프트 전체 대신
  "ANSWERS 파일 읽고 이어서 진행" 지시만 주입.
- **효과**: 질문 라운드당 implementer 전체 재실행(상한 1시간) → 이어하기.
- **리스크**: codex CLI 세션 재개의 비대화 모드 동작을 먼저 검증해야 한다.
  안 되면 대안: 재실행 프롬프트에 "이미 워크트리에 작업 중이던 내용이 있다.
  git status/diff를 먼저 보고 이어서 하라"를 명시(현재 프롬프트에는 이 지시가 없음) —
  이것만으로도 재탐색 비용이 준다. 대안부터 적용하는 것을 권장.

#### 3.14 아레나 결과 합성

- **무엇**: `prompts/claude-judge.md`를 확장한 합성 모드(`--arena-synthesize`).
  심판이 `WINNER:` 대신 구조화 출력(승자 + 후보별 채택 파일/영역 + 합성 지시)을 내면,
  승자 워크트리에서 integrator(프롬프트 재사용 가능, 2287줄 참조)를 1회 돌려 타 후보의
  좋은 부분을 이식하고, **전체 테스트+품질+리뷰 게이트를 다시 통과시킨다**.
  실패 시 승자 단독 선택으로 폴백(현행 `ARENA_STATUS_RANK` 폴백 1831줄과 같은 철학).
- **효과**: (N−1)개 후보 비용의 부분 회수. 비용을 더 쓰는 게 아니라 이미 쓴 비용의 회수라는 점이 핵심.
- **리스크**: 합성 결과가 어느 후보보다 나쁠 수 있음 → 게이트 재통과를 필수로 하고,
  게이트 실패 시 자동 폴백. `candidates.md`의 후보당 15,000자 diff 절단(1997줄)이
  합성 판단에는 부족할 수 있으므로 합성 모드에서는 절단 상한 상향 또는 파일 목록 별도 제공.

---

## 4. 권장 구현 순서와 의존성

```
1  계측 (§3.1) ──────────────┬─→ 12 예산 상한 (§3.12)
                             └─→ (모든 항목의 효과 검증)
5  diff 위생 (§3.5)          독립, 즉시
6  모델 라우팅 (§3.6)        독립, 즉시
9  풀스캔 수리 (§3.9)        독립, 즉시
10 샤드 fail-fast (§3.10)    독립, 즉시
8  visual 스킵 (§3.8)        독립
2  샤드 계획 재사용 (§3.2) ──→ 7 아레나 포크 (§3.7)  (같은 --inherit-plan 메커니즘)
4  resume (§3.4)             completed_stages 기록 보강과 함께
3  검증 병렬화 (§3.3)        update_state 락 필요 — 단독 PR로
11 캐시 (§3.11)              1 이후 권장
13 세션 재개 (§3.13)         CLI 검증 후
14 합성 (§3.14)              마지막
```

공통 제약:

- 모든 신기능은 **opt-in**(새 플래그/설정). 플래그 없이 돌리면 현행과 동일해야 한다.
- 각 항목마다 `tests/`에 단위 테스트 추가(AI CLI는 mock), `python3 scripts/run_tests.py`
  통과 확인. 기존 테스트(`test_hardened.py`, `test_capacity_fallback.py`,
  `test_pipeline_hardening_e2e.py` 등)가 스테이지 커맨드 형태에 의존하므로 커맨드 템플릿
  변경 시(§3.5, §3.6) 반드시 함께 확인.
- `update_state`의 read-modify-write 패턴(2899–2904줄)은 병렬화(§3.3, §3.12)를 들이는 순간
  경합 지점이 된다. 병렬 작업 전에 상태 기록 직렬화(락 또는 단일 기록 스레드)를 먼저 넣을 것.

## 5. 기대 효과 요약 (검증 전 추정치)

측정(§3.1) 전이므로 상한 기준 추정이다. 실측 후 이 표를 갱신할 것.

- **반복 실험 1회당**: 캐시(§3.11) + diff 위생(§3.5) + 모델 라우팅(§3.6)으로
  계획 구간 비용 대부분 제거, Claude 저부가 호출 비용 ≥50% 절감.
- **샤드 실행 1회당**: 계획 재사용(§3.2)으로 Claude 호출 2×N회 제거 + 자식 크리티컬 패스
  상한 30분 단축. fail-fast(§3.10)로 실패 실행의 잔여 소비 차단.
- **리뷰가 긴 실행**: 병렬화(§3.3) + visual 스킵(§3.8)으로 라운드당 최대 20분 단축.
- **밤샘 실행 실패 시**: resume(§3.4)으로 재실행 비용이 "전체"에서 "남은 구간"으로.
- **아레나**: 포크(§3.7)로 N−1회분 계획 비용 절감, 합성(§3.14)으로 패자 비용 부분 회수.
