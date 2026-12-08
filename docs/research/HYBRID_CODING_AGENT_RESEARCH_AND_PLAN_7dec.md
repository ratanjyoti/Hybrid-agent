# Low-cost hybrid coding agent (MVP): research, architecture and 3-phase plan

| | |
| --- | --- |
| Date | 7 Dec 2026 |
| Location | `coding_agent/docs/research/`. The build instructions are in `coding_agent/project_development_plan.md`, which repeats every number it needs. |
| Scope | Research and design for a new, standalone project. |
| Method | About 60 web searches on 7 Dec 2026, mostly in "extended" mode, plus one unpublished test run (12 SWE-bench Verified tasks, 2 Dec 2026; see section 4.4). Raw notes are in `research_notes/N1..N3`. |
| Labels | **V** = vendor-reported. **I** = independent leaderboard. **P** = paper or preprint. **A** = aggregator or blog (secondary). Every finding is also tagged *fact*, *inference* or *assumption*. |
| Limits (read first) | 1. Pages were read through the search tool's summaries, not opened one by one (no page-fetch tool was available). 2. No independent adversarial fact-check was run. 3. **Many numbers are labelled A. Re-check them on the primary page before spending money.** The checklist is in section 11. 4. The landscape changes monthly, and several model names below (Claude Fable 5.2, Opus 5.5, GPT-5.5, Kimi K3, GLM-5.3, DeepSeek V4, MiniMax M3, Qwen3.5/3.8) appeared in 2026. |

---

## 0. Summary and recommendation

1. **Build a cache-aware "plan with the strong model, execute with the cheap one" harness. Do not build a per-turn router.**
   - In coding-agent loops, **98-99 % of input tokens are served from the prompt cache** (P: TurnCost 2610.15093; P: 2607.13080).
   - Switching models inside one conversation re-writes the whole context at full price.
   - Route per task or sub-task, in a fresh session with a compact handoff.
2. **Frontier models own the steps where mistakes are expensive and benchmarks are weak:**
   - requirements and specs, planning, architecture, review of risky diffs, and rescue after repeated failures.
   - Use **Claude Opus 5.5** ($4 / $20 per 1M tokens) as the planner and reviewer.
   - Use **Sonnet 5.5** ($2 / $10) as the frontier executor on escalation, and **GPT-5.5** for terminal- and devops-heavy rescues.
3. **Open models do routine execution**, with tests, lint, type checks and SAST as cheap gates before any escalation:
   - code, edits, unit tests, first debugging attempts, search and summaries.
   - Candidates: **DeepSeek V4.1 Flash** (MIT licence, about $0.10-0.30 input / $0.30-1.20 output) and **MiniMax M3** ($0.30 / $1.20).
   - **GLM-5.3** for heavier work, all served through NVIDIA NIM's free endpoints during development.
4. **Challenge to the brief:** "open = cheap" is no longer automatic.
   - **Kimi K3** at about $3 / $15 costs more than Sonnet 5.5 (A).
   - **Claude Haiku 5.5** is reported at $0.10 / $0.50, cheaper than most hosted open models (A, verify).
   - Make the router optimise **quality per dollar on your own evaluation**, with open models chosen for price, self-hosting, data control and freedom from lock-in.
5. **Prove it, or it is not real.**
   - Two 2026 studies found that delegating to cheaper models **raised** cost per verified success in many settings (P: TurnCost; P: 2610.34241).
   - Phase 1 is therefore judged on one number: **resolve rate within 5 points of frontier-only, at no more than 50 % of the cost per resolved task**, on a paired evaluation of about 100 tasks.
   - Phase 2 tightens this to within 3 points at no more than 35 % of the cost.

Expected savings (*inference*, to be measured):
- Repriced on a measured token profile (section 4.4), a fully open executor costs **$0.02-0.10 per task**, against **$0.27** for Opus 5.5.
- With realistic escalation (20-30 % of tasks) and frontier planning per feature, a **55-75 % cut in cost per resolved task** is plausible.
- It holds only if the verifier catches failures reliably.

---

## 1. Subtasks of a coding agent: difficulty and effect on final quality

Difficulty and impact are *inference* from the evidence cited. "Tier" is the cheapest tier the evidence supports.

| # | Subtask | Difficulty | Effect on final quality | Evidence | Cheapest adequate tier |
| --- | --- | --- | --- | --- | --- |
| 1 | Understanding requirements and clarifying them | High (ambiguity, missing facts) | Very high: a wrong spec gives a wrong product | Human-refined specs cut generation errors up to about 50 % (A, Feb 2026 paper via a secondary source); spec-driven tools are widely adopted (P 2608.25202: 470,795 spec files in 73,030 repos) | Frontier + human approval |
| 2 | Planning and task breakdown | High | Very high | AgentBaton: "capable model starts, efficient model finishes" keeps accuracy at -66 % cost (P 2610.35959); Aider architect pairs (V) | Frontier |
| 3 | Architecture design (scalability, data model, interfaces) | Very high | Very high, and hard to undo | No trustworthy benchmark. LoCoBench: GPT-5 strongest on architectural understanding (P, 2025) | Frontier + human gate (ADR) |
| 4 | Repository navigation and code search | Medium | High: gathering context before the first edit goes with success (delaying the first edit correlates with resolution rate, Spearman rho = +0.68; observational study, P 2604.02547) | Scrouting: a 7B scout's verified handoff lets the cheapest fixer match the best single model at about 1/5 of the cost (P 2608.04804) | Small or mid open model + ripgrep / repo map |
| 5 | Code generation (function and file level) | Low-medium | Medium | LiveCodeBench saturated (top about 90-93 %), open about 84-90 % (I/V) | Open |
| 6 | Editing code and applying diffs | Low-medium | Medium: format errors break loops | Diff formats reach 88-98 % correct format on Aider's board (A); tool-based `str_replace` removes most format risk | Open + edit tool |
| 7 | Writing tests | Medium | High: the verifier is only as good as the tests | SWT-bench Verified about 88-92 % for frontier agents (I); TestSuiteBench: suites built from specs alone are weak (P 2610.13065) | Open for unit tests; frontier for test strategy and acceptance tests |
| 8 | Debugging and fixing failures | High | High | CodeRescue: choose "reflect / replan / escalate" from stderr and verdict; beats always-escalate at 35 % of the cost (P 2607.19338) | Open first (at most 2 tries), then frontier |
| 9 | Terminal commands, environment setup, devops | Medium-high | High | Terminal-Bench 2.0: frontier about 82-85 % vs open about 52-68 % (I/A) | Open for routine; frontier for complex setup |
| 10 | Tool and function calling over long loops | Medium | High: one bad call derails a run | BFCL v4 near parity (GLM-4.6 72.4 vs Gemini 3 Pro 72.5, I, Dec 2025); served open models gave the right schema only 92 % of the time until constrained decoding was turned on (A, Ubicloud) | Open + constrained decoding |
| 11 | Long-context understanding | High | Medium-high | Some models degrade sharply towards 1M tokens (P, LongCodeBench 2025) | Avoid with retrieval; 1M-context model only when needed |
| 12 | Code review (bug detection) | High | High | CRBugBench: review agents are weaker on large PRs (P 2610.13668); vendor bench: recall 37-69 % (A) | Frontier on risky diffs (diff-sized context is cheap) |
| 13 | Security review | High | High | 38 % of AI-generated code still vulnerable; best models 73 % pass (V-report: Veracode, Oct 2026) | SAST tools + frontier on flagged code |
| 14 | Documentation, commit and PR text | Low | Low | - | Small model |
| 15 | Context compaction and summaries | Low-medium | Medium: lost constraints cause regressions | Context overflow and repeated reading are top long-task failures (SWE-Bench Pro paper: context overflow 35.6 % and endless file reading 17.0 % of Claude Sonnet 4's failures; P 2509.16941) | Small or mid open model + fixed template |

---

## 2. Benchmarks per subtask, and which ones still mean something

| Benchmark | Measures | Status Dec 2026 | Use it? |
| --- | --- | --- | --- |
| **SWE-bench Verified** (500 Python issues) | Repo-level bug fixing | **Saturated and contaminated.** OpenAI stopped reporting it on 23 Feb 2026; 59.4 % of 138 audited failures were test flaws (V); vals.ai top 97.0 % (I, 1 Sep 2026) | Smoke test only |
| **SWE-bench Pro** (Scale: public, commercial, held-out; multi-language, longer patches) | Repo-level issue resolution | Still separates models. Independent public-set top **61.5 %** (I). Vendor-run numbers are much higher (Opus 5.5 89.9 %, V) and depend on the scaffold | **Yes**, the main decision benchmark (Scale's fixed scaffold) |
| **SWE-rebench** (fresh tasks monthly) | Bug fixing without contamination | Shows the vendor-vs-fresh gaps (Qwen3.6-27B: 77.2 % Verified V vs 31.2 % fresh) | **Yes**, especially for open models |
| **Terminal-Bench 2.x** (Harbor harness) | Shell, environment, devops | Top about 82-85 % on best harnesses (GPT-5.5), about 73 % on fixed Terminus 2 (I). Terminal-Bench 3.0 exists | **Yes** (fixed harness only) |
| **DeepSWE v1.1** (113 original long-horizon tasks, 5 languages, hand-written verifiers) | Long-horizon engineering | New in 2026; wide spread between models; top about 73 % at $8.39 per task (A) | **Yes** for hard-task routing |
| **Vibe Code Bench v1.1.x** (100 app specs, 964 browser workflows) | Whole web app from a spec | Fable 5.2 83.5 %, Sonnet 5.5 80.9 % (OpenHands, I, 3 Dec 2026); the harness swings results heavily | **Yes** for "build a project" quality |
| LiveCodeBench v6 | Algorithmic code generation | **Saturated** (vals.ai stopped running it) | No |
| BigCodeBench | Library-heavy function generation | Not saturated (about 60 % frontier vs 97 % human, P) | Optional |
| Aider Polyglot (225 exercises, 6 languages) | Editing plus edit-format discipline | Board mostly stale since about Nov 2025; near saturation (88 %) | Historical only |
| BFCL v4 / tau2-bench | Function calling / tool-agent-user dialogue | BFCL official board last updated 16 Dec 2025; no 2026 tau2 data found | Weak signal; use your own tool-error rate |
| SWT-bench | Test generation from issues | Frontier agents 88-92 % (I) | Optional |
| CRBugBench (2610.13668) | Code review bug detection | New; low scores | Optional for the reviewer role |
| LongCodeBench, LoCoBench(-Agent), RepoQA | Long-context code understanding | Mostly 2025 data | Optional |
| Veracode GenAI code security | Security of generated code | Twice-yearly report (V) | Track |

Known problems with all of them:
- **Scaffold dependence.** "Pairing Matters" ran 6 harnesses x 3 models and found that results depend on the pair (P 2610.32131). On Terminal-Bench 2.0 the same GPT-5 scored 49.6 % with Codex CLI and 35.2 % with Terminus 2 (I, official leaderboard and the ICLR 2026 Terminal-Bench paper).
- **Python bias** on SWE-bench Verified.
- **Vendor vs independent gaps** of 25-30 points on SWE-bench Pro.
- **Benchmarks do not equal productivity.** In a natural experiment on 297 developers, newer models that scored 5-18 points higher on SWE-Bench Pro gave no significant change in merged PRs (P 2611.23216).

---

## 3. Model scores, prices and hosting

### 3.1 Frontier (closed) models

| Model | Price in / out per 1M (cache read) | Coding evidence | Label (date) |
| --- | --- | --- | --- |
| Claude Fable 5.2 (9 Nov 2026) | $8 / $40 ($0.20); fast mode $16 / $80 | FrontierCode 2.0 49.1 % vs Opus 5.5 45.5 %; Vibe Code Bench 83.5 % (I); Artificial Analysis Intelligence Index #1, but **$26.54 vs $10.04 per index task** for Opus 5.5 | V/A + I, Nov-Dec 2026 |
| **Claude Opus 5.5** | **$4 / $20** (cache read $0.40, write $5) | SWE-bench Pro 89.9 % (V, own scaffold); SWE-bench Multilingual 93.9 % (V); Veracode security pass 73 % (top) | V via A |
| **Claude Sonnet 5.5** | **$2 / $10** | SWE-bench Pro 81.3 % (V); Vibe Code Bench 80.9 % (I) | V/A + I |
| Claude Haiku 5.5 | $0.10 / $0.50 for prompts up to 100k tokens; $0.50 / $2.50 above (A, **verify**) | SWE-bench Multilingual 83.7 % (V) | A |
| **GPT-5.5** | **$5 / $30** (cached $0.50); Batch/Flex -50 %; Pro $30 / $180 | **Terminal-Bench 2.0 82.7 % (V), 82.0 +/- 2.2 official board (I)**; SWE-bench Pro 58.6 % (V) | V (openai.com) |
| Gemini 3.5 Flash | $1.50 / $9 (cached $0.15) | SWE-bench Pro 55.1 % (V); SWE-bench Verified 78.8 % on vals.ai (I) | V/I via A |
| GPT-6 "Astra" / "Sol", Gemini 4 / 3.5 Pro | Not confirmed on any primary page found | Appear on aggregators (e.g. AA v5 rank 2) | Unverified, excluded |

Independent reference points:
- Scale SWE-Bench Pro public set: Muse Spark 1.1 61.5 %, gpt-5.4 (xHigh) 59.1 %, Claude Opus 4.6 51.9 % (I).
- Artificial Analysis Index v5 (about 60 % private tests): Opus 5.5 at 58; best released-weight open models at 32-45; the gap widened from 3 to 12 points (A).

### 3.2 Open-weight models

| Model | Total / active params, context | Licence | Coding evidence | Hosted price in / out | Self-host need | Label |
| --- | --- | --- | --- | --- | --- | --- |
| **DeepSeek V4.1 Flash** | 284B / 13B, 1M | MIT | V4 Flash Verified 79.0 % (V); V4.1 Flash + SWE-Verifier 72.6 to 74.3 % (P) | $0.098 / $0.294 (DeepInfra) to $0.30 / $1.20 (Together, Fireworks); cache hits about $0.003 off-peak on DeepSeek API | FP8 about 160-175 GB: 4-8x H100 80GB (sources conflict); H100 not validated for V4.1 | A |
| DeepSeek V4 Pro | large MoE | MIT | Verified 80.6 % (V); Terminal-Bench 2.0 67.9 % (A); vals.ai Verified 96.4 % (I, saturated) | $1.30 / $2.60 (DeepInfra), $1.32 / $3.96 peak on DeepSeek API | multi-node | A |
| **MiniMax M3** (Jun 2026) | 428B / 23B, 1M | modified MIT or community licence (**conflict**) | SWE-bench Pro 59.0 % (V); Terminal-Bench 2.1 66.0 % (V) | $0.30 / $1.20 | multi-GPU | V via A |
| **GLM-5.3** (Z.ai, about Aug 2026) | 753B (FP8 repo); Flash variant | custom: commercial use OK with attribution; review only for MaaS providers over $10B revenue | Terminal-Bench 2.1 88.2 (V); DeepSWE v1.1 66.9 (V); AA Index 45 | no figure found; free on NIM | 8 GPUs | V via A |
| Kimi K3 (weights 27 Jul 2026) | 2.8T / 104B, 1M | custom Kimi K3 License (revenue gate reported, **unresolved**) | FrontierSWE 81.2 vs Fable 5 86.6 (V, Moonshot table); Terminal-Bench 2.1 88.3 (V) | **$3 / $15** (one source): not a cost saver | very large | V via A |
| Qwen3.5-397B-A17B | 397B / 17B, 262k | Apache 2.0 | Verified 76.4, Multilingual 69.3, Terminal-Bench 2.0 52.5, LiveCodeBench v6 83.6 (V, HF card) | DeepInfra FP8 | 8x H100 | V |
| Qwen3.8-27B (Aug 2026) | 27B dense | Apache 2.0 | SWE-bench Pro 61.7 % (V); LiveCodeBench 90.3 % | self-host | INT4 about 15 GB: **one 24 GB GPU** | A |
| Devstral Small 2 | 24B dense | Apache 2.0 | Verified 68.0 % (V) | Devstral 2 API $0.40 / $2.00 | RTX 4090 / 32 GB Mac | A |
| Qwen3-Coder-Next | 80B / about 3B | Apache 2.0 | Verified 70.6 % (V) | self-host | about 46 GB at 4-bit | A |

Fresh-task check (SWE-rebench, A, 27 Nov 2026):
- Opus 4.6 65.3 %; GLM-5 62.8 %; DeepSeek V3.2 60.9 %; Qwen3.5-27B 58.9 %; Kimi K2.5 58.5 %.
- *Inference:* on fresh real issues, the best open models sit a few points behind a frontier model about 10 months old. The gap is widest on long-horizon and terminal work (Terminal-Bench: about 15 points).

### 3.3 Best open model per subtask, and its distance to the frontier

| Subtask | Trust this benchmark | Best frontier | Best open | Gap | Label |
| --- | --- | --- | --- | --- | --- |
| Repo-level bug fixing | SWE-bench Pro (Scale) + SWE-rebench | Independent Pro 61.5 %; SWE-rebench Opus 4.6 65.3 % | SWE-rebench GLM-5 62.8 %; vendor Pro: Qwen3.8-27B 61.7 %, MiniMax M3 59.0 % | **Small** (2-5 points) on fresh issues | I/A/V |
| Long-horizon engineering | DeepSWE, FrontierSWE | DeepSWE top about 73 % (A); Fable 5 86.6 FrontierSWE (V) | GLM-5.3 66.9 DeepSWE (V); Kimi K3 81.2 FrontierSWE (V) | **Medium** (5-10 points, vendor numbers) | V/A |
| Terminal and devops | Terminal-Bench 2.0 | GPT-5.5 82.0 % (I) | DeepSeek V4 Pro 67.9 % (A) | **Large** (about 15 points) | I/A |
| Whole app from spec | Vibe Code Bench v1.1.1 | Fable 5.2 83.5 %, Sonnet 5.5 80.9 % (I) | no open entry found | unknown: **measure it** | I |
| Function-level generation | LiveCodeBench v6 (saturated), BigCodeBench | about 90-93 % | Qwen3.8-27B 90.3 % (A) | **About zero** | A |
| Editing / multi-language | Aider Polyglot (stale) | GPT-5 high 88 % ($29/run) | DeepSeek V3.2-Exp 74.2 % ($1.30/run) | 14 points at 1/22 of the cost (2025 data) | A |
| Tool calling | BFCL v4 (stale) | Gemini 3 Pro Preview 72.5 | GLM-4.6 72.4 | **About zero** (serving quality matters more) | I |
| Test generation | SWT-bench | Claude Code + Opus 5.5 87.8 % (I) | no comparable open entry | unknown | I |
| Code review | CRBugBench, vendor benches | Opus 5.5 42.2 % recall (A) | Kimi K3.1 Pro 68.6 % recall (A, vendor-run) | open may lead on recall; weak evidence | A |
| Requirements / planning / architecture | none reliable; AA Index v5 as a proxy | 58 | 32-45 | **Large** (12+ points) | A |

---

## 4. Existing routers and harnesses, and what they report

### 4.1 Routers and cascades (measured)

| System | How it decides | Result | Label |
| --- | --- | --- | --- |
| RouteLLM (LMSYS, ICLR 2025) | matrix factorisation on preference data; single-turn | up to -85 % cost at 95 % of GPT-4 quality (MT-Bench); -45 % MMLU; paper says ">2x" | P |
| SWE-Router (ICML 2026) | starts weak, decides after K exploratory turns from the partial trajectory | -21 to -36 % total cost, most of the strong model's resolve rate kept (Verified); **cache-unaware accounting** | P |
| Scrouting / SuperScout | 7B scout explores the repo and writes a sandbox-checked handoff; router picks one of 4 fixers | 159/266 vs 158 for the best single model on SWE-bench Pro Python, at about 1/5 cost per solve. **"Always the cheapest fixer + handoff" ties the router:** the handoff is the lever | P |
| AgentBaton (NVIDIA research) | one handoff inside a long task, Qwen3.5-2B detector | -65.9 % API cost across 11 pairs; capable-to-efficient handoffs beat the reverse | P |
| CodeRescue | after a cheap failure: reflect / replan / escalate, from verdict + stderr; conformal budget control | beats always-escalate at 35 % of the recovery cost | P |
| SWE-Verifier | 4B verifier checks only low-confidence steps | +1.7 points at 1.09x cost; uniform verification wastes money | P |
| HM-Router | routes (model, harness) pairs | +7.3 points routing accuracy over the best learned baseline | P |
| Anthropic advisor tool (beta, Apr 2026) | executor model consults Opus when needed (`max_uses` cap) | Sonnet + Opus advisor: +2.7 points SWE-bench Multilingual, -11.9 % cost per task; Haiku + Opus advisor: -85 % cost, about 29 % below Sonnet alone | V (claude.com "The advisor strategy") |
| Claude Code `opusplan` | Opus in plan mode, Sonnet for execution | anecdotal: -16 % in one test; quality mixed | A |
| Aider architect / editor | reasoning model plans, editor model edits | R1 + Sonnet 64 % polyglot SOTA at 14x less cost than o1; o1 + Sonnet no better than o1 alone | V |
| Block Goose | `GOOSE_LEAD_MODEL` plans, `GOOSE_MODEL` executes | no published numbers | docs |
| OpenRouter Auto | classifier into about 30 task types; picks models by community spend; `cost_tier` | no router fee; 5.5 % credit fee | V/A |
| GitHub Copilot Auto (GA 17 Jun 2026) | complexity + system health; may switch per response | 10 % discount; GitHub itself warns that a mid-conversation switch breaks the cache | V |
| NVIDIA LLM Router blueprint | Triton + task / complexity classifier, routes to NIMs | reference code, no coding results | V (GitHub) |
| LiteLLM proxy | not a quality router: fallbacks, load balancing, per-key budgets and budget fallbacks, spend logs | infrastructure | V (docs) |

### 4.2 Harnesses: what they converge on

| Harness | Multi-model use | Note |
| --- | --- | --- |
| Claude Code | main model + subagents (each with its own model and context) + small model for side calls; `opusplan`; advisor tool | subagents keep the parent's cache intact (A, from Anthropic docs) |
| Codex CLI, Gemini CLI | single main model + effort levels | GPT-5.5 leads Terminal-Bench in Codex |
| OpenHands | CodeAct loop, condenser; used as the fixed scaffold on vals.ai Vibe Code Bench | top scores there |
| mini-SWE-agent | about 100 lines, bash-only; standard fixed scaffold for DeepSWE, Vals and SWE-Verifier | matched or beat vendor harnesses (SWE-Serve: 75.5 % vs 73.6 % Codex, 69.8 % Claude Code) (P) |
| Aider | architect / editor, repo map, edit formats | proves the planner / editor split |
| Cline, Roo, Kilo | a model per mode (plan / act) | user-configured |
| Goose | lead / worker | config only |

*Inference:* they converge on these pieces:
- a simple tool loop (bash + read / edit / search)
- strong context gathering before the first edit
- tests as the verifier
- compaction
- subagents with their own context for side work
- a plan step for big work

The model choice is per role, not per turn.

### 4.3 Cost levers, with published savings

| Lever | Measured effect | Label |
| --- | --- | --- |
| Prompt caching (stable prefix: system prompt + tool definitions + repo map) | 98.6 % of input tokens cached in 600 trajectories; flat pricing overstates loop cost about 7x; cache reads 0.1x input (Anthropic 0.05x on some 5.5 models, A), DeepSeek hits about 1/50 | P / A |
| Never switch models mid-session | a switch costs about context x new input price x 1.25 (write), once per switch | A (several) |
| Planner / executor split | Aider R1 + Sonnet 14x cheaper than o1 at higher score; AgentBaton -66 % | V / P |
| Cascade with escalation on failure | SWE-Router -21 to -36 %; CodeRescue 35 % of always-escalate recovery cost | P |
| Verify with tests and lint before escalating | SWE-Verifier: selective checking +1.7 points at +9 % cost; uniform checking wastes money | P |
| Scout or retrieval handoff | Scrouting: about 1/5 cost per solve, driven by the handoff | P |
| Fewer turns (batch independent tool calls, read big file windows) | unpublished test run (section 4.4): a custom harness cost +46 % vs Claude Code on the same model and tasks, mostly from one tool call per reply and tiny read windows | test run, unpublished |
| Batch / Flex APIs | -50 % (OpenAI, Gemini) | V |
| Off-peak pricing | DeepSeek -50 % off-peak | A |
| Self-host vs API | on-prem shared GPU -40 % TCO, dedicated GPU +44 %; cached API effective $0.57/M; the on-prem open model needed far more fix commits (74.9 % vs 45.9 %) | P (2607.13080, single developer) |
| **Counter-evidence** | delegation **raised** cost in half the settings (TurnCost); direct frontier coding was cheaper per verified success than delegating to small quantized workers (P 2610.34241) | P |

### 4.4 Worked cost example: the same token profile repriced (*inference*)

Measured profile, per task:
- Source: an unpublished test run of Claude Code + Opus 5.5 on 12 SWE-bench Verified tasks (2 Dec 2026). Re-measure it with the project's own evaluation harness before relying on it.
- Input: **312k tokens**, of which 297k cache reads and 15k cache writes.
- Output: **3.7k tokens**.
- Cost: **$0.267**.

| Model on the same profile | Cost per task | vs Opus 5.5 |
| --- | --- | --- |
| Opus 5.5 ($4 / $0.40 read / $5 write / $20) | $0.27 | 1.0x |
| GPT-5.5 ($5 / $0.50 cached / $30) | $0.33 | 1.2x |
| Kimi K3 ($3 / $15, cache assumed 0.1x) | about $0.19 | 0.7x |
| Sonnet 5.5 ($2 / $0.20 / $2.50 / $10) | $0.13 | 0.5x |
| Gemini 3.5 Flash ($1.50 / $0.15 / $9) | $0.10 | 0.37x |
| DeepSeek V4.1 Flash or MiniMax M3 ($0.30 / $1.20) | $0.02 with cache; $0.10 without | 0.07-0.37x |
| DeepSeek V4.1 Flash on DeepInfra ($0.098 / $0.294) | $0.006-0.032 | 0.02-0.12x |
| Haiku 5.5 ($0.10 / $0.50, A) | about $0.007 | 0.03x |

Cost per task:

```
cost_task = sum over calls [ uncached_in * p_in + cache_write * p_write + cache_read * p_read + out * p_out ]
            + sandbox_hours * rate + verifier_calls
```

The dominant term is `cache_read`, which is roughly turns x context size. **The levers are, in order:**
1. a cheaper model per token
2. fewer turns
3. a smaller, stable context
4. no cache-breaking switches

Open models usually need more turns; assume 1.5-2x tokens until measured.

---

## 5. NVIDIA NIM and other free or cheap APIs for the MVP

**NVIDIA NIM (build.nvidia.com)**, all A unless marked:
- **Access:** a free NVIDIA Developer Program key and the OpenAI-compatible endpoint `https://integrate.api.nvidia.com/v1`.
- **Rate limits:** about 40 requests per minute per account. The credit system has ended, and there is no paid upgrade of the free limit.
- **Models with tool calling, reported in Nov 2026** (confirm with `GET /v1/models` on your key):
  - `z-ai/glm-5.3`, `z-ai/glm-5.3-flash`
  - `moonshotai/kimi-k3`: a reasoning model, so send `reasoning_content` and `tool_calls` back on every turn
  - `deepseek-ai/deepseek-v4.1-flash` (1M context)
  - `nvidia/nemotron-3-ultra-550b-a55b`
  - `nvidia/nemotron-3.5-lightning-30b-a3b`
- **Terms:** the NVIDIA API Trial Terms allow **trial, test and evaluation only, not production**. Data clauses conflict (no storage after a session vs use to improve products), so **send no confidential or client code**.
- **Self-hosted NIM containers:**
  - free for development on up to 16 GPUs
  - production needs NVIDIA AI Enterprise at **$4,500 per GPU per year or about $1 per GPU-hour** (V: NIM FAQ)
  - for self-hosting, plain vLLM or SGLang (Apache 2.0) avoid that licence

**How to use NIM in the MVP** (*inference*):
- Make NIM the **development and small-evaluation backend** for the open-executor role, in LiteLLM with an OpenAI-compatible `api_base` (LiteLLM also lists an NVIDIA NIM provider; check the prefix in its docs).
- At 40 RPM, run **at most 1-2 agent tasks at a time**. One agent step is about one request, so a 30-step task takes at least about 45 s of rate-limit time.
- Use the **same model IDs on a paid host** (DeepInfra, Together, Fireworks, OpenRouter, or the maker's API) for the larger evaluations and any production. Keep the role-to-provider mapping in the model registry, so moving is a config change.

**Other providers, Dec 2026** (most free tiers shrank in 2026; details and sources in `research_notes/N3_free_and_cheap_apis.md`):

| Provider | Usable free part now | Note |
| --- | --- | --- |
| OpenRouter `:free` models | 20 RPM; 50 requests/day, or 1,000/day after $10 of lifetime credit (V: FAQ) | some free providers log prompts; set a no-training filter |
| Groq | gpt-oss-120b: 30 RPM, 1,000 req/day, 200k tokens/day | models removed from free during 2026 |
| Google AI Studio | Flash / Flash-Lite with small quotas (daily compute quota since 13 May 2026) | free-tier prompts may be used to improve Google products |
| Cloudflare Workers AI | 10,000 Neurons/day (V) | gpt-oss-120b, Qwen2.5-Coder-32B |
| Cerebras | $5, 30-day trial only (since 16 Jul 2026) | - |
| Mistral | free API access ended about 5 Nov 2026 | Codestral being deprecated |
| Hugging Face Inference Providers | free monthly credits ended Oct 2026 | PRO $9/month includes $2 |
| GitHub Models | reportedly retired 30 Jul 2026 (unconfirmed) | - |
| Ollama Cloud | no free plan since about Oct-Nov 2026 | local Ollama stays free |
| Z.ai GLM Coding Plan | Lite $18/month (2,000 credits per 5 h) | made for coding tools; check whether its terms allow use inside your own product |

**MVP provider stack** (*recommendation*):

| Role | Development | Evaluation and pilot |
| --- | --- | --- |
| Planner / reviewer | Anthropic API (Opus 5.5) | same |
| Frontier executor | Sonnet 5.5; GPT-5.5 for terminal-heavy tasks | same |
| Open executor | NIM free (DeepSeek V4.1 Flash, GLM-5.3, MiniMax via any host) | DeepInfra (cheapest found), with Together or Fireworks as the fallback |
| Small utility | NIM `glm-5.3-flash` / `nemotron-3.5-lightning`, or Haiku 5.5 | same |
| Gateway | LiteLLM (fallbacks, budgets, spend logs) | same |

---

## 6. Recommended model for each subtask

These defaults are to be confirmed in the Phase 1 bake-off: 4 open candidates plus Haiku 5.5 and Gemini 3.5 Flash as cheap closed controls.

| Subtask | Default | Why | Escalate to |
| --- | --- | --- | --- |
| Intake and classification | rules + small model (GLM-5.3-Flash, Nemotron Lightning or Haiku 5.5) | cheap, fast; most of the signal comes from rules | - |
| Requirements to spec | **Opus 5.5** + human approval | highest effect, no reliable benchmark, open gap 12+ points on AA v5 | Fable 5.2 for very large or ambiguous specs |
| Plan and task list | **Opus 5.5** | capable-start pays off (AgentBaton, Aider); paid once per feature | - |
| Architecture, ADRs | **Opus 5.5** (+ GPT-5.5 second opinion for big systems) + human gate | decisions that are hard to undo | Fable 5.2 |
| Repo scouting and search | **DeepSeek V4.1 Flash** or Qwen3.8-27B + ripgrep / repo map | the scouted handoff is the lever (Scrouting) | - |
| Routine code and edits | **DeepSeek V4.1 Flash** or **MiniMax M3** + `str_replace` tool | near parity on function-level work; 10-40x cheaper | Sonnet 5.5 |
| Unit tests | open executor | mechanical once acceptance criteria exist | Sonnet 5.5 for the test strategy |
| Debugging | open executor, at most 2 attempts with stderr | CodeRescue | Sonnet 5.5, then Opus 5.5 |
| Terminal and devops | GLM-5.3 for routine work | Terminal-Bench gap about 15 points | **GPT-5.5** |
| Long context over 200k tokens | avoid with retrieval and subagents | degradation at long context | Sonnet / Opus 5.5 (1M) or DeepSeek V4.1 Flash (1M) |
| Review of risky diffs | **Opus 5.5** on the diff plus touched interfaces only | high effect, small context means low cost | - |
| Security | Semgrep / CodeQL + frontier review on findings | 38 % of AI code still vulnerable | - |
| Docs, commit and PR text, compaction | small model with a fixed template | low effect | - |

**Not recommended as cost savers:**
- **Kimi K3** ($3 / $15 reported): costs more than Sonnet 5.5.
- **Fable 5.2** as a default: 2.6x the cost of Opus 5.5 per AA task ($26.54 vs $10.04) for about +6 index points (65 vs 59).
- **Free tiers for anything confidential.**

---

## 7. Architecture

### 7.1 Components

| Component | Job | Phase 1 implementation |
| --- | --- | --- |
| Task intake | parse the request, classify the task type, estimate size, tag risks (auth, crypto, payments, migrations, concurrency, public API), decide whether a plan is needed | rules + small model; output is a JSON task record |
| Planner / architect | turn a spec into a plan: modules, interfaces, ADRs, a task list with acceptance criteria, risk tags, and "hard" flags | frontier session; writes `SPEC.md`, `PLAN.md`, `tasks.json` |
| Human gate | approve the spec, plan and ADRs before any code is written | CLI prompt or PR comment |
| Router | pick (model, budget) for each task; never switch inside a session | rule table (7.3), then learned in Phase 2 |
| Executor agents | do one task in one fresh session with a stable prefix | minimal tool loop (mini-SWE-agent style) |
| Tool layer + sandbox | bash, read (large windows), `str_replace` edit, ripgrep search, repo map, run tests; per-task container, network off by default | Docker; git worktree per task |
| Context / memory / retrieval | repo map (tree-sitter symbols), ripgrep, plan excerpt, notes file, compaction with a template (goal, constraints verbatim, decisions, files, test state, errors) | files on disk; embeddings only in Phase 2 |
| Verifier ladder | build, format/lint, type check, unit tests, acceptance tests, SAST, then LLM review (frontier only for risky or large diffs) | scripts per language |
| Escalation logic | on failure choose reflect (same session), replan (planner) or escalate (frontier executor, new session with handoff) | rules (7.3) |
| Handoff | the only thing that crosses sessions (template below), at most about 6k tokens | JSON + markdown |
| Telemetry | per call: model, provider, uncached / cache-read / cache-write / output tokens, cost, latency, tool errors. Per task: route, features, verifier results, escalations, outcome, cost | Postgres + OpenTelemetry GenAI spans to Langfuse |
| Evaluation harness | replay task sets under several configs; paired statistics | Docker runner + SWE-bench Pro / SWE-rebench / Harbor adapters + own tasks |
| Model registry | role to (provider, model id), prices, context, quirks (parsers, reasoning fields), licence, data policy, own eval scores, health | YAML in git (Phase 1), service (Phase 3) |

### 7.2 Data flow

```mermaid
flowchart TD
  U["Request / issue / spec"] --> I["Task intake: classify, size, risk tags"]
  I -->|"small and clear"| R["Router"]
  I -->|"new project, multi-module, ambiguous or risky"| P["Planner / architect (frontier session)"]
  P --> H{"Human gate: spec, plan, ADRs"}
  H -->|"approved"| Q["Task queue: tasks with acceptance criteria and tags"]
  H -->|"changes"| P
  Q --> R
  R -->|"routine"| X["Executor session (open model)"]
  R -->|"hard or risky"| F["Executor session (frontier model)"]
  X --> T["Tool layer + sandbox: bash, read, edit, search, tests"]
  F --> T
  T --> C[("Context: repo map, ripgrep, plan excerpt, notes")]
  X --> V["Verifier ladder: build, lint, types, tests, SAST, review"]
  F --> V
  V -->|"pass"| M["Commit on task branch + PR"]
  V -->|"fail"| E{"Escalation logic"}
  E -->|"reflect (try 2 of 2)"| X
  E -->|"escalate with handoff"| F
  E -->|"plan is wrong"| P
  X -.-> L[("Telemetry")]
  F -.-> L
  V -.-> L
  R -.-> L
  L --> EV["Evaluation harness + router training"]
  EV --> REG[("Model registry")]
  REG --> R
```

One task, step by step:
1. Intake writes a task record: type, size, risk, needs-plan.
2. A plan is made only for project or feature work, once per feature. It is cached and reused by every task.
3. The router picks a model and budget.
4. The executor runs in a fresh session. Its prefix is `system + tools + repo map + plan excerpt + task`, and stays byte-identical across tasks so the cache is reused.
5. The verifier ladder runs.
6. On a pass: commit and open a PR. On a fail: escalation logic.
7. Every call and outcome goes to telemetry.

### 7.3 Routing policy (Phase 1: rules; thresholds are starting assumptions to calibrate)

Signals:

| Signal | Source |
| --- | --- |
| task type | intake |
| risk tags | intake + plan |
| estimated files and modules touched | plan / scout |
| "hard" flag from the planner | plan |
| context tokens vs the model's effective window | executor |
| verifier verdict and error signature (normalised stderr) | verifier |
| attempts used | executor |
| steps without new test progress | executor |
| repeated identical tool calls | executor |
| tool-call parse errors | gateway |
| spend so far vs task budget | telemetry |

Routing rules:

```python
def route(task, state):
    if task.type in {"requirements", "plan", "architecture"}:
        return FRONTIER_PLANNER                                   # Opus 5.5
    if task.risk & {"auth", "crypto", "payments", "migration", "concurrency", "public_api"}:
        return FRONTIER_EXECUTOR.with_review(FRONTIER_REVIEWER)   # Sonnet 5.5 + Opus review
    if task.type in {"docs", "commit_msg", "summary", "classify", "compaction"}:
        return SMALL
    if task.type == "devops" and task.hard:
        return GPT_5_5
    if task.hard or task.est_files > 8 or task.cross_module:
        return FRONTIER_EXECUTOR
    return OPEN_EXECUTOR.with_budget(max_steps=40, max_attempts=2, max_usd=0.15)
```

Escalation rules (exact triggers):

| ID | Trigger | Action |
| --- | --- | --- |
| E1 | Verifier failed and the error signature is new, attempt < 2 | Reflect: same session, same model, stderr added (cheap: cache warm) |
| E2 | Same error signature twice, or 2 attempts used | Escalate: frontier executor in a new session with the handoff |
| E3 | Failure shows the plan is wrong (missing interface, contradicting acceptance criteria, design conflict) | Replan: planner session for this task only |
| E4 | Loop: same tool + arguments 3x, or 8 steps with no change in test results or files | Escalate |
| E5 | Budget: steps > 40, or spend > task cap | Escalate once; if the frontier also fails, stop and report to the human |
| E6 | Context > 60 % of the model's effective window after one compaction | Escalate to a 1M-context frontier model, or split the task |
| E7 | 2 or more tool-call parse errors in 10 steps | Switch provider or model for this role; mark the provider unhealthy in the registry |
| E8 | Any risk-tagged diff, or a diff over 400 lines | Mandatory frontier review of the diff before commit |
| Stop | Frontier executor failed twice | Stop and hand to a human with the full report; no infinite escalation |

Handoff template (the only thing that crosses a model switch):

```
task + acceptance criteria | plan excerpt | files touched + current diff | last verifier output (trimmed)
| approaches tried and why they failed | open questions
```

For long hard tasks, use **frontier-first, open-finish** (AgentBaton):
1. The frontier executor explores and diagnoses.
2. It writes a precise fix plan.
3. The open executor implements it, writes the tests and the docs, in a new session.

### 7.4 Quality and scalability gates (so cheap execution does not lower quality)

1. **Spec and plan approved by a human** before code. Acceptance criteria are written as tests.
2. **Interfaces and ADRs are fixed by the planner.** Executors may not change public interfaces without a replan.
3. **Verifier ladder on every task.** Coverage must not drop. Lint and type checks must be clean.
4. **SAST** (Semgrep / CodeQL) on every diff; the frontier reviews the findings.
5. **Frontier review** on risky or large diffs (E8). On a sample of 10 % of routine diffs, to measure the false-pass rate.
6. **Hidden checks in evaluation:** tests the agent never sees, to catch false passes. This matters most when open models write their own tests.

---

## 8. Three-phase plan

Effort assumes **2 engineers** (*assumption*: please correct, see section 12).

### Phase 1: MVP (about 6-8 weeks)

| Item | Content |
| --- | --- |
| Scope | Single-agent harness. Rule router across 3 roles: frontier planner/reviewer (Opus 5.5), frontier executor (Sonnet 5.5), open executor (bake-off winner). Docker sandbox. Verification by tests. Cost tracking. 100-task evaluation. |
| Components | intake (rules), planner, router (7.3), executor loop, tools (bash, read, `str_replace`, ripgrep, run tests), repo map, verifier ladder (lint, types, tests), escalation E1-E8, handoff, telemetry (Postgres), model registry (YAML), evaluation runner |
| Stack | Python 3.12, LiteLLM SDK (Anthropic, OpenAI, NIM, DeepInfra), Docker + git worktrees, tree-sitter, ripgrep, Postgres, pytest / ruff / mypy, eslint / tsc for JS/TS |
| Deliverables | CLI `agent run --task ...`; evaluation report comparing frontier-only, open-only and hybrid on the same 100 tasks; cost dashboard (SQL views) |
| Evaluation set | 40 SWE-bench Pro public (Python + JS/TS, Scale harness) + 20 SWE-rebench latest month + 20 Terminal-Bench 2.x (Harbor) + 20 own tasks (replayed merged PRs with hidden tests) |
| Success metrics | hybrid resolve rate at most 5 points below frontier-only (paired); cost per resolved task at most 50 % of frontier-only; tool-call error under 2 % of steps; escalation rate and frontier-token share reported; no secret leaves the sandbox |
| Risks | open-model tool-call failures (constrained decoding, pick hosts carefully); NIM 40 RPM slows evaluations (paid host for evaluations); weak tests give false passes (hidden tests, sampled review); evaluation spend (cap it, see section 9) |

### Phase 2: Optimise (about 8-10 weeks)

| Item | Content |
| --- | --- |
| Scope | Learned router from logged outcomes; planner/executor multi-agent; recovery router; selective verifier; cache-aware loop tuning; context management; 300-task evaluation |
| Components | **Router v2:** features = task embedding, repo stats, plan size and flags, scout output, first-K-turn trajectory features (SWE-Router). Model: gradient boosting, then a fine-tuned 2-4B classifier. Threshold set by conformal risk control (CodeRescue). **Recovery router:** reflect / replan / escalate. **Scout subagent:** sandbox-verified handoff (Scrouting). **Selective verifier** (SWE-Verifier pattern). **Frontier-first / open-finish handoff** (AgentBaton). Compaction v2. Batched tool calls and large read windows. Embeddings plus reranker for repos over 1,000 files, only if the evaluation shows a gain. |
| Stack | + LiteLLM proxy (budgets, fallbacks, spend), Langfuse (self-host) with OpenTelemetry GenAI spans, scikit-learn / LightGBM, a small fine-tune for the router |
| Deliverables | router v2 with an offline replay evaluation; A/B on 300 tasks; cost per resolved task per role; failure taxonomy |
| Success metrics | resolve rate non-inferior to frontier-only within 3 points (95 % CI); cost at most 35 %; cache-read share at least 85 % of input tokens; router AUC at least 0.75 for "open model will succeed within budget" |
| Risks | too little data to train (start with rules plus active logging; at least 1-2k labelled task outcomes); router overfits to benchmarks (hold out own tasks); cache savings lost through model switches (enforce session-per-model) |

### Phase 3: Scale (about 12-16 weeks)

| Item | Content |
| --- | --- |
| Scope | Parallel agents; self-hosted open models where use is high and steady; observability and security; large and multi-repo projects; continuous evaluation; a model registry that stays current |
| Components | **Scheduler:** parallel tasks from the plan graph, one worktree each, merge queue with re-verification. **Self-host:** vLLM / SGLang with constrained decoding for tool calls, autoscaling, shared GPUs. **Sandboxes:** E2B / Daytona (about $0.05 per vCPU-hour) or self-hosted Firecracker. **Security:** egress allowlist, secret scanning and redaction, protected paths, per-tenant isolation. **Multi-repo:** code graph, LSP, cross-repo search. **Continuous evaluation:** weekly fresh tasks plus own PR replays; canary evaluation before promoting a new model. **Registry service:** prices, health, scores. |
| Stack | Kubernetes, vLLM / SGLang, Langfuse / OpenTelemetry + Grafana, E2B or Firecracker, Postgres + object storage |
| Deliverables | parallel runs of 10+ tasks; self-host vs API cost report at measured use; weekly evaluation dashboard; onboarding of a new model within 1 day |
| Success metrics | throughput (tasks/hour) at the same quality; self-host cost per token below the hosted API at measured use (else stay on the API); no quality regression from model updates (canary gate) |
| Risks | self-hosting quality debt (the on-prem study saw more fix commits); GPU cost if use is low; merge conflicts in parallel work; licence terms of custom-licence models (Kimi K3, GLM-5.3, MiniMax) |

---

## 9. Evaluation plan: proving frontier-level quality at lower cost

1. **Configurations**, run on identical tasks with the same harness:
   - (A) frontier-only: Opus 5.5 plans and executes
   - (B) open-only
   - (C) hybrid
   - optional (D) Claude Code, as an outside reference
2. **Task sets:**
   - SWE-bench Pro public subset (Scale harness)
   - SWE-rebench latest month (contamination-free)
   - Terminal-Bench 2.x (Harbor)
   - DeepSWE subset for long-horizon work
   - **own tasks**: merged PRs replayed with hidden tests, plus 5-10 greenfield app specs graded by acceptance tests in the Vibe Code Bench style
   - Report by language and difficulty.
3. **Metrics:**
   - resolve rate
   - cost per task and **cost per resolved task**, cache-aware and from actual billed tokens
   - latency p50 / p90
   - escalation rate
   - frontier-token share
   - false-pass rate (own tests pass, hidden tests fail)
   - code-quality deltas: lint, complexity, duplication, coverage, SAST findings per 1k lines
4. **Statistics** (*inference*):
   - Paired design with a McNemar test on resolve differences, and a non-inferiority margin with a bootstrap CI.
   - With about 15 % discordant pairs, **about 90 paired tasks** detect a 10-point difference and **about 370** detect a 5-point difference (one-sided alpha 0.05, power 0.8).
   - Phase 1 (100 tasks) can only rule out large losses. Phase 2 needs 300 or more.
   - Run each configuration twice on a 20-task subset to measure run-to-run noise.
5. **Budget:**
   - The test run in section 4.4 cost **$0.27 per easy Verified task** on Opus 5.5.
   - Harder SWE-bench Pro and DeepSWE tasks cost about **$1-8** per frontier attempt (A).
   - A 100-task x 3-configuration round is likely **$150-600**. Set a hard cap and get approval before each round.
6. **Acceptance gate for the claim:**
   - The lower bound of the 95 % CI on (hybrid - frontier) resolve rate is at least -3 points.
   - Hybrid cost per resolved task is at most 35-40 % of frontier-only.
   - There is no rise in SAST findings or in the false-pass rate.

---

## 10. Risks and open questions

| Risk | Effect | Mitigation |
| --- | --- | --- |
| Hybrid costs more than frontier-only (cache loss, repair loops), as TurnCost and 2610.34241 found | the core claim fails | session-per-model, at most 2 cheap attempts, measure cost per *resolved* task, kill switch to frontier-only |
| False passes from weak tests | hidden quality debt | hidden tests in evaluation, frontier review sample, coverage and mutation checks |
| Open-model tool-calling and serving differences | broken loops | constrained decoding, right parsers, provider health in the registry |
| Benchmark numbers wrong or vendor-inflated | wrong model choice | own bake-off decides; section 11 checklist |
| Free-tier terms (NIM: trial only; data clauses) and data residency (e.g. DeepSeek API) | legal and confidentiality | free tiers for public code only; paid US/EU hosts or self-host for private code |
| Custom licences (Kimi K3, GLM-5.3, MiniMax M3) | commercial limits | prefer MIT / Apache (DeepSeek, Qwen) by default; legal review before self-hosting others |
| Monthly model churn | stale routing | registry + continuous evaluation + canary gate |
| Benchmarks do not predict productivity (2611.23216) | wrong success signal | own tasks and real usage metrics carry the most weight |

**Not covered, or too thin:**
- tau2-bench 2026 data.
- Independent SWE-bench Pro scores for open models.
- Kimi and MiniMax coding-plan prices.
- Self-hosting throughput (tokens/s per GPU) for DeepSeek V4.1 Flash and MiniMax M3.
- OpenHands condenser details.
- Langfuse and OpenTelemetry specifics.
- Official code-review leaderboards.
- Every A-labelled number still needs a primary-page check.

---

## 11. Check before committing money (primary pages)

1. Anthropic pricing page: Opus / Sonnet / Haiku 5.5 and Fable 5.2 prices and cache multipliers (Haiku 5.5's $0.10 / $0.50 is decisive).
2. OpenAI GPT-5.5 and Google Gemini 3.5 Flash pricing pages.
3. DeepSeek API pricing (V4.1 Flash, off-peak, cache); DeepInfra / Together / Fireworks model pages.
4. NVIDIA: `GET https://integrate.api.nvidia.com/v1/models` with your key; the rate limit in the dashboard; the NVIDIA API Trial Terms PDF.
5. OpenRouter FAQ limits; Groq and Google AI Studio quota pages for your own project.
6. Scale SWE-Bench Pro leaderboard; SWE-rebench; Terminal-Bench (tbench.ai); vals.ai Vibe Code Bench; DeepSWE leaderboard.
7. Licences on Hugging Face: MiniMax M3, Kimi K3, GLM-5.3, DeepSeek V4.1 Flash, Qwen3.5 / 3.8.

---

## 12. Constraints to fill in (assumptions used above)

| Constraint | Assumed | Changes if different |
| --- | --- | --- |
| Budget | under $1,000 per month for API + evaluations in Phase 1; at most $0.15 average per routine task | the router thresholds and evaluation size |
| Hosting | hosted APIs in Phases 1-2; self-host only in Phase 3 | the open-model shortlist and licence checks |
| Languages / project types | Python and TypeScript backends and web apps | the evaluation sets and verifier ladder |
| Team and timeline | 2 engineers; MVP in 6-8 weeks | phase lengths |
| Code confidentiality | public or synthetic code on free tiers; private code only on paid hosts with no-training terms | provider stack |

---

## 13. Sources (read 7 Dec 2026 through search summaries unless marked)

Unpublished test run (test data, not included in this folder): 12 SWE-bench Verified tasks, Claude Code + Opus 5.5 compared with a custom harness on the same model, 2 Dec 2026.

Traced to their public sources on 7 Dec 2026:
- Behavioral drivers of coding-agent success (rho = +0.68 for delaying the first edit): https://arxiv.org/abs/2604.02547
- SWE-Bench Pro paper (Scale AI; failure modes of Claude Sonnet 4): https://arxiv.org/abs/2509.16941
- Terminal-Bench 2.0 leaderboard (GPT-5: Codex CLI 49.6 %, Terminus 2 35.2 %): https://www.tbench.ai/leaderboard/terminal-bench/2.0 ; ICLR 2026 paper: https://proceedings.iclr.cc/paper_files/paper/2026/file/444a3737adaee10d86ad2ef5f74468e6-Paper-Conference.pdf

Leaderboards and benchmarks:
- Scale SWE-Bench Pro: https://labs.scale.com/leaderboard/swe_bench_pro
- vals.ai SWE-bench: https://www.vals.ai/benchmarks/swebench
- vals.ai Terminal-Bench 2: https://www.vals.ai/benchmarks/terminal-bench-2
- vals.ai LiveCodeBench: https://www.vals.ai/benchmarks/lcb
- vals.ai Vibe Code Bench: https://vals.ai/benchmarks/vibe-code ; https://www.vals.ai/benchmarks/vibe-code-v1-1
- llm-stats SWE-bench Verified: https://llm-stats.com/benchmarks/swe-bench-verified
- benchleader Terminal-Bench 2: https://www.benchleader.com/benchmarks/terminal_bench_2
- llmlearner Terminal-Bench 2: https://llmlearner.com/rankings/terminalbench-2
- codesota Terminal-Bench 2: https://www.codesota.com/benchmark/terminal-bench-2
- benchlm SWE-rebench: https://benchlm.ai/benchmarks/swe-rebench
- benchlm LiveCodeBench v6: https://benchlm.ai/benchmarks/livecodebench-v6
- Berkeley BFCL: https://gorilla.cs.berkeley.edu/leaderboard.html
- SWT-bench: https://swtbench.com/
- Aider leaderboards: https://aider.chat/docs/leaderboards ; https://gildhq.com/research/aider-polyglot-leaderboard
- DeepSWE: https://deepswe.datacurve.ai/ ; https://arxiv.org/abs/2607.07946
- OpenAI, why Verified was dropped: https://openai.com/index/why-we-no-longer-evaluate-swe-bench-verified/
- Vibe Code Bench paper: https://arxiv.org/abs/2603.04601
- Code-quality review: https://arxiv.org/pdf/2610.38977
- Artificial Analysis v5 coverage: https://cybernews.com/ai-news/artificial-analysis-leaderboard-update-open-weight-ai-ranking-hit/ ; https://www.trendingtopics.eu/artificial-analysis-index-v5-open-weight-models/

Models and prices:
- OpenAI GPT-5.5: https://openai.com/index/introducing-gpt-5-5/
- Claude 5.5 family: https://claudefa.st/blog/models/claude-sonnet-vs-opus ; https://caylent.com/blog/claude-haiku-5-5-stronger-capabilities-and-lower-prices ; https://hokai.io/hub/models/claude-opus-5.5
- Fable 5.2: https://computingforgeeks.com/claude-fable-5-2-released-features-benchmarks/ ; https://llm-stats.com/models/claude-fable-5-2
- Gemini 3.5 Flash: https://tokencost.app/blog/gemini-3-5-flash-pricing ; https://www.datallmlab.com/blog/gemini-3-5-flash-review.html
- DeepSeek pricing: https://benchlm.ai/deepseek/api-pricing ; https://www.morphllm.com/deepseek-v4 ; https://recipes.vllm.ai/deepseek-ai/DeepSeek-V4-Flash
- Qwen3.5: https://huggingface.co/Qwen/Qwen3.5-397B-A17B
- Kimi K3: https://www.morphllm.com/kimi-k3 ; https://roo.beehiiv.com/p/kimi-k3-open-weights-license-benchmarks
- GLM-5.3: https://www.morphllm.com/glm-5-3 ; https://kingy.ai/blog/glm-5-3-specs-benchmarks-api-how-to-use/
- MiniMax: https://www.morphllm.com/minimax-m3 ; https://artificialanalysis.ai/models/minimax-m2-5
- Small open models: https://www.spheron.network/blog/best-self-hosted-llm-for-coding-in-2026-k3-vs-v4-vs-qwen3-8-27b/ ; https://www.morphllm.com/best-open-source-coding-model-2026
- Host prices: https://getoffgridai.co/articles/together-ai-vs-fireworks-vs-deepinfra-in-2026-open-model-prices-per-million-tokens/
- Caching: https://www.requesty.ai/blog/cache-read-price-comparison-across-providers ; https://www.morphllm.com/prompt-caching

Routing and harness papers:
- RouteLLM: https://arxiv.org/abs/2406.18665 ; https://lmsys.org/blog/2024-07-01-routellm/ (2024, older than 6 months)
- SWE-Router: https://arxiv.org/html/2607.00053v1
- Scrouting: https://arxiv.org/abs/2608.04804
- AgentBaton: https://arxiv.org/abs/2610.35959
- CodeRescue: https://arxiv.org/abs/2607.19338
- SWE-Verifier: https://arxiv.org/abs/2610.30284
- HM-Router: https://arxiv.org/abs/2609.32213
- TurnCost: https://arxiv.org/abs/2610.15093
- Engineering Reliable Coding Agents: https://arxiv.org/pdf/2608.13867
- Inference economics: https://arxiv.org/abs/2607.13080
- Pairing Matters: https://arxiv.org/abs/2610.32131
- Beyond Benchmarks: https://arxiv.org/abs/2610.34241
- Higher-scoring models: https://arxiv.org/abs/2611.23216
- Mythical model switch: https://matthewkruczek.substack.com/p/the-mythical-model-switch-why-swapping ; https://www.shiftcc.app/blog/switching-models-mid-session-breaks-prompt-cache/
- Advisor strategy: https://claude.com/resources/articles/the-advisor-strategy
- Aider architect: https://aider.chat/2024/09/26/architect.html ; https://aider.chat/2025/01/24/r1-sonnet.html (older than 6 months)
- opusplan: https://panjas.com/blog/2026-07-29/plan-with-opus-implement-with-sonnet
- Copilot Auto: https://github.blog/changelog/2026-06-17-auto-mode-in-copilot-chat-available-for-all-users/
- OpenRouter Auto: https://openrouter.zendesk.com/hc/en-us/articles/47463293706395-What-is-the-Auto-Router-and-how-does-it-choose-a-model
- NVIDIA LLM Router: https://github.com/NVIDIA-AI-Blueprints/llm-router
- LiteLLM budgets: https://docs.litellm.ai/docs/proxy/budget_fallbacks
- Harbor: https://github.com/harbor-framework/harbor
- Tool calling: https://www.ubicloud.com/blog/fixing-tool-call-accuracy-in-vllm ; https://fireworks.ai/blog/best-llms-for-coding

Free and cheap APIs:
- NVIDIA NIM: https://mvalentsev.github.io/awesome-free-ai-coding/providers/nvidia-nim/ ; https://docs.api.nvidia.com/nim/docs/faq ; https://forums.developer.nvidia.com/t/clarification-on-trial-api-use/334275
- OpenRouter: https://openrouter.ai/docs/faq
- Groq: https://fireplexity.org/groq-free-tier/
- Cerebras: https://continuumcode.ai/guides/free-llm-api/
- Gemini: https://agentdeals.dev/gemini-api-pricing-2026
- GitHub Models: https://freellmapi.co/free-github-models-api
- Mistral: https://agentdeals.dev/mistral-api-pricing-2026
- Hugging Face: https://klymentiev.com/blog/huggingface-inference-api
- Cloudflare: https://developers.cloudflare.com/workers-ai/platform/pricing/index.md
- Ollama: https://agentdeals.dev/vendor/ollama-cloud
- GLM plan: https://costgoat.com/pricing/glm
- Sandboxes: https://northflank.com/blog/ai-sandbox-pricing

Quality:
- Veracode: https://www.businesswire.com/news/home/20261029954519/en/Veracode-Finds-First-Meaningful-Gain-in-AI-Code-Security-Since-2025-as-Average-Pass-Rate-Hits-62
- METR: https://metr.org/blog/2026-11-20-q4-2026-capability-update/
- Spec-driven development: https://arxiv.org/html/2608.25202v5 ; https://arxiv.org/html/2611.05094
- CRBugBench: https://arxiv.org/pdf/2610.13668
- Kodus: https://kodus.io/en/open-source-llms-for-code-review/
- Grep vs vectors: https://tandemly.ai/research/grep-vs-vectors-agentic-search
- Embeddings: https://openrouter.ai/blog/insights/best-embedding-models-2026/
- Fast apply: https://www.morphllm.com/fast-apply-model
