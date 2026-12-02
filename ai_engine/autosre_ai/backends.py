"""Analysis backends.

- RuleBackend: deterministic baseline (and fallback). No ML dependencies.
- QwenBackend: Qwen2.5-Coder + our LoRA adapter, run locally with
  transformers. torch/transformers/peft are imported lazily so the API and
  tests work without them installed.
"""

from __future__ import annotations

import json
import re
from typing import Optional, Protocol

from .catalog import build_assessment, classify
from .config import Settings
from .evidence import Facts
from .prompts import build_messages


class Backend(Protocol):
    name: str
    model_id: Optional[str]

    def assess(self, facts: Facts) -> tuple[Optional[dict], str]:
        """Return (assessment dict or None, raw text)."""


class RuleBackend:
    name = "rules"
    model_id = None

    def assess(self, facts: Facts) -> tuple[Optional[dict], str]:
        a = build_assessment(classify(facts), facts)
        return a, json.dumps(a)


def parse_json_object(text: str) -> Optional[dict]:
    """Extract the first complete JSON object from model output."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    start = text.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(text[start : i + 1])
                    return obj if isinstance(obj, dict) else None
                except json.JSONDecodeError:
                    return None
    return None


class QwenBackend:
    name = "qwen"

    def __init__(self, settings: Settings, adapter_path: Optional[str] = None, use_adapter: bool = True):
        import torch  # noqa: F401  (lazy heavy imports)
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.settings = settings
        self.model_id = settings.base_model
        self.tokenizer = AutoTokenizer.from_pretrained(settings.base_model)
        model = AutoModelForCausalLM.from_pretrained(settings.base_model, torch_dtype="auto")
        path = adapter_path or settings.adapter_path
        if use_adapter:
            from pathlib import Path

            from peft import PeftModel

            if not Path(path).exists():
                raise FileNotFoundError(
                    f"LoRA adapter not found at {path}. Train it first (see training/README) "
                    "or set AI_BACKEND=rules.")
            model = PeftModel.from_pretrained(model, path)
            self.model_id = f"{settings.base_model} + LoRA({Path(path).name})"
        else:
            self.model_id = f"{settings.base_model} (base, no fine-tuning)"
        model.eval()
        self.model = model

    def generate(self, messages: list[dict]) -> str:
        import torch

        prompt = self.tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        inputs = self.tokenizer(prompt, return_tensors="pt").to(self.model.device)
        with torch.no_grad():
            out = self.model.generate(
                **inputs,
                max_new_tokens=self.settings.max_new_tokens,
                do_sample=False,
                pad_token_id=self.tokenizer.eos_token_id,
            )
        return self.tokenizer.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True)

    def assess(self, facts: Facts) -> tuple[Optional[dict], str]:
        raw = self.generate(build_messages(facts))
        return parse_json_object(raw), raw


def make_backend(settings: Settings) -> Backend:
    if settings.backend == "qwen":
        return QwenBackend(settings)
    if settings.backend == "qwen-base":
        return QwenBackend(settings, use_adapter=False)
    return RuleBackend()
