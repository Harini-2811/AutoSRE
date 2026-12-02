"""LoRA fine-tuning of Qwen2.5-Coder-Instruct on the AutoSRE incident dataset.

Designed for a free Google Colab T4 GPU (16 GB). Loss is computed only on the
assistant answer (prompt-completion format), so the model learns to produce
the assessment JSON, not to repeat the prompt.

Usage (from the ai_engine folder):
  python training/generate_dataset.py
  python training/train_lora.py --output models/autosre-qwen-lora
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-model", default="Qwen/Qwen2.5-Coder-1.5B-Instruct")
    ap.add_argument("--data", default=str(ROOT / "data" / "dataset"))
    ap.add_argument("--output", default=str(ROOT / "models" / "autosre-qwen-lora"))
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=3072)
    ap.add_argument("--lora-r", type=int, default=16)
    args = ap.parse_args()

    import torch
    from datasets import load_dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from trl import SFTConfig, SFTTrainer

    if not torch.cuda.is_available():
        print("WARNING: no GPU found. Training on CPU will take many hours; use Google Colab (GPU runtime).")
    bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()

    ds = load_dataset("json", data_files={"train": f"{args.data}/train.jsonl", "validation": f"{args.data}/val.jsonl"})
    ds = ds.select_columns(["prompt", "completion"])

    tok = AutoTokenizer.from_pretrained(args.base_model)
    lengths = [len(tok.apply_chat_template(r["prompt"] + r["completion"], tokenize=True)) for r in ds["train"]]
    print(f"train examples: {len(lengths)}  tokens: max={max(lengths)} avg={sum(lengths) // len(lengths)}")
    if max(lengths) > args.max_length:
        print(f"WARNING: {sum(l > args.max_length for l in lengths)} examples exceed --max-length and will be truncated")

    model = AutoModelForCausalLM.from_pretrained(
        args.base_model, torch_dtype=torch.bfloat16 if bf16 else torch.float16, device_map="auto")

    peft_config = LoraConfig(
        r=args.lora_r, lora_alpha=2 * args.lora_r, lora_dropout=0.05, bias="none", task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])

    cfg = SFTConfig(
        output_dir=str(Path(args.output) / "checkpoints"),
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.05,
        per_device_train_batch_size=args.batch_size,
        per_device_eval_batch_size=args.batch_size,
        gradient_accumulation_steps=args.grad_accum,
        gradient_checkpointing=True,
        max_length=args.max_length,
        bf16=bf16,
        fp16=torch.cuda.is_available() and not bf16,
        logging_steps=10,
        eval_strategy="epoch",
        save_strategy="no",
        report_to="none",
        completion_only_loss=True,
    )
    trainer = SFTTrainer(model=model, args=cfg, train_dataset=ds["train"], eval_dataset=ds["validation"],
                         processing_class=tok, peft_config=peft_config)
    trainer.train()
    metrics = trainer.evaluate()
    print("validation:", metrics)

    out = Path(args.output)
    trainer.model.save_pretrained(out)
    tok.save_pretrained(out)
    (out / "training_info.json").write_text(json.dumps({
        "base_model": args.base_model, "epochs": args.epochs, "lr": args.lr, "lora_r": args.lora_r,
        "train_examples": len(ds["train"]), "val_examples": len(ds["validation"]),
        "eval_loss": metrics.get("eval_loss")}, indent=2))
    print(f"LoRA adapter saved to {out}")


if __name__ == "__main__":
    main()
