# N3 - Free and cheap model APIs for the MVP, NVIDIA NIM first (raw notes, 7 Dec 2026)

Method as N1. Almost all free-tier facts come from secondary pages (snippets). The trend is clear and consistent:
**in 2026 most free tiers shrank or ended**. Re-check every limit in your own account before relying on it.

## NVIDIA NIM / build.nvidia.com

| Item | Finding | Label / source |
| --- | --- | --- |
| Access | Free NVIDIA Developer Program key; OpenAI-compatible endpoint `https://integrate.api.nvidia.com/v1`; models marked "Free Endpoint" | A (several guides, Nov 2026, e.g. mvalentsev awesome-free-ai-coding "verified 2026-11-02") |
| Limits | ~40 requests/min per account on most models; no per-token billing; the credit system ended (~Sep 2025 forum statement); no official way to raise the free limit; one unconfirmed 10,000 req/day cap | A + forum via snippet |
| Models (leads, confirm with `GET /v1/models`) | z-ai/glm-5.3 (1M ctx, tool calls), z-ai/glm-5.3-flash, moonshotai/kimi-k3 (reasoning model: send back reasoning_content + tool_calls), deepseek-ai/deepseek-v4.1-flash (1M ctx, tool calls), nvidia/nemotron-3-ultra-550b-a55b, nvidia/nemotron-3.5-lightning-30b-a3b; Qwen3-Coder-480B possibly dropped; MiniMax M2.7 and gpt-oss-120b listed in older guides | A, unverified |
| Terms | NVIDIA API Trial Terms of Service: trial / testing / evaluation only, NOT production (forum quotes sections 1.2, 1.4); data: NVIDIA says it does not store user content after a session (s.2.4), but a forum thread cites s.3.3(iv) use to improve products => do not send confidential code | forum + comparison page via snippet |
| Self-hosted NIM containers | Free for research/dev/test for Developer Program members, up to 16 GPUs; production needs NVIDIA AI Enterprise: $4,500 per GPU per year or ~$1 per GPU-hour in cloud; 90-day evaluation licence | V: docs.api.nvidia.com/nim/docs/faq (snippet) + A |
| LLM Router blueprint | github.com/NVIDIA-AI-Blueprints/llm-router: Triton, task/complexity classifier policies, downstream NIMs; v2 experimental (Qwen 1.7B intent router) | V (GitHub, older) |

**Use in the MVP (inference):** NIM is the best free source of large open models with tool calling (GLM-5.3, Kimi K3,
DeepSeek V4.1 Flash) for development and evals; 40 RPM is enough for 1-3 concurrent agent runs (an agent step is
~1 request; a 30-step task at 40 RPM takes >= 45 s of rate-limit time). It cannot be the production path (trial terms).
Production = the same open models on a paid host (DeepInfra / Together / Fireworks / the maker's API) or self-host
with vLLM/SGLang (free licence) instead of NIM containers (paid licence in production).

## Other providers (Dec 2026)

| Provider | Free part now | Paid price notes | Data / terms | Label |
| --- | --- | --- | --- | --- |
| OpenRouter | `:free` models: 20 req/min; 50 req/day, 1,000 req/day after >= $10 lifetime credit purchase; failed calls count | pass-through model price; 5.5 % credit fee ($0.80 min); BYOK 5 % after free allowance | free models' providers may log prompts: check per-provider policy, use "no training" filter | V: openrouter.ai/docs/faq (snippet) |
| Groq | gpt-oss-120b: 30 RPM, 1,000 RPD, 200k tokens/day; several models removed from free in 2026 | - | - | A |
| Cerebras | free tier replaced by a $5, 30-day card trial (16 Jul 2026) | - | - | A |
| Google AI Studio (Gemini) | Flash / Flash-Lite free with small limits (e.g. 5 RPM, 20 RPD reported); since 13 May 2026 a daily compute quota; Pro paid only | Gemini 3.5 Flash $1.50 / $9 | free-tier prompts may be used to improve Google products | A |
| GitHub Models | reportedly retired 30 Jul 2026 (unconfirmed); earlier 10-15 RPM, 50-150 RPD, 8k in / 4k out per request | - | - | A |
| Mistral | free API access ended ~5 Nov 2026 (billing needed); Codestral deprecated end Nov / Dec 2026 | Codestral $0.30 / $0.90; Devstral 2 $0.40 / $2.00 | - | A |
| Hugging Face Inference Providers | free monthly credits ended Oct 2026; PRO $9/month incl. $2 credits | - | - | A |
| Cloudflare Workers AI | 10,000 Neurons/day free (official pricing page); gpt-oss-120b, Qwen2.5-Coder-32B reported on free; largest models paid since Jul 2026 | $0.011 per 1,000 Neurons | - | V (developers.cloudflare.com, snippet) + A |
| Ollama | local: free; Ollama Cloud: no free plan (pay as you go, 3 concurrent) since ~Oct-Nov 2026 | - | - | A |
| Z.ai GLM Coding Plan | - | Lite $18/mo (2,000 credits / 5 h, 10,000 / week), Pro $80, Max $168; 1 prompt ~ 15-20 model calls; quarterly -20 %, yearly -30 % | plan terms are for coding tools, not for reselling through your own product (check) | A (costgoat Dec 2026, aitoolanalysis) |
| DeepSeek API | - | V4 Pro $1.32 / $3.96 peak (since 16 Aug 2026), 50 % off-peak; V4.1 Flash ~$0.30 / $1.20 | data processed in PRC: compliance check for client code | A |
| DeepInfra / Together / Fireworks | - | DeepSeek V4 Pro ~$1.30/$2.60 (DeepInfra), $1.74/$3.48 (Fireworks); V4.1 Flash $0.098/$0.294 (DeepInfra) vs $0.30/$1.20 (Together, Fireworks); gpt-oss-120b $0.037/$0.17 (DeepInfra) vs $0.15/$0.60 (Together) | US-hosted, zero-retention options (check) | A |

## Reading (inference)
- Free tiers are fine for building and for small evals, not for an agent product: rate limits (20-40 RPM, 50-1,000/day)
  break long agent loops, terms forbid production (NIM) or allow training on prompts (Gemini free, some OpenRouter free
  providers). Budget a small paid account from week 1 for the eval runs.
- The cheapest paid path for open models is a hosted per-token API (DeepInfra-class prices: $0.1-0.3 in, $0.3-1.2 out
  for strong MoE models). Self-hosting only wins at high, steady utilisation (see N2: Inference Economics 2607.13080:
  shared GPU -40 % TCO, dedicated +44 %).
