# FullAgent

> Obsidian navigation: [FullAgent Knowledge Map](DOCUMENTATION.md)

FullAgent는 Claude와 Codex를 역할별로 조합해 요구사항 분석부터 구현,
테스트, 브라우저 검증, 독립 리뷰까지 자동으로 수행하는 로컬 개발
오케스트레이터입니다. 단순히 코드를 생성하는 도구가 아니라, 고급 개발팀이
사용하는 **계획 → 구현 → 검증 → 리뷰 → 수정**의 반복 구조를 자동화합니다.

핵심 원칙은 하나입니다.

> 에이전트가 “완료했다”고 말하는 것은 증거가 아니다. 같은 리비전의 테스트,
> 정적 검사, 브라우저 증거, 독립 리뷰가 모두 통과해야 완료다.

## 왜 필요한가

일반적인 단일 에이전트 코딩은 빠르지만 다음 문제가 생기기 쉽습니다.

- 모호한 요구사항을 임의로 해석하고 곧바로 구현합니다.
- 코드가 존재한다는 이유만으로 작업을 완료했다고 판단합니다.
- 테스트·빌드·화면 검증 결과가 서로 다른 소스 리비전을 가리킬 수 있습니다.
- 한 에이전트가 구현과 자기 검토를 모두 맡아 결함을 놓칩니다.
- 실패 후 어느 단계에서 무엇이 잘못됐는지 추적하기 어렵습니다.

FullAgent는 역할을 분리하고 각 단계의 산출물을 파일로 남기며, 실패한 단계는
제한된 횟수 안에서 원인 기반으로 복구합니다. 복구하지 못하면 성공으로
포장하지 않고 재현 가능한 차단 사유를 보고합니다.

## 전체 아키텍처 한눈에 보기

```mermaid
flowchart LR
    U["사용자 요구사항<br/>brief · design · task"] --> C

    subgraph C["FullAgent Control Plane"]
        D["요구사항 탐색"] --> P["계획 수립"]
        P --> A["아키텍처 설계"]
        A --> T["테스트 설계"]
        T --> I["구현"]
        I --> G["결정적 품질 게이트"]
        G --> R["승인 루프"]
        R --> O["보고서 · 대시보드"]
    end

    subgraph E["실행 역할"]
        CL["Claude<br/>분석 · 계획 · 최종 판단"]
        CX["Codex<br/>테스트 · 구현 · 수정"]
        DT["Deterministic Tools<br/>test · lint · typecheck · build"]
        BR["Browser Auditor<br/>desktop · mobile · a11y"]
    end

    subgraph W["Product Plane — 격리된 Git Worktree"]
        SRC["제품 소스"]
        TEST["제품 테스트"]
        CFG["제품 설정"]
    end

    C <--> E
    I --> W
    W --> G
    E --> W
```

FullAgent 자체는 **Control Plane**입니다. 제품 코드를 직접 소유하지 않고,
별도의 제품 Git 저장소와 실행별 worktree를 관리합니다. 따라서 오케스트레이터
개선과 제품 변경 이력이 섞이지 않으며, 병렬 실행도 서로의 파일을 오염시키지
않습니다.

```mermaid
flowchart TB
    ROOT["vibecodingArchitecture/"]
    ROOT --> FA["FullAgent/<br/>오케스트레이터 · 프롬프트 · 품질 정책"]
    ROOT --> PR["projects/my-product/<br/>제품의 기준 Git 저장소"]
    ROOT --> WT["worktrees/my-product/run-id/<br/>실행별 격리 작업 공간"]
    FA --> RUN["runs/run-id/<br/>로그 · 증거 · 보고서 · 스냅샷"]
    PR -->|"git worktree"| WT
    WT -->|"선택적으로 commit / PR"| PR
```

## 한 번의 실행이 진행되는 과정

```mermaid
flowchart TD
    S(["실행 시작"]) --> PRE["설정·CLI·Git 사전 검사"]
    PRE --> DISC["Skill Detector / Brainstorm"]
    DISC --> PLAN["plan.md 생성"]
    PLAN --> ARCH["architecture.md 생성"]
    ARCH --> TEST["test-plan.md 및 테스트 작성"]
    TEST --> IMPL["격리 worktree에서 구현"]
    IMPL --> MEAN{"의미 있는 구현인가?"}
    MEAN -- "아니오" --> FAIL["명시적 실패 보고"]
    MEAN -- "예" --> AUTO["테스트 · lint · typecheck · build · 안전 검사"]
    AUTO -- "실패" --> FIX["Codex Root-cause Fixer"]
    FIX --> AUTO
    AUTO -- "통과" --> ACCEPT["최신 리비전 승인 루프"]
    ACCEPT --> VIS["브라우저 시각 검증"]
    VIS --> CR["독립 Codex 리뷰"]
    CR --> HR["Claude 최종 리뷰"]
    HR --> OK{"모든 증거가 통과했는가?"}
    OK -- "아니오" --> RF["Review Fixer"]
    RF --> AUTO
    OK -- "예" --> DONE(["APPROVED · report.md"])
```

각 단계의 책임과 대표 산출물은 다음과 같습니다.

| 단계 | 담당 | 핵심 책임 | 대표 산출물 |
|---|---|---|---|
| 요구사항 탐색 | Skill Detector, Claude Brainstormer | 목표·제약·가정 명료화 | `task.md`, `brainstorm.md` |
| 계획 | Claude Planner | 사용자 여정과 구현 순서 결정 | `plan.md` |
| 설계 | Claude Architect | 모듈 경계, 의존 방향, 공개 API 결정 | `architecture.md` |
| 테스트 설계 | Codex Test Writer | 수용 기준을 검증 가능한 테스트로 변환 | `test-plan.md`, 제품 테스트 |
| 구현 | Codex Implementer | 완결된 수직 기능 구현 | worktree의 제품 diff |
| 자동 검증 | 로컬 도구 | test, lint, typecheck, build, 보안 검사 | `tester.log`, `quality_gate.log` |
| 시각 검증 | Codex Visual Auditor | 실제 화면·상태·접근성·콘솔 검사 | `visual_report.md`, 스크린샷 |
| 독립 검토 | Codex Reviewer | 구현자와 분리된 diff 감사 | `codex-review.md` |
| 최종 판단 | Claude Reviewer | 요구사항과 모든 증거의 일치 여부 판단 | `review.md` |
| 운영 보고 | FullAgent | 상태·차단 사유·복구 지점 기록 | `state.json`, `report.md`, `index.html` |

## 품질을 보장하는 승인 구조

승인은 에이전트 한 명의 의견이 아니라 최신 리비전에 연결된 증거의 교집합입니다.

```mermaid
flowchart LR
    REV["Revision Fingerprint<br/>SHA-256"] --> T["Tests Passed"]
    REV --> Q["Static Quality Passed"]
    REV --> V["VISUAL_APPROVED"]
    REV --> C["CODEX_REVIEW_CLEAR"]
    T --> AND{"모두 통과"}
    Q --> AND
    V --> AND
    C --> AND
    AND --> H["Claude: APPROVED"]
    H --> RELEASE["릴리스 가능한 결과"]
```

특히 프론트엔드 증거에는 현재 diff의 SHA-256 fingerprint가 들어갑니다. 검증
도중 파일이 바뀌거나 수정 후 이전 스크린샷을 재사용하면 fingerprint가 달라져
승인이 무효화됩니다. 즉, **오래된 초록불이 새로운 코드의 품질을 보증하는
문제**를 구조적으로 차단합니다.

결정적 품질 게이트는 다음 항목을 자동 탐색하거나 강제합니다.

- 저장소에 존재하는 테스트 스위트 실행
- lint, typecheck, check, integration/e2e test, production build
- Python 소스 전체 컴파일
- 손상된 `package.json`과 사용할 수 없는 패키지 실행기 차단
- unresolved merge marker, `.env`, 개인키 자료 등 위험 산출물 차단
- 빈 구현, 테스트 부재, 통합용 placeholder가 남은 결과 차단
- UI 변경 시 desktop/mobile 화면, 상호작용, 접근성, 콘솔·네트워크 확인

## 실패와 복구 모델

모든 실패를 같은 방식으로 재시도하지 않습니다.

```mermaid
flowchart TD
    F["실패 발생"] --> K{"실패 종류"}
    K -- "네트워크 · timeout · rate limit" --> INF["Infrastructure Retry<br/>bounded backoff"]
    K -- "test · lint · build" --> DET["Codex Fixer<br/>원인 로그와 함께 수정"]
    K -- "화면 · 독립 리뷰 · 최종 리뷰" --> ACC["Review Fixer<br/>모든 리뷰 증거와 함께 수정"]
    K -- "모호한 제품 결정" --> QA["Claude Answerer<br/>QUESTION / ANSWER 기록"]
    INF --> RETRY["해당 단계 재실행"]
    DET --> GREEN["자동 게이트 전체 재실행"]
    ACC --> GREEN
    QA --> RETRY
    GREEN --> FRESH["새 fingerprint와 승인 증거 생성"]
```

- `max_stage_retries`: 일시적 인프라 장애 재시도 횟수
- `max_fix_attempts`: 테스트·빌드·정적 분석 수정 횟수
- `max_review_attempts`: 전체 승인 리비전 반복 횟수
- `max_question_rounds`: 에이전트 간 명시적 의사결정 왕복 횟수

한도를 소진하면 무한 반복하지 않습니다. 실패 상태, 마지막 로그, 미해결 게이트,
worktree와 스냅샷 위치를 남겨 사람이 그대로 이어서 작업할 수 있게 합니다.

## 설계상 중요한 선택

### Fail closed

테스트가 발견되지 않거나 브라우저 검증기를 실행할 수 없으면 “검사를 생략했으니
성공”이 아니라 실패입니다. 정확한 단독 승인 토큰(`APPROVED`,
`VISUAL_APPROVED`, `CODEX_REVIEW_CLEAR`)이 없으면 승인되지 않습니다.

### 역할 분리

Claude는 제품 방향·설계·최종 판단을, Codex는 테스트·구현·수정을 담당합니다.
또한 구현 Codex와 독립 리뷰 Codex의 역할을 분리해 자기 검토 편향을 줄입니다.

### 산출물 기반 협업

에이전트의 기억에 의존하지 않고 `task.md`, `plan.md`, `architecture.md`,
`conversation.md`를 다음 단계에 전달합니다. 중요한 결정과 증거가 파일에 남기
때문에 실행을 사후 감사하거나 중단 지점에서 복구할 수 있습니다.

### 리비전 단위 증거

수정이 발생하면 영향을 받은 자동 게이트뿐 아니라 시각 검증과 독립 리뷰도 다시
수행합니다. 이전 코드에서 받은 승인은 새 코드로 승계되지 않습니다.

더 엄밀한 상태 전이와 증거 소유권은 [ARCHITECTURE.md](ARCHITECTURE.md),
운영 전 점검과 실패 대응은 [OPERATIONS.md](OPERATIONS.md)에서 확인할 수 있습니다.

## Setup

Create the first FullAgent commit before running the workflow.

```bash
cp fullagent.example.json fullagent.json
git add README.md fullagent.py fullagent.example.json
git commit -m "Initial FullAgent scaffold"
```

Then edit `fullagent.json` so each command matches the CLIs you actually use.
The default example assumes `claude`, `codex`, `npm`, and `gh` are available.
The bundled quality profile uses Claude Sonnet at medium effort for product
reasoning and Codex `gpt-5.4` at high reasoning effort for implementation,
repair, visual verification, and review. Override these per run when latency
or cost matters more than the default completion quality.

Default models live in `fullagent.json`:

```json
"models": {
  "claude": {"name": "sonnet", "effort": "medium"},
  "codex": {"name": "gpt-5.4", "effort": "high"}
}
```

The PM dashboard's **새 작업** screen lets you select both model names and
effort levels per run. The selection is passed as a run-only override and does
not rewrite `fullagent.json`. Arena candidates and shard workers inherit the
same selection. CLI runs can use `--claude-model`, `--claude-effort`,
`--codex-model`, and `--codex-effort` directly.

Run a preflight before sleeping:

```bash
python3 fullagent.py --doctor
```

## Codex Quality Layer

FullAgent maps the high-quality Codex habits into the repeatable pipeline
instead of relying on an interactive chat staying on track:

- `/goal` equivalent: every run pins `task.md`, `plan.md`, `architecture.md`,
  `test-plan.md`, and `conversation.md`, then writes those paths into the
  product worktree's `AGENTS.md`.
- `/plan` equivalent: Claude Planner and Claude Architect produce the plan and
  module map before Codex edits files. Codex also receives a
  `CODEX_QUALITY_PROFILE` prompt that tells it to inspect, plan, implement,
  and verify.
- Product quality skill: `skills/fullagent-product-quality/` is bundled with
  FullAgent and injected into test writing, implementation, fixing, and visual
  audit stages. It routes agents to focused frontend/motion/accessibility,
  backend/security/performance, and release-gate references.
- Claude stages use the same skills: the architect prompt invokes
  `taste-skill`/`frontend-design` (when installed) to write a binding design
  direction into `architecture.md`, and the reviewer prompt uses them to
  judge UI against real design taste — generic "AI default" UI is a blocking
  review finding, not a nit.
- Search: Codex is told to prefer WarpGrep / `@morphllm/morphmcp` when
  available, and to fall back to `rg` / `rg --files`.
- Visual input: when `--design` points at an image file, FullAgent records the
  image in `task.md` and passes it to Codex stages with `codex exec --image`
  through the `{codex_image_args}` command placeholder.
- Release verification: `scripts/run_quality_gates.py` automatically executes
  configured lint, typecheck/check, production build, Python compile, and
  unresolved-merge-marker checks after tests.
- Visual verification: frontend diffs require a configured Codex visual
  auditor. It must start and exercise the app in a real browser and end with
  `VISUAL_APPROVED`; blocked or failed browser evidence prevents approval.
- Review consensus: the read-only Codex review must end with
  `CODEX_REVIEW_CLEAR`, then Claude independently decides whether the complete
  evidence supports `APPROVED`. FullAgent requires both tokens.

Relevant config:

```json
"codex_quality": {
  "enabled": true,
  "write_agents_md": true,
  "use_image_inputs": true,
  "agent_skills": ["fullagent-product-quality", "frontend-design", "taste-skill", "stop-slop"],
  "optional_search_mcp": ["WarpGrep", "@morphllm/morphmcp"],
  "frontend_visual_checks": true,
  "independent_review": true
}
```

## Run

```bash
python3 fullagent.py "Build the requested product" --new-project my-product
```

Hackathon overnight mode:

```bash
cp templates/brief.md brief.md
cp templates/design.md design.md
python3 fullagent.py "Build the MVP from our plan" \
  --new-project hackathon-mvp \
  --brief ./brief.md \
  --design ./design.md \
  --overnight
```

Create artifacts and a worktree without running agents:

```bash
python3 fullagent.py "Build the MVP from our plan" --new-project hackathon-mvp \
  --brief ./brief.md --design ./design.md --dry-run
```

List recent runs:

```bash
python3 fullagent.py --list-runs
```

With optional commit and PR creation:

```bash
python3 fullagent.py "Add the requested feature" \
  --target-repo ../projects/existing-product --commit --pr
```

`--new-project NAME` creates or reuses `projects_dir/NAME` as an independent
Git repository. `--target-repo PATH` targets an existing product repository.
FullAgent rejects its own repository as a target. Product branches, commits,
worktrees, and PRs belong exclusively to the target repository; orchestration
logs remain under FullAgent's `runs/`.

```text
vibecodingArchitecture/
├── FullAgent/              # orchestrator source and run reports
├── projects/my-product/    # independent product Git repository
└── worktrees/my-product/   # temporary product worktrees
```

Each run writes artifacts under `runs/<run-id>/`:

- `task.md`
- `brainstorm.md`
- `plan.md`
- `architecture.md`
- generated or updated product `AGENTS.md` inside the run worktree
- `conversation.md` (created when agents need to consult each other)
- `test-plan.md`
- `visual_report.md` and `visual_screenshots/`
- `codex-review.md`
- `state.json`
- `index.html`
- `messages/*.md`
- `snapshots/*.patch`
- stage logs
- `diff.patch`
- `review.md`
- `report.md`

Runs can end with `needs_input` when the task is a placeholder; fill out
`templates/brief.md` and re-run with `--brief`.

Open `runs/<run-id>/index.html` in a browser to see the collaboration timeline,
status, review output, and diff preview.
Open `runs/index.html` to browse all runs.

## Collaboration Model

FullAgent keeps agents loosely coupled. Each role gets a prompt file under
`prompts/`, and each command in `fullagent.json` decides how to invoke the
actual model or CLI.

```text
User
  -> FullAgent
      -> Skill Detector
      -> Claude Brainstormer
      -> Git Worktree
      -> Claude Planner
      -> Codex AGENTS.md Context
      -> Codex Test Writer
      -> Codex Implementer
      -> [Test Runner <-> Codex Fixer]
      -> [Static Gates <-> Codex Fixer]
      -> Acceptance Revision
           -> Visual Verifier
           -> Codex Independent Reviewer
           -> Claude Reviewer
           -> Codex Review Fixer
           -> tests + static gates + fresh Acceptance Revision
      -> Commit / PR
```

The durable run state lives in `state.json`, while human-readable messages live
in `messages/*.md`. This makes the workflow easy to inspect, replay, or wrap in
a UI later.

Each major stage also writes a patch and status file under `snapshots/`. Those
files are lightweight autosaves: they show what changed after worktree creation,
planning, test writing, implementation, fixer attempts, and green tests.

## Hackathon Overnight Flow

The intended use is:

1. Humans write the brief, product direction, acceptance criteria, and design notes.
2. FullAgent saves that context into `task.md`.
3. Claude turns it into assumptions, plan, and review gates.
4. Codex writes tests, implements, and fixes failures.
5. Claude reviews the final diff.
6. If any visual, independent-review, or Claude-review gate fails, Codex receives
   all three reports, repairs the latest revision, and FullAgent refreshes tests,
   static gates, browser evidence, and both reviews.
7. In the morning, humans open `index.html`, check `report.md`, and decide whether to demo, commit, or PR.

`max_fix_attempts` controls deterministic repair loops. `max_review_attempts`
controls complete acceptance-loop revisions. `max_stage_retries` is only for
transient command infrastructure failures such as timeouts, rate limits, and
HTTP 502/503/504 responses. Keep all finite so an overnight run ends with a
useful blocker report instead of spinning forever.

## Arena Mode (parallel candidates)

```bash
python3 fullagent.py "Build the feature" --new-project arena-demo --candidates 3
```

Arena mode runs the same task as N parallel candidate implementations, each in
its own git worktree with a different approach directive from `approach_hints`
(simplicity-first, robustness-first, test-structure-first by default). Every
candidate goes through the full pipeline — plan, tests, implementation, fix
loops, and review. When all candidates finish, Claude Judge compares their
diffs and gate results (`prompts/claude-judge.md`) and emits `WINNER: <id>`.
If the judge output is unparseable, FullAgent falls back to ranking by status
(`approved` > `review_rejected` > `tests_failed`) and fewest fix attempts.

The arena report lists every candidate and the winner's worktree and branch.
Merge the winning branch manually; `--commit`/`--pr` are ignored in arena mode.
Pass `--cleanup-losers` to delete losing worktrees and branches automatically.
Costs scale with N: three candidates means roughly three times the API usage.

## Shard Mode (divide and conquer)

```bash
python3 fullagent.py "Build the feature set" --new-project shard-demo --shards 3
```

Shard mode is the complement of arena mode: instead of N competing versions of
the same task, Claude Splitter divides the task into up to N independent
shards that must touch disjoint files (`prompts/claude-splitter.md`). Each
shard runs the full pipeline in its own worktree in parallel (with `--fast`,
since the shard spec is already precise). After every shard is test-green,
FullAgent commits each shard branch, merges them into a fresh integration
worktree, resolves conflicts with Codex Merge Fixer if needed, and runs Codex
Integrator to replace deliberate cross-shard stubs with real imports,
registrations, and shared contracts. It then re-runs the test suite on the
combined result and requests one final integration review. A shard whose
individual review was rejected is carried into this integrated gate; failed,
test-failed, or interrupted shards still stop the run. The result lands on a
`codex/<run-id>-integrated` branch.

Failure statuses: `shards_failed` (a shard failed tests, failed, or was interrupted),
`merge_failed` (conflicts could not be resolved). Shard worktrees are cleaned
up automatically after a successful integration.

`--fast` also works standalone: it skips the brainstormer stage when the task
is already a precise spec.

## Agent Q&A Loop

Codex Test Writer and Codex Implementer may ask instead of guessing. When a
stage prints lines matching `question_pattern` (default `QUESTION: ...`),
FullAgent writes them to `questions.md`, runs the `answerer` command (Claude
answers into `answers.md`), and re-runs the questioning stage with the answers
included. `max_question_rounds` caps the back-and-forth per stage. Leave
`commands.answerer` empty to disable the loop entirely.

`default_timeout_seconds` and `stage_timeouts` prevent stalled Claude, Codex, or
test commands from hanging indefinitely. Timed-out and recognized transient
stages are retried up to `max_stage_retries`; every attempt remains in the
stage log. Exhausted retries produce an explicit pipeline error in `state.json`
and `report.md`.

## Visual Verification

Text-only review cannot reliably detect rendered-state bugs such as a CSS rule
that leaves a loading skeleton stuck on screen while the DOM and API are
otherwise correct. FullAgent therefore treats browser evidence as revision
specific, not as a one-time implementation artifact.

For every acceptance-loop revision, the default command runs a Codex Visual
Auditor after tests and deterministic quality gates whenever the diff touches
frontend files (`.html`, `.css`,
`.js`/`.jsx`/`.ts`/`.tsx`, `.vue`, `.svelte`). The auditor starts the product,
uses the available browser capability, checks desktop/mobile journeys,
interaction states, accessibility, console/network failures, and motion, then
writes `visual_report.md`. Missing browser evidence is fail-closed: Claude
Reviewer cannot approve the run unless the report contains a standalone
`VISUAL_APPROVED` line. If a repair changes the frontend, the previous result
is discarded and desktop/mobile evidence is regenerated before review.

`scripts/visual_verify_example.py` remains available for teams that prefer a
deterministic project-specific Playwright command instead of the Codex browser
auditor.

If a `frontend-design`, `taste-skill`, animation-polish, or Figma MCP skill
is installed in your local Claude Code environment, the architect,
implementer, and reviewer prompts already tell agents to use it for UI work
and to match a `--design` reference file when one is provided — FullAgent
does not hard-code those integrations, it just leaves the door open for
whatever skills/tools your `claude` CLI has available.

## Claude Team + Codex

Claude Code supports project subagents in `.claude/agents/`, and its experimental
agent teams can coordinate multiple Claude Code sessions through a shared task
list and direct teammate messages. This project includes hackathon roles for:

- `hackathon-product-lead`
- `hackathon-architect`
- `hackathon-test-lead`
- `codex-bridge`
- `hackathon-reviewer`

The intended split is:

- Claude team: product scope, architecture, test strategy, Codex handoff, review
- Codex: implementation, test writing, fixer loops, review feedback fixes
- FullAgent: worktree creation, stage execution, logs, snapshots, dashboard, report

Use [teams/hackathon-claude-codex.md](teams/hackathon-claude-codex.md) as the
Claude Code team launch prompt. `codex-bridge` is the Claude teammate that turns
team decisions into precise Codex instructions and checks Codex output afterward.

## Command Templates

Command values in `fullagent.json` can use these placeholders:

- `{repo}`
- `{worktree}`
- `{run_dir}`
- `{task_file}`
- `{brainstorm_file}`
- `{plan_file}`
- `{architecture_file}`
- `{test_plan_file}`
- `{diff_file}`
- `{review_file}`
- `{visual_report_file}`
- `{visual_screenshots_dir}`
- `{revision_fingerprint}` (SHA-256 of the exact uncommitted diff under visual review)
- `{codex_review_file}`
- `{tester_log_file}`
- `{quality_gate_log_file}`
- `{product_quality_skill}`
- `{frontend_quality_reference}`
- `{backend_quality_reference}`
- `{release_gates_reference}`
- `{report_file}`
- `{questions_file}`
- `{answers_file}`
- `{skill_detector_prompt}`
- `{brainstormer_prompt}`
- `{planner_prompt}`
- `{test_writer_prompt}`
- `{implementer_prompt}`
- `{answerer_prompt}`
- `{fixer_prompt}`
- `{reviewer_prompt}`
- `{review_fixer_prompt}`
- `{title}`
- `{quoted_title}`
- `{run_id}`
- `{branch}`
- `{claude_model}` / `{claude_effort}`
- `{codex_model}` / `{codex_effort}`
- `{attempt}` for the fixer stage

Commands run inside the generated worktree. Paths are shell-quoted where needed.

## Approval

Reviewer approval is controlled by `approval_pattern` in `fullagent.json`.
The default accepts only an exact standalone `APPROVED` line.

Approval also requires current-revision visual evidence when applicable and a
current-revision `CODEX_REVIEW_CLEAR`. If any condition is missing, the repair
loop continues until its bound; the final report names each unresolved gate.

## Notes

- The repository needs at least one commit before the first run because
  `git worktree` requires an existing `HEAD`.
- FullAgent does not commit unless `--commit` is passed.
- FullAgent does not create a PR unless `--pr` is passed.
- Generated run artifacts are ignored by git through `.gitignore`.

## Related Notes

- [Knowledge map](DOCUMENTATION.md)
- [Architecture](ARCHITECTURE.md)
- [Operations](OPERATIONS.md)
- [Hackathon team workflow](teams/hackathon-claude-codex.md)
