"""CUDA-accelerated ML Python launcher for Explore training & evaluation scripts.

Automatically invokes `.data_factory/v5/lm/env/Scripts/python.exe` (Python 3.12 +
PyTorch CUDA 12.6 + XGBoost + SciPy + scikit-learn on the RTX 4060) and pins
Hugging Face / Torch / Pip caches to `N:` so `C:` stays clean.

Usage:
    python scripts/ml_python.py -u -m benchmark.explore_corpus.v63_matched_recall
    python scripts/ml_python.py -u -m benchmark.explore_corpus.v63_ablation --exp isab
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LM_PY = ROOT / ".data_factory" / "v5" / "lm" / "env" / "Scripts" / "python.exe"
CACHE_ROOT = ROOT / ".data_factory" / "v5" / "lm" / "cache"


def main() -> int:
    exe = str(LM_PY) if LM_PY.is_file() else sys.executable
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("HF_HOME", str(CACHE_ROOT / "hf"))
    env.setdefault("TORCH_HOME", str(CACHE_ROOT / "torch"))
    env.setdefault("PIP_CACHE_DIR", str(CACHE_ROOT / "pip"))
    env.setdefault("PYTHONUNBUFFERED", "1")
    proc = subprocess.run([exe, *sys.argv[1:]], env=env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
