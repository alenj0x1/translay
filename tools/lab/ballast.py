"""VRAM ballast: occupies real GPU memory so that only a lab's share is left free.

Uses the CUDA driver API (nvcuda.dll / libcuda.so) with ctypes: it needs neither torch nor anything installed. It
reserves 256 MB blocks, writes them (so that the driver really has them on the GPU) and touches them again every few
seconds so they are not evicted. It is released only when the process ends.

    python tools/lab/ballast.py 4096      # occupies 4 GB; prints «ready <MB>» and waits
"""

import ctypes
import sys
import time

BLOCK = 256 << 20


def load_cuda():
    names = ["nvcuda.dll"] if sys.platform == "win32" else ["libcuda.so.1", "libcuda.so"]
    for n in names:
        try:
            return ctypes.CDLL(n)
        except OSError:
            continue
    raise SystemExit("no CUDA driver")


def main():
    want_mb = int(sys.argv[1])
    cu = load_cuda()
    check = lambda r, what: r == 0 or sys.exit(f"{what}: error {r}")  # noqa: E731
    check(cu.cuInit(0), "cuInit")
    dev = ctypes.c_int()
    check(cu.cuDeviceGet(ctypes.byref(dev), 0), "cuDeviceGet")
    ctx = ctypes.c_void_p()
    check(cu.cuCtxCreate_v2(ctypes.byref(ctx), 0, dev), "cuCtxCreate")
    ptrs = []
    left = want_mb << 20
    while left > 0:
        size = min(BLOCK, left)
        p = ctypes.c_uint64()
        if cu.cuMemAlloc_v2(ctypes.byref(p), ctypes.c_size_t(size)) != 0:
            break  # there is no more: it keeps what it got
        cu.cuMemsetD8_v2(p, 0x5A, ctypes.c_size_t(size))
        ptrs.append((p, size))
        left -= size
    cu.cuCtxSynchronize()
    got = sum(s for _, s in ptrs) >> 20
    print(f"ready {got}", flush=True)
    # keep the ballast resident until the lab closes stdin
    import threading

    stop = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), stop.set()), daemon=True).start()
    while not stop.wait(3.0):
        for p, size in ptrs:
            cu.cuMemsetD8_v2(p, 0x5A, ctypes.c_size_t(min(size, 1 << 20)))
        cu.cuCtxSynchronize()


if __name__ == "__main__":
    main()
