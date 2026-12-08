# N1 - Model scores and prices (raw research notes, 7 Dec 2026)

Method: web search (mode extended) on 7 Dec 2026. "snippet" = read through the search tool's summary of the page,
not the page itself (no page-fetch tool was available). Every number is
labelled V = vendor-reported, I = independent leaderboard, A = aggregator/blog (secondary). Treat A as unverified.

## Frontier (closed) models

| Model | Price in / out per 1M (cache read) | Key coding scores | Label / source (date) |
| --- | --- | --- | --- |
| Claude Fable 5.2 (released 9 Nov 2026) | $8 / $40 (cache read $0.20); fast mode $16 / $80 | FrontierCode 2.0 49.1 % (Opus 5.5 45.5 %); AA Intelligence Index #1 (65 at max effort, $26.54 per index task vs Opus 5.5 $10.04 at 59) | V via A: computingforgeeks, llm-stats, swfte (Nov 2026), snippet |
| Claude Opus 5.5 | $4 / $20 (cache read $0.40, write $5) | SWE-bench Pro 89.9 % (Anthropic system card, vendor scaffold); SWE-bench Multilingual 93.9 % | V via A (hokai, claudefa.st), snippet |
| Claude Sonnet 5.5 | $2 / $10 | SWE-bench Pro 81.3 %; Multilingual 90.3 % | V via A (claudefa.st, atomicagent), snippet |
| Claude Haiku 5.5 | $0.10 / $0.50 up to 100k prompt; $0.50 / $2.50 above | SWE-bench Multilingual 83.7 % | V via A (Caylent), snippet |
| GPT-5.5 (OpenAI, launched ~Apr 2026) | $5 / $30 (cached $0.50); Batch/Flex 50 %; Priority 2.5x; Pro $30 / $180 | Terminal-Bench 2.0 82.7 % (V), 82.0 +/- 2.2 official board; SWE-bench Pro 58.6 % (V) | V: openai.com/index/introducing-gpt-5-5 (snippet); I: tbench board via codesota |
| GPT-6 "Astra"/"Sol" | $10 / $50 (one aggregator only) | AA Index v5: 57 (2nd) | UNVERIFIED - one aggregator; not used for decisions |
| Gemini 3.5 Flash | $1.50 / $9 (cached $0.15); batch 50 % | SWE-bench Pro 55.1 % (V, Google harness); Terminal-Bench 2.1 76.2 % (V); SWE-bench Verified 78.8 % on vals.ai (I) | V/I via A (tokencost, datallmlab), snippet |
| Gemini 3.5 Pro | no confirmed release/price found | - | gap |

Independent boards (all snippet):
- Scale SWE-Bench Pro public set (labs.scale.com/leaderboard/swe_bench_pro): Muse Spark 1.1 61.5 +/- 3.1, gpt-5.4 (xHigh) 59.1 +/- 3.6, Claude Opus 4.6 (thinking) 51.9 +/- 3.6. Independent, fixed scaffold. Vendor numbers for newer models (e.g. Opus 5.5 89.9 %) are far above any independently measured Pro result -> treat vendor Pro scores as scaffold-specific.
- Vals.ai SWE-bench Verified (mini-SWE-agent harness, 1 Sep 2026): Claude Opus 5 97.0 %, DeepSeek V4 Pro 96.4 %, GPT-5.6 Sol 96.2 %. => Verified is saturated at the top (95-97 %): it no longer separates frontier models.
- Terminal-Bench 2.0: GPT-5.5 ~82-85 % on best harnesses (benchleader 84.7 %, 1 Dec 2026), Claude Opus 4.7 80.2 %; on the fixed Terminus 2 harness (vals.ai, 4 Jun 2026) GPT-5.5 73.2 %, Opus 4.8 70.0 %. Open: Qwen3.5-397B 52.5, MiniMax M2.5 51.7 (llmlearner).
- Artificial Analysis Intelligence Index v5 (~late Oct 2026): ~60 % private test sets; added FrontierCode 2.0 and Terminal-Bench-Science. Opus 5.5 58, gap frontier vs best released open weights widened (open best 32 for DeepSeek V4.1 Flash / GLM-5.3 at max; Kimi K3.1 Pro 46 but weights status disputed). Sources: cybernews, trendingtopics (snippet).
- Open models lag the closed frontier by ~2-5 months (HF report cited by substack; snippet) - inference: the lag is larger on long-horizon agentic tasks than on Verified.

## Open-weight models

| Model | Size (total / active) | Licence | Coding scores | Price (hosted) | Label / source |
| --- | --- | --- | --- | --- | --- |
| DeepSeek V4 Pro / V4.1 Flash | (size not captured) | MIT | Verified 80.6 % (Pro, model card) / 79.0 % (Flash); Vals Verified 96.4 % for V4 Pro 0813 (mini-SWE-agent) | Pro $1.32 / $3.96 peak since 16 Aug 2026, off-peak 50 %; V4.1 Flash ~$0.30 / $1.20 | V + A (benchlm pricing Dec 2026, morph), snippet; prices conflict between sources |
| Kimi K3 (weights 27 Jul 2026) | 2.8T / 104B, 1M ctx | Kimi K3 License (custom; reports of a revenue gate - unresolved) | FrontierSWE 81.2 (Fable 5: 86.6); Terminal-Bench 2.1 88.3 (V); AA Index 44 | $3 / $15 (one source) | V via A, snippet |
| GLM-5.3 (Z.ai, ~Aug 2026) | 753B (FP8 repo); Flash variant exists | custom GLM-5.3 License: commercial OK with attribution; MaaS >$10B revenue needs review (GLM-5.2 was MIT) | Terminal-Bench 2.1 88.2 (V); DeepSWE v1.1 66.9; AA Index 45 / 32 (v5, max) | "~1/5 of Kimi K3" (no figure) | V via A, snippet |
| Qwen3.5-397B-A17B | 397B / 17B, 262k (Plus hosted: 1M) | Apache 2.0 | Verified 76.4 (Qwen scaffold), Multilingual 69.3, Terminal-Bench 2.0 52.5, LiveCodeBench v6 83.6 | DeepInfra FP8 (price not captured) | V (HF model card via snippet) |
| Qwen3.8-Max | closed? (listed as best open on Pro by one source) | ? | SWE-bench Pro 67.7 % (V) | - | A, unverified |
| MiniMax M3 (Jun 2026) | 428B / 23B, 1M ctx | modified MIT or community licence (conflict) | SWE-bench Pro 59.0 % (V), Verified 80.5 %, Terminal-Bench 2.1 66.0 % | $0.30 / $1.20 | V via A |
| MiniMax M2.5 (Feb 2026) | 230B / 10B | open | Verified 80.2 % (V) | $0.30 / $1.20 (AA) | AA page (I for price) |
| Beam 1.0 (Reflection AI) | ? | open | Verified 81.6 %, top open on llm-stats | ? | A |
| Qwen3.8-27B (Aug 2026) | 27B dense, ~15 GB INT4 (fits 24 GB GPU) | Apache 2.0 | SWE-bench Pro 61.7 % (V); LiveCodeBench 90.3 % | self-host | A |
| Qwen3.6-27B / 35B-A3B | 27B / 35B-3B | Apache 2.0 | Verified 77.2 % (V); SWE-rebench fresh 31.2 % / 24.7 % (I) => big vendor-vs-fresh gap | self-host | A |
| Devstral Small 2 | 24B dense | Apache 2.0 | Verified 68.0 % (V) | self-host, RTX 4090 / 32 GB Mac | A |
| Qwen3-Coder-Next | 80B / ~3B | Apache 2.0 | Verified 70.6 % (V); ~46 GB at 4-bit | self-host | A |
| Qwen3-Coder-30B-A3B | 30B / 3B | Apache 2.0 | Verified 50.3 % | 24 GB GPU | A |

SWE-rebench (fresh, contamination-resistant; benchlm snapshot 27 Nov 2026, 13 models): Claude Opus 4.6 65.3 %,
GLM-5 62.8 %, GLM-5.1 62.7 %, DeepSeek V3.2 60.9 %, Qwen3.5-27B 58.9 %, GLM-4.7 58.7 %, Kimi K2.5 58.5 % (A, snippet).
=> On fresh tasks the best open models sit within a few points of an older frontier model; newer frontier models are
not in that snapshot.

## Reading (inference)
- Verified is saturated (95-97 % at the top on vals.ai) and contaminated: use SWE-bench Pro (Scale board),
  SWE-rebench and Terminal-Bench 2.x for decisions; Verified only as a smoke test.
- Vendor numbers on Pro/Terminal-Bench for new models (Opus 5.5 89.9 % Pro) are 25-30 points above the best
  independently measured scores; never mix them in one ranking.
- Price spread: Fable 5.2 output $40 vs DeepSeek V4.1 Flash / MiniMax M3 output ~$1.20 = ~33x; Opus 5.5 vs M3 = ~17x.
