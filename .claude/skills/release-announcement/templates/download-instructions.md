**PIP CPU**
Windows/Linux x86 and aarch64/MacOS:
```
  pip3 install torch==X.Y.0 --index-url https://download.pytorch.org/whl/test/cpu
```

**PIP CUDA <CUDA_VERSIONS>**
Windows/Linux x86 and aarch64:
```
  pip3 install torch==X.Y.0 --index-url https://download.pytorch.org/whl/test/cu<NNN>
  (one line per CUDA version)
```

**PIP ROCM <ROCM_VERSIONS>**
```
  pip3 install torch==X.Y.0 --index-url https://download.pytorch.org/whl/test/rocm<V>
  (one line per ROCm version)
```

**PIP XPU**
Linux/Windows:
```
  pip3 install torch==X.Y.0 --index-url https://download.pytorch.org/whl/test/xpu
```

**Libtorch**
CPU Linux:
https://download.pytorch.org/libtorch/test/cpu/libtorch-shared-with-deps-X.Y.0%2Bcpu.zip
CPU Windows (Release version):
https://download.pytorch.org/libtorch/test/cpu/libtorch-win-shared-with-deps-X.Y.0%2Bcpu.zip
CPU MacOS:
https://download.pytorch.org/libtorch/test/cpu/libtorch-macos-arm64-X.Y.0.zip
CUDA <CUDA_VERSIONS> Linux:
https://download.pytorch.org/libtorch/test/cu<NNN>/libtorch-shared-with-deps-X.Y.0%2Bcu<NNN>.zip
Windows CUDA <CUDA_VERSIONS> (Release version):
https://download.pytorch.org/libtorch/test/cu<NNN>/libtorch-win-shared-with-deps-X.Y.0%2Bcu<NNN>.zip
ROCm <ROCM_VERSIONS> Linux:
https://download.pytorch.org/libtorch/test/rocm<V>/libtorch-shared-with-deps-X.Y.0%2Brocm<V>.zip
