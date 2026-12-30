#!/usr/bin/env python3
"""Install the PyTorch that can use this computer's NVIDIA card.

On Windows, "pip install torch" always gives a build that runs on the processor
only, whatever card there is. The builds for NVIDIA cards are on PyTorch's own
site. setup.bat runs this before it installs the rest. Everywhere else the
normal build is the right one, and this does nothing.

If anything goes wrong here the app still works, on the processor.
"""
import platform
import subprocess
import sys

SITE = "https://download.pytorch.org/whl/"
# CUDA 13 dropped the cards before the RTX 20 and GTX 16 series, whose "compute
# capability" is below 7.5. The CUDA 12.6 builds still run on those.
CURRENT_BUILD, OLDER_CARDS_BUILD = "cu132", "cu126"
OLDEST_FOR_CURRENT = 7.5


def compute_capability() -> float | None:
    """How new the NVIDIA card is, or None if there is no working one."""
    try:
        found = subprocess.run(
            ["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=30)
        if found.returncode == 0:
            return max(float(line) for line in found.stdout.split())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def build_for(system: str, capability: float | None) -> str | None:
    """The PyTorch build to install, or None for the normal one."""
    if system != "Windows" or capability is None:
        return None
    return CURRENT_BUILD if capability >= OLDEST_FOR_CURRENT else OLDER_CARDS_BUILD


def card_works() -> bool:
    """Asked in a new process: one that already loaded PyTorch keeps the old one."""
    check = "import torch, sys; sys.exit(0 if torch.cuda.is_available() else 1)"
    return subprocess.run([sys.executable, "-c", check], capture_output=True).returncode == 0


def pip(*arguments) -> bool:
    return subprocess.run([sys.executable, "-m", "pip", *arguments]).returncode == 0


def main():
    build = build_for(platform.system(), compute_capability())
    if build is None:
        print("No NVIDIA card to set up.")
        return
    if card_works():
        print("The NVIDIA card is already set up.")
        return
    print("NVIDIA card found. Downloading PyTorch for it (about 3 GB)...")
    # pip takes the processor-only build for the same version and would keep it.
    pip("uninstall", "-y", "--quiet", "torch", "torchvision")
    if not pip("install", "--quiet", "torch", "torchvision", "--index-url", SITE + build):
        print("The download failed. Videos will be processed on the processor, which is much "
              "slower. Run setup.bat again to try once more.")
    elif card_works():
        print("The NVIDIA card is ready.")
    else:
        print("The NVIDIA card cannot be used yet. Update its driver from nvidia.com, "
              "then run setup.bat again.")


if __name__ == "__main__":
    main()
