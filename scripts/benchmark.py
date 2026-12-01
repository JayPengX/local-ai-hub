"""Benchmark candidate models on the local Ollama server (Phase A0).

Measures, per model: load time, VRAM footprint and GPU offload, prompt and
generation speed, JSON-schema reliability, and English + Traditional Chinese
writing samples (with a Simplified-character check for zh-TW).

    .venv\\Scripts\\python scripts\\benchmark.py qwen3:8b qwen3.5:9b llama3.1:8b \\
        --out docs/benchmarks/results.json

Writes raw results as JSON; BENCHMARKS.md summarises them.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from arbiter.gpu import gpu_info  # noqa: E402

OLLAMA = "http://127.0.0.1:11434"

# Characters that only exist in Simplified Chinese (their Traditional forms differ).
SIMPLIFIED_ONLY = set(
    "们这说时来为对国会没过还发经问题点里样东车门开关见长头间实现应该么个们"
    "让给从无业后动电们觉买卖钱银书学习写读听话语认识记忆让爱乐欢愿难过请谢"
    "边远进运选连达导师总虽结续气汉区医岁历层岛币带帮当档灯邻刘龙乱马吗们"
)
TRADITIONAL_HINT = set(
    "們這說時來為對國會沒過還發經問題點裡樣東車門開關見長頭間實現應該麼個讓給從"
    "無業後動電覺買賣錢銀書學習寫讀聽話語認識記憶愛樂歡願難請謝邊遠進運選連達導師總雖結續氣"
)

SCENE_SCHEMA = {
    "type": "object",
    "properties": {
        "location": {"type": "string"},
        "mood": {"type": "string", "enum": ["tense", "warm", "comic", "sad"]},
        "lines": {
            "type": "array",
            "minItems": 3,
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "speaker": {"type": "string", "enum": ["mei", "tom", "ana"]},
                    "emotion": {"type": "string",
                                "enum": ["neutral", "happy", "sad", "angry", "shocked"]},
                    "text": {"type": "string"},
                },
                "required": ["speaker", "emotion", "text"],
            },
        },
        "trust_change": {"type": "integer", "minimum": -30, "maximum": 30},
    },
    "required": ["location", "mood", "lines", "trust_change"],
}

JSON_PROMPT = (
    "Write a short soap-opera scene at the town cafe. Mei suspects Tom is hiding a letter "
    "from his ex. Ana overhears. Return JSON with keys: location, mood (tense|warm|comic|sad), "
    "lines (3-8 items of {speaker: mei|tom|ana, emotion: neutral|happy|sad|angry|shocked, "
    "text}), trust_change (integer -30..30, Mei's trust in Tom)."
)

QUALITY_PROMPTS = {
    "en_writing": "In about 120 words, write the opening narration for a cozy but dramatic "
                  "TV soap opera set in a small seaside town.",
    "zh_tw_writing": "請用繁體中文（台灣用語）寫約150字的肥皂劇開場旁白，故事發生在一個海邊小鎮，"
                     "語氣溫暖但帶點懸疑。",
    "zh_tw_translate": "請把下面這句翻譯成自然的繁體中文（台灣用語）：\"I can't believe you kept "
                       "this letter from me for three years. Were you ever going to tell me?\"",
    "en_reasoning": "A bakery sells muffins at 3 for $5. Mei buys 10 muffins, using as many "
                    "3-packs as possible and the rest at $2 each. How much does she pay? "
                    "Answer in one short sentence with the number.",
}


def validate_scene(obj) -> list[str]:
    errs = []
    if not isinstance(obj, dict):
        return ["not an object"]
    for k in SCENE_SCHEMA["required"]:
        if k not in obj:
            errs.append(f"missing {k}")
    if obj.get("mood") not in ("tense", "warm", "comic", "sad"):
        errs.append("bad mood")
    lines = obj.get("lines")
    if not isinstance(lines, list) or not (3 <= len(lines) <= 8):
        errs.append("lines count")
    else:
        for ln in lines:
            if not isinstance(ln, dict) or ln.get("speaker") not in ("mei", "tom", "ana"):
                errs.append("bad speaker")
                break
            if ln.get("emotion") not in ("neutral", "happy", "sad", "angry", "shocked"):
                errs.append("bad emotion")
                break
            if not isinstance(ln.get("text"), str) or not ln["text"].strip():
                errs.append("empty text")
                break
    tc = obj.get("trust_change")
    if not isinstance(tc, int) or not -30 <= tc <= 30:
        errs.append("bad trust_change")
    return errs


def chat(client: httpx.Client, model: str, prompt: str, *, fmt=None, max_tokens=400,
         temperature=0.7, think=False) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"temperature": temperature, "num_predict": max_tokens},
    }
    if think is not None:
        body["think"] = think
    if fmt is not None:
        body["format"] = fmt
    r = client.post(f"{OLLAMA}/api/chat", json=body, timeout=600)
    if r.status_code == 400 and "think" in r.text:
        body.pop("think")
        r = client.post(f"{OLLAMA}/api/chat", json=body, timeout=600)
    r.raise_for_status()
    return r.json()


def speeds(resp: dict) -> tuple[float, float]:
    gen = resp.get("eval_count", 0) / max(resp.get("eval_duration", 1) / 1e9, 1e-9)
    pp = resp.get("prompt_eval_count", 0) / max(resp.get("prompt_eval_duration", 1) / 1e9, 1e-9)
    return gen, pp


def zh_check(text: str) -> dict:
    simp = sum(1 for ch in text if ch in SIMPLIFIED_ONLY)
    trad = sum(1 for ch in text if ch in TRADITIONAL_HINT)
    return {"simplified_only_chars": simp, "traditional_marker_chars": trad}


def unload_all(client: httpx.Client) -> None:
    for m in client.get(f"{OLLAMA}/api/ps").json().get("models", []) or []:
        client.post(f"{OLLAMA}/api/generate", json={"model": m["name"], "keep_alive": 0})
    time.sleep(2)


def bench(model: str, runs: int, json_runs: int) -> dict:
    out: dict = {"model": model}
    with httpx.Client() as c:
        unload_all(c)
        base = gpu_info()
        t0 = time.time()
        r = c.post(f"{OLLAMA}/api/generate", json={"model": model, "keep_alive": "10m"},
                   timeout=900)
        r.raise_for_status()
        out["load_s"] = round(time.time() - t0, 1)
        ps = [m for m in c.get(f"{OLLAMA}/api/ps").json().get("models", [])
              if m["name"] == model]
        if ps:
            size, vram = ps[0].get("size", 0), ps[0].get("size_vram", 0)
            out["ollama_size_mb"] = size // 2**20
            out["ollama_vram_mb"] = vram // 2**20
            out["gpu_offload_pct"] = round(100 * vram / size, 1) if size else None
            out["context_length"] = ps[0].get("context_length")
        after = gpu_info()
        if base and after:
            out["vram_delta_mb"] = after.used_mb - base.used_mb
            out["vram_used_total_mb"] = after.used_mb

        # speed: same mid-length prompt several times
        gens, pps = [], []
        for _ in range(runs):
            resp = chat(c, model, QUALITY_PROMPTS["en_writing"], max_tokens=256)
            g, p = speeds(resp)
            gens.append(g)
            pps.append(p)
        out["gen_tok_s"] = round(statistics.median(gens), 1)
        out["prompt_tok_s"] = round(statistics.median(pps), 1)

        # long-prompt speed (~3k tokens of context, like a show prompt)
        filler = ("Mei and Tom argued at the cafe about the old letter again. " * 260)
        t0 = time.time()
        resp = chat(c, model, filler + "\nSummarise the situation in one sentence.",
                    max_tokens=60)
        g, p = speeds(resp)
        out["long_prompt_tokens"] = resp.get("prompt_eval_count")
        out["long_prompt_tok_s"] = round(p, 1)
        out["long_prompt_total_s"] = round(time.time() - t0, 1)

        # JSON reliability: schema-constrained and prompt-only
        for mode, fmt in (("schema", SCENE_SCHEMA), ("json_mode", "json")):
            ok, times, errs = 0, [], []
            for i in range(json_runs):
                t0 = time.time()
                resp = chat(c, model, JSON_PROMPT, fmt=fmt, max_tokens=700, temperature=0.9)
                times.append(time.time() - t0)
                try:
                    obj = json.loads(resp["message"]["content"])
                    e = validate_scene(obj)
                except Exception as exc:
                    e = [f"parse: {exc}"]
                if not e:
                    ok += 1
                else:
                    errs.append(e)
                if i == 0:
                    out[f"json_{mode}_sample"] = resp["message"]["content"][:1500]
            out[f"json_{mode}_valid"] = f"{ok}/{json_runs}"
            out[f"json_{mode}_median_s"] = round(statistics.median(times), 1)
            out[f"json_{mode}_errors"] = errs[:5]

        # quality samples
        samples = {}
        for key, prompt in QUALITY_PROMPTS.items():
            resp = chat(c, model, prompt, max_tokens=500, temperature=0.7)
            text = resp["message"]["content"].strip()
            samples[key] = {"text": text}
            if key.startswith("zh"):
                samples[key].update(zh_check(text))
        out["samples"] = samples
        unload_all(c)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--json-runs", type=int, default=10)
    ap.add_argument("--out", default="docs/benchmarks/results.json")
    args = ap.parse_args()
    results = []
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    gpu = gpu_info()
    for m in args.models:
        print(f"--- {m}", flush=True)
        try:
            res = bench(m, args.runs, args.json_runs)
        except Exception as exc:
            res = {"model": m, "error": str(exc)}
        print(json.dumps({k: v for k, v in res.items() if k != "samples"
                          and not k.endswith("_sample")}, ensure_ascii=False), flush=True)
        results.append(res)
        path.write_text(json.dumps({"gpu": gpu.as_dict() if gpu else None,
                                    "date": time.strftime("%Y-%m-%d"),
                                    "results": results}, ensure_ascii=False, indent=2),
                        encoding="utf-8")


if __name__ == "__main__":
    main()
