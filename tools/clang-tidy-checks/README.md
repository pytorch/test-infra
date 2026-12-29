# clang-tidy-checks

`setup.sh` builds `clang-tidy` and `clang-format` from an unpatched LLVM release. When updating LLVM, keep the tag in `setup.sh` in sync with `version` in `.github/workflows/clang-tidy-linux.yml` and `.github/workflows/clang-tidy-macos.yml`.

## Usage

```
cd clang-tidy-checks
./setup.sh
```
