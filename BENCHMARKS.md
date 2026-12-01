# Model benchmarks (Phase A0)

Measured on 2026-12-01 on the hub PC: **RTX 5060 8 GB** (driver 621.14, CUDA 13),
i5-10400F, 32 GB RAM, Windows 11. Ollama 0.40.19 with `OLLAMA_FLASH_ATTENTION=1`,
`OLLAMA_KV_CACHE_TYPE=q8_0`, 8192-token context, one model loaded at a time. About
1.7 GB of VRAM was already used by the Windows desktop, leaving ~6.4 GB for models.

Reproduce: `.venv\Scripts\python scripts\benchmark.py qwen3:8b qwen3.5:9b llama3.1:8b qwen3:4b`
(raw results and full writing samples: [docs/benchmarks/](docs/benchmarks/)).

## Results

| Model (Q4_K_M) | VRAM | On GPU | Generate | Prompt | 3.4k-token prompt + 60 tokens | JSON with schema | JSON mode only | zh-TW writing |
|---|---|---|---|---|---|---|---|---|
| **qwen3:8b** | 5.4 GB | 100 % | **70 tok/s** | 2,930 tok/s | 1.6 s | **10/10**, 4.4 s | 0/10 | natural, Traditional only |
| qwen3.5:9b | 5.2 GB (+0.8 GB CPU) | 87 % | 43 tok/s | 543 tok/s | 3.7 s | 10/10, 8.6 s | 2/10 | natural, slightly more literary |
| llama3.1:8b | 5.1 GB | 100 % | 79 tok/s | 2,645 tok/s | 1.4 s | 10/10, 3.5 s | 0/10 | stiff, awkward translation |
| qwen3:4b | 3.2 GB | 100 % | 118 tok/s | 2,537 tok/s | 1.3 s | 10/10, 2.3 s | 1/10 | ignores "no thinking": leaks its reasoning, partly in Simplified |

Notes:
- **VRAM** is what Ollama reports for the loaded model at 8k context.
- **JSON with schema** = Ollama's grammar-constrained output (`format: <JSON schema>`, or
  `response_format: json_schema` through the OpenAI API): a soap scene with enums,
  3–8 lines and an integer range, validated in code. **JSON mode only** = "answer in JSON"
  without a schema: every model mostly broke the enums. **Apps must always send a schema.**
- zh-TW check: all samples were scanned for Simplified-only characters; qwen3:8b,
  qwen3.5:9b and llama3.1:8b produced none. The show still runs OpenCC as a fallback.
- Reasoning: with thinking turned off, all models got a simple multi-step price question
  wrong (expected $17; answers $21–$24). Chat users who need reasoning should leave
  Qwen3's thinking on (the default in Open WebUI) and accept slower answers.
- First load from disk takes 10–40 s (cold file cache); later loads take 3–12 s.

## Choice

**Default model: `qwen3:8b`.** It is the only candidate that is fully on the GPU *and* good
in both English and Traditional Chinese, it is 1.6–2× faster than qwen3.5:9b on this card,
and it never failed schema-constrained JSON. qwen3.5:9b writes slightly nicer Chinese but
spills onto the CPU at 8k context, which halves speed; it is a reasonable choice for
chat-only use if speed matters less. `llama3.1:8b` stays installed as a fallback for
English-only work. `qwen3:4b` is not recommended (thinking can't be turned off reliably).

Budget left for GPU leases with qwen3:8b loaded: ~0.4 GB; a lease bigger than that
makes the arbiter unload the model first.
