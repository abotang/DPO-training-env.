"""Resolve the training board's device choice before starting its worker."""

import os

import torch


def resolve_training_device(mode: str = "auto") -> str:
    if mode == "cpu":
        return "cpu"
    if mode not in ("auto", "cuda"):
        raise ValueError("请选择自动、CPU 或 CUDA。")
    if torch.cuda.is_available():
        return "cuda"
    if mode == "cuda":
        raise ValueError("当前训练环境无法使用 CUDA。请选择“自动”或“CPU”，或切换到支持 CUDA 的 PyTorch 环境。")
    return "cpu"


def cuda_supports_bf16() -> bool:
    if not torch.cuda.is_available():
        return False
    # The launcher can use all visible GPUs; use native BF16 only if each supports it.
    for index in range(torch.cuda.device_count()):
        with torch.cuda.device(index):
            try:
                supported = torch.cuda.is_bf16_supported(including_emulation=False)
            except TypeError:  # older PyTorch
                supported = torch.cuda.get_device_capability(index)[0] >= 8
            if not supported:
                return False
    return True


def apply_training_device(args: dict, mode: str) -> None:
    device = resolve_training_device(mode)
    args.pop("no_cuda", None)  # deprecated alias in older saved configurations
    args["use_cpu"] = device == "cpu"
    if device == "cuda":
        if any(args.get(key) for key in ("bf16", "pure_bf16", "bf16_full_eval")) and not cuda_supports_bf16():
            args.update(bf16=False, pure_bf16=False, bf16_full_eval=False)
        return

    cpu_conflicts = {
        "DeepSpeed": bool(args.get("deepspeed")),
        "量化训练": args.get("quantization_bit") is not None,
        "FlashAttention 2": args.get("flash_attn") == "fa2",
        "Unsloth": args.get("use_unsloth"),
        "Liger Kernel": args.get("enable_liger_kernel") or args.get("use_liger_kernel"),
        "FP8": args.get("fp8") or args.get("fp8_enable_fsdp_float8_all_gather"),
    }
    active = [name for name, enabled in cpu_conflicts.items() if enabled]
    if active:
        raise ValueError(f"当前 CPU 训练配置需要关闭 {'、'.join(active)}，或选择可用的 CUDA 设备。")
    args.update(fp16=False, bf16=False, pure_bf16=False, tf32=False, fp16_full_eval=False,
                bf16_full_eval=False, dataloader_pin_memory=False)
    if os.name == "nt":
        # Multiple spawned workers can each load a full Python/Torch runtime on Windows.
        args.update(preprocessing_num_workers=1, dataloader_num_workers=0, dataloader_persistent_workers=False)
        args.pop("dataloader_prefetch_factor", None)


def training_device_summary(args: dict) -> str:
    if args["use_cpu"]:
        return "训练设备：CPU · FP32"
    if args.get("fp8"):
        precision = "FP8"
    elif args.get("pure_bf16") or args.get("bf16"):
        precision = "BF16"
    elif args.get("fp16"):
        precision = "FP16"
    else:
        precision = "关闭混合精度"
    return f"训练设备：CUDA · {precision}"


def set_worker_device(env: dict, args: dict) -> None:
    if not args["use_cpu"]:
        env["ACCELERATE_USE_CPU"] = "false"
        env.pop("ACCELERATE_TORCH_DEVICE", None)
        env.pop("ACCELERATE_MIXED_PRECISION", None)
        return
    env.update(CUDA_VISIBLE_DEVICES="-1", ACCELERATE_USE_CPU="true", ACCELERATE_TORCH_DEVICE="cpu",
               ACCELERATE_MIXED_PRECISION="no", FORCE_TORCHRUN="0", USE_MCA="0", USE_RAY="0")
    for key in ("LOCAL_RANK", "RANK", "WORLD_SIZE", "LOCAL_WORLD_SIZE", "NPROC_PER_NODE"):
        env.pop(key, None)
