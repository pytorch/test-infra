# clang-tidy-checks

The Linux and macOS builds use `setup.sh` to build `clang-tidy` and
`clang-format` from LLVM 21.1.0. The older patch sets are not applied.

## Usage

```
cd clang-tidy-checks
./setup.sh
```

## Windows x64

The [Windows linters workflow](../../.github/workflows/windows-linters.yml)
builds `clang-tidy` 21.1.0 and `clang-format` 19.1.4 separately with MSVC,
Ninja and the static CRT to match PyTorch's distinct tool pins. It extracts
`actionlint` 1.7.7 from the checksum-pinned upstream Windows amd64 ZIP.
Each `windows-x86_64-<version>-<tool>` artifact contains the standalone
executable, license and SHA-256 file. PRs and default manual runs only
produce artifacts. Review the hashes in the build summaries.

Before enabling publication, maintainers must configure the
`windows-linter-publish` GitHub environment with required reviewers and
main-only deployments. Set `WINDOWS_LINTER_UPLOAD_ROLE_ARN` **only** as an
environment secret. The role must trust this repository's environment OIDC
subject and allow conditional `s3:PutObject` for the three listed keys in
`oss-clang-format`. Confirm redistribution and license notice requirements
before approving. No AWS credentials are needed for builds.

Dispatch on `main` with `publish` selected and approve the environment only
after reviewing that run's artifacts. The publish job rechecks the hashes and
uses `If-None-Match: *`; existing objects must be byte-identical. For changed
bytes, use a new key rather than replacing a pinned download. Update the
consumer's URLs and executable hashes separately after publication.
