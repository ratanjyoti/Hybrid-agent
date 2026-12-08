# N2 - Benchmarks per subtask, and routing evidence (raw notes, 7 Dec 2026)

Method as N1 (web search extended, snippets; labels V vendor, I independent, P paper/preprint, A aggregator/blog).

## Benchmark health (what still means something in Dec 2026)

| Benchmark | Status Dec 2026 | Evidence |
| --- | --- | --- |
| SWE-bench Verified (500 Python issues) | SATURATED + contaminated. OpenAI stopped reporting it (23 Feb 2026): contamination, 59.4 % of 138 audited o3 failures were test flaws; vals.ai top 97.0 % (Opus 5, 1 Sep 2026), archived as saturated; co-creator: "saturated at 93.9 %"; models recall file paths (up to 76 %) | P/V: openai.com/index/why-we-no-longer-evaluate-swe-bench-verified (snippet); arXiv 2610.38977 review |
| SWE-bench Pro (Scale; 1,865 tasks, public/commercial/held-out, multi-language, long patches) | Still discriminates: best independent public-set 61.5 % (Muse Spark 1.1). Vendor-run numbers much higher (Opus 5.5 89.9 % V) => scaffold-dependent | I: labs.scale.com leaderboard (snippet) |
| SWE-rebench (Nebius, fresh monthly tasks) | Contamination-resistant; shows vendor-vs-fresh gaps (Qwen3.6-27B 77.2 % Verified V vs 31.2 % fresh) | A (benchlm 27 Nov 2026), snippet |
| Terminal-Bench 2.0 / 2.1 / 3.0 | Active. 2.0 top ~82-85 % (GPT-5.5) on best harness, ~73 % on fixed Terminus 2; 3.0 exists (GLM-5.3 28.3) => 2.x approaching saturation for frontier | I/A |
| LiveCodeBench v6 | SATURATED at top (vals.ai stopped running it; top cluster ~90-93 %) | I: vals.ai (snippet) |
| LiveCodeBench Pro | last public set Jul-Sep 2025: stale | P review |
| BigCodeBench | NOT saturated (~60 % frontier vs 97 % human baseline) | P review |
| Aider Polyglot (225 Exercism, 6 langs, edit formats) | Official board last major update ~Nov 2025 (GPT-5 high 88 %, $29/run; DeepSeek-V3.2-Exp 74.2 % for $1.30) - near saturation, stale | A (gildhq, steel.dev) |
| BFCL v4 (function calling) | Official board last updated 16 Dec 2025 (GLM-4.6 72.4, Gemini-3-Pro-Preview 72.5); 2026 entries only on aggregators | I: gorilla.cs.berkeley.edu (snippet) |
| tau2-bench | no 2026 data found in search | gap |
| SWT-bench (test generation from issues) | Active: Bugstack (Sonnet/Opus 5.5) 91.5 %, Claude Code + Opus 5.5 87.8 % (Verified, unit-test mode) => near saturation for frontier | I: swtbench.com (snippet) |
| TestSuiteBench (2610.13065) | new: agents struggle to build strong suites from specs alone | P |
| Code review: CRBugBench (2610.13668, 1,800 tasks, 5 langs); Kodus open-LLM review bench (121 bugs) | Active, low scores: Kodus recall leader Kimi K3.1 Pro 68.6 %, Opus 5.5 42.2 % (vendor-run bench) | P / A |
| Long context code: LongCodeBench (1M), LoCoBench(-Agent), RepoQA, RepoProbe (2608.04783) | Mostly 2025 data; 2026 follow-ups show drops with shuffled options | P |
| Whole web app: Vibe Code Bench (100 specs, 964 browser workflows) | v1 paper: best 61.8 % (GPT-5.3-Codex); vals.ai v1.1.1 (3 Dec 2026): Fable 5.2 (OpenHands) 83.5 %, Sonnet 5.5 80.9 %; harness swing huge (Sonnet 4.6 in Claude Code 55.8 % on v1.1) | P + I (vals.ai, snippet) |
| DeepSWE v1.1 (2607.07946, original long-horizon tasks), FrontierSWE, FrontierCode 2.0 (AA private) | New long-horizon/original-task benchmarks of 2026; vendor tables use them | P/V |

## Routing and cascades: measured results

| Work | Setting | Result | Label |
| --- | --- | --- | --- |
| RouteLLM (LMSYS, ICLR 2025) | single-turn chat, GPT-4 vs Mixtral | up to 85 % cost cut at 95 % GPT-4 quality on MT-Bench; 45 % MMLU, 35 % GSM8K; paper: ">2x" | P (lmsys blog, arXiv 2406.18665) |
| SWE-Router (2607.00053, ICML 2026) | multi-turn SWE; start weak, decide after K exploratory turns using the partial trajectory | -39.9 to -59.7 % input tokens, -21.1 to -35.9 % total cost on Verified, most of strong model's resolve rate kept; cache-UNAWARE accounting | P (numbers via TurnCost summary) |
| Scrouting / SuperScout (2608.04804) | 7B searcher scouts repo, sandbox-verified handoff, router to 4 frontier fixers | 159/266 vs 158 best single model on SWE-bench Pro Python slice at ~1/5 cost per solve; BUT "always cheapest fixer + handoff" ties the router => the scouted handoff drives the gain | P |
| AgentBaton (2610.35959, NVIDIA research) | one handoff inside a long task; Qwen3.5-2B detector; Terminal-Bench 2.1 + DeepSWE | -65.9 % API cost across 11 pairs; vs MTRouter: -46.7 to -86.6 % cost at equal/better accuracy; CAPABLE->EFFICIENT (strong starts, cheap finishes) works better than the reverse; handoff at 27-41 % of trajectory (DeepSWE), 56-69 % (Terminal-Bench) | P |
| CodeRescue (2607.19338) | after a cheap attempt fails: reflect / replan / escalate, router uses problem + execution verdict + stderr; conformal budget control | beats always-escalate solve rate at 35 % of its recovery cost (GPT-5.4-nano/GPT-5.4); Qwen3.5-4B router, 4,656 labelled recoveries | P |
| SWE-Verifier (2610.30284) | 4B verifier scores proposed actions, samples alternatives only when low | MiniMax-M2.7 75.5 -> 77.2 % at 1.09x cost (3.4 % steps verified); DeepSeek-V4-Flash 72.6 -> 74.3 % at 1.13x; uniform verification adds cost without consistent gain | P |
| HM-Router (2609.32213) | route (model, harness) pairs jointly; 1,648 queries, 293 routes | +7.3 pts routing accuracy over best learned baseline, wins at all 7 budgets | P |
| TurnCost (2610.15093) | 600 trajectories (OpenHands, SWE-agent x Qwen3.5-122B-A10B, MiniMax-M2.5) | 98.6 % of input tokens served from prefix cache; flat pricing overstates loop cost ~7x; delegation to cheaper model INCREASES cost in half the settings | P |
| Engineering Reliable Coding Agents (2608.13867) | review | cheap model + repeated repair/review can cost more per accepted result than strong model up front; generalised cheapest-sufficient routing "directional" | P |
| Inference Economics (2607.13080) | 1 developer, 2x28 days, cloud API vs on-prem open model | cache hit 99.3 % -> API effective $0.57/M < on-prem $2.83/M amortised; shared GPU on-prem 40 % cheaper TCO, dedicated 44 % dearer; on-prem fix-commit ratio 74.9 % vs 45.9 % (more defect repair) | P |
| Pairing Matters (2610.32131) | 6 harnesses x 3 light models (Qwen3-Coder-Next, GLM-4.7-Flash, Devstral-Small), 100 Verified tasks | performance depends on the PAIR; harness alone moves up to ~44 pts (newsletter figure, unverified) | P |
| Aider architect/editor | o1-preview + DeepSeek/o1-mini editor 85 % (old bench) vs Sonnet alone 84 %; R1 + Sonnet 64 % polyglot SOTA at 14x less cost than o1; o1 + Sonnet no better than o1 alone | V (aider.chat) |

## Cache and model switching (decisive for router design)
- Model is part of the prompt-cache key (Anthropic docs, via mindstudio/shiftcc snippets): switching model mid-session
  re-writes the whole context at write price (~1.25x input) and loses the ~90 % read discount; GitHub says the same for
  Copilot Auto ("switching mid-conversation breaks that cache, which can cost more than the routing change saves").
- Subagents / separate sessions per model keep the parent cache intact (Anthropic docs via snippet).
- => Route per TASK or per SUB-TASK in a fresh context (subagent with a compact handoff), not per turn inside one
  long conversation. Escalation = new context seeded with a structured handoff (AgentBaton, Scrouting).

## Product routers
- OpenRouter Auto: classifier into ~30 task types, picks from models with most community spend for that type
  (trailing 7 days); cost_tier knob; billed at served model's price, no router fee; 5.5 % credit fee (A).
- GitHub Copilot Auto (GA 17 Jun 2026): complexity + system health; may switch model per response; 10 % discount;
  some enterprises turned it off by default (Michelin blog) (V/A).
- Cursor Auto: per-request classifier only with Cursor Router (Teams/Enterprise) (A).
- NVIDIA LLM Router blueprint: Triton + prompt task/complexity classifier (task_router / complexity_router policies),
  downstream NIMs; v2 experimental intent routing with Qwen 1.7B (V, GitHub; blog ~2025, check current README).
- Not Diamond, Martian: commercial learned routers; pricing not public (A).
