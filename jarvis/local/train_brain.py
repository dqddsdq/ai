#!/usr/bin/env python3
"""JARVIS 두뇌 훈련 - 성공한 작업 기록으로 모델을 추가 학습해서 새 두뇌를 만든다.

흐름: 훈련 데이터 읽기 -> QLoRA 학습 (Unsloth) -> GGUF로 변환 -> Ollama 모델로 등록
등록 후 `python jarvis_local.py brain use jarvis-brain-vN` 으로 점검하고 교체한다.

필요: NVIDIA GPU (RTX 4080 Super 16GB면 14B 모델 가능), 디스크 여유 60GB 이상,
      requirements-train.txt 설치. Windows에서는 WSL2(Ubuntu) 사용을 권장.

먼저 GPU 없이 데이터만 확인:  python train_brain.py --dry-run
"""

import argparse
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home() / ".jarvis_local"
BASES = {  # Ollama 모델 이름 -> 같은 모델의 학습용 4bit 버전
    "qwen3:14b": "unsloth/Qwen3-14B-unsloth-bnb-4bit",
    "qwen3:8b": "unsloth/Qwen3-8B-unsloth-bnb-4bit",
    "qwen3:4b": "unsloth/Qwen3-4B-unsloth-bnb-4bit",
}


def load_examples(path: Path) -> list[dict]:
    if not path.exists():
        sys.exit(f"훈련 데이터가 없습니다: {path}\n목표 모드에서 성공하거나 대화 중 /good 을 쓰면 쌓입니다.")
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return out


def next_name(out_dir: Path) -> str:
    nums = [int(m.group(1)) for p in out_dir.glob("jarvis-brain-v*") if (m := re.search(r"v(\d+)$", p.name))]
    return f"jarvis-brain-v{max(nums, default=0) + 1}"


def render(tokenizer, ex: dict) -> str:
    return tokenizer.apply_chat_template(ex["messages"], tools=ex.get("tools"), tokenize=False)


def make_modelfile(base_ollama: str, gguf: Path) -> str:
    """기본 모델의 Modelfile(대화 템플릿, 도구 호출 형식 포함)을 가져와 FROM만 새 가중치로 바꾼다."""
    r = subprocess.run(["ollama", "show", "--modelfile", base_ollama], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ollama show 실패: {r.stderr.strip()}")
    lines = [ln for ln in r.stdout.splitlines() if not ln.startswith("FROM ")]
    return f"FROM {gguf}\n" + "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="JARVIS 두뇌 훈련")
    ap.add_argument("--data", type=Path, default=HOME / "training" / "trajectories.jsonl")
    ap.add_argument("--base", default="qwen3:14b", help="지금 쓰는 Ollama 기본 모델 (qwen3:14b/8b/4b)")
    ap.add_argument("--out", type=Path, default=HOME / "brains")
    ap.add_argument("--epochs", type=float, default=2)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--max-seq", type=int, default=8192, help="이보다 긴 예시는 제외")
    ap.add_argument("--min-examples", type=int, default=30)
    ap.add_argument("--dry-run", action="store_true", help="GPU 없이 데이터만 점검하고 끝냄")
    opts = ap.parse_args()

    if opts.base not in BASES:
        sys.exit(f"지원하는 기본 모델: {', '.join(BASES)}")
    examples = load_examples(opts.data)
    print(f"훈련 데이터 {len(examples)}개 ({opts.data})")
    if len(examples) < opts.min_examples and not opts.dry_run:
        sys.exit(f"데이터가 너무 적습니다. 최소 {opts.min_examples}개가 필요합니다 (적으면 오히려 성능이 나빠질 수 있음). "
                 "목표 모드를 더 쓰거나 좋은 대화에 /good 을 쓰세요. 그래도 하려면 --min-examples 를 낮추세요.")

    if opts.dry_run:
        from transformers import AutoTokenizer
        tok = AutoTokenizer.from_pretrained(BASES[opts.base])
        lengths = []
        for ex in examples:
            lengths.append(len(tok(render(tok, ex))["input_ids"]))
        if examples:
            print(f"토큰 길이: 최소 {min(lengths)}, 최대 {max(lengths)}, {opts.max_seq} 초과 {sum(l > opts.max_seq for l in lengths)}개")
            print("\n--- 첫 예시가 모델에 들어가는 모양 (앞 3000자) ---")
            print(render(tok, examples[0])[:3000])
        print("\n데이터 점검 완료. GPU 학습은 --dry-run 없이 실행하세요.")
        return

    # ---- 학습 (무거운 라이브러리는 여기서 불러옴)
    from unsloth import FastLanguageModel  # 반드시 transformers/trl보다 먼저
    from unsloth.chat_templates import train_on_responses_only
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    name = next_name(opts.out)
    work = opts.out / name
    work.mkdir(parents=True, exist_ok=True)
    print(f"새 두뇌 이름: {name}  (작업 폴더: {work})")

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=BASES[opts.base], max_seq_length=opts.max_seq, load_in_4bit=True)

    texts = [render(tokenizer, ex) for ex in examples]
    texts = [t for t in texts if len(tokenizer(t)["input_ids"]) <= opts.max_seq]
    random.Random(3407).shuffle(texts)
    n_eval = max(1, len(texts) // 10) if len(texts) >= 20 else 0
    eval_ds = Dataset.from_list([{"text": t} for t in texts[:n_eval]]) if n_eval else None
    train_ds = Dataset.from_list([{"text": t} for t in texts[n_eval:]])
    print(f"학습 {len(train_ds)}개, 검증 {n_eval}개")

    model = FastLanguageModel.get_peft_model(
        model, r=16, lora_alpha=16, lora_dropout=0.0, bias="none",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth", random_state=3407)

    trainer = SFTTrainer(
        model=model,
        processing_class=tokenizer,
        train_dataset=train_ds,
        eval_dataset=eval_ds,
        args=SFTConfig(
            dataset_text_field="text",
            max_length=opts.max_seq,
            per_device_train_batch_size=1,
            gradient_accumulation_steps=4,
            num_train_epochs=opts.epochs,
            learning_rate=opts.lr,
            warmup_steps=5,
            lr_scheduler_type="linear",
            optim="adamw_8bit",
            logging_steps=5,
            eval_strategy="epoch" if eval_ds is not None else "no",
            output_dir=str(work / "checkpoints"),
            save_strategy="no",
            report_to="none",
            seed=3407,
        ),
    )
    # 사용자 메시지·도구 결과는 학습하지 않고, JARVIS가 한 말과 도구 호출만 학습
    trainer = train_on_responses_only(
        trainer, instruction_part="<|im_start|>user\n", response_part="<|im_start|>assistant\n")
    result = trainer.train()
    print(f"학습 완료. 마지막 loss: {result.training_loss:.4f}")
    if eval_ds is not None:
        print(f"검증 loss: {trainer.evaluate().get('eval_loss')}")

    model.save_pretrained(str(work / "lora"))
    tokenizer.save_pretrained(str(work / "lora"))
    print("GGUF로 변환 중 (몇십 분 걸릴 수 있음)...")
    model.save_pretrained_gguf(str(work / "gguf"), tokenizer, quantization_method="q4_k_m")
    ggufs = sorted((work / "gguf").rglob("*.gguf"), key=lambda p: p.stat().st_size, reverse=True)
    if not ggufs:
        sys.exit(f"GGUF 파일을 찾지 못했습니다. {work / 'gguf'} 폴더를 확인하세요.")
    gguf = ggufs[0].resolve()
    shutil.rmtree(work / "checkpoints", ignore_errors=True)

    # ---- Ollama에 등록
    if shutil.which("ollama") is None:
        print(f"\nollama 명령을 찾지 못했습니다. Ollama가 있는 곳에서 이 파일로 등록하세요: {gguf}")
        print(f"  1) ollama show --modelfile {opts.base} > Modelfile  2) FROM 줄을 'FROM {gguf}'로 바꾸기")
        print(f"  3) ollama create {name} -f Modelfile")
        return
    modelfile = work / "Modelfile"
    modelfile.write_text(make_modelfile(opts.base, gguf), encoding="utf-8")
    subprocess.run(["ollama", "create", name, "-f", str(modelfile)], check=True)
    print(f"\n✅ 새 두뇌 '{name}'를 Ollama에 등록했습니다.")
    print(f"점검 후 교체:  python jarvis_local.py brain use {name}")
    print("마음에 안 들면:  python jarvis_local.py brain rollback")


if __name__ == "__main__":
    main()
