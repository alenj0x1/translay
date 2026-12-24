"""CUDA startup on Windows.

The `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` wheels install the DLLs inside
site-packages, but ctranslate2 does not find them on its own. We register them before
importing any engine that uses them.
"""

import glob
import os
import sys

_done = False


# CTranslate2 (Whisper and translator) keeps freed memory to reuse it; on an 8 GB
# GPU shared with the voice model that cache is limited to 400 MB
# (bin growth, minimum bin, maximum bin, cached bytes).
os.environ.setdefault("CT2_CUDA_CACHING_ALLOCATOR_CONFIG", "4,3,12,419430400")


def enable_cuda_dlls() -> list[str]:
    global _done
    if _done or sys.platform != "win32":
        return []
    _done = True
    try:
        import nvidia  # namespace package of the NVIDIA wheels
    except ImportError:
        return []
    added = []
    for root in list(nvidia.__path__):
        for d in glob.glob(os.path.join(root, "*", "bin")):
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            added.append(d)
    return added
