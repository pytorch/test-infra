# clang-tidy-checks

This directory contains patches for additional `clang-tidy` checks in older
LLVM releases. The current builds use upstream LLVM without these patches.

See the `clang-tidy` and `clang-format` build workflows for
[Linux](../../.github/workflows/clang-tidy-linux.yml),
[macOS](../../.github/workflows/clang-tidy-macos.yml), and
[Windows x64](../../.github/workflows/clang-tidy-windows.yml).

## Local build (Linux and macOS)

```
cd clang-tidy-checks
./setup.sh
```
