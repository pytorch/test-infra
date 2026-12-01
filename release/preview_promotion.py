#!/usr/bin/env python3
"""
Markdown preview of the binaries a promotion from whl/test to whl/ would copy.

Reads the package's published index on the test channel, which is public, so it
runs in a job that has no AWS credentials. This is what the reviewer approves.

With --manifest, it also writes the S3 key of every binary it lists, relative to
whl/test/, one per line. The promote job checks that every object it would copy is
one of those keys (or the .metadata file next to one) and fails before copying
anything otherwise, so approving can neither promote a file the reviewer did not
see nor leave part of the release behind. A package whose index cannot be read
gets an empty manifest, so its promotion fails if anything matches.

Usage: preview_promotion.py <package> <version> [skip_targets]
                            [--include-suffix GLOB] [--manifest FILE]
  skip_targets:   comma-separated accelerator folders left out, e.g. "cu130".
                  Matches the <target>/ folder and the "+<target>" local version
                  in the file name, like PACKAGE_EXCLUDE_TARGETS in
                  release/promote/common_utils.sh.
  include_suffix: glob a file name must match after "<package>-<version>"
                  (default "*"), like PACKAGE_INCLUDE_SUFFIX there.
"""

import argparse
import fnmatch
import http.client
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict


CHANNEL = "https://download.pytorch.org/whl/test"
CHANNEL_PREFIX = "whl/test/"
# What an S3 key under whl/test/ may look like in the manifest. No glob characters
# (the promote job passes keys to `aws s3 cp --include`) and no "..".
SAFE_KEY = re.compile(r"[A-Za-z0-9._+%-]+(/[A-Za-z0-9._+%-]+)*")


def index_url(package):
    # PEP 503 name normalisation: torch_tensorrt -> torch-tensorrt.
    return f"{CHANNEL}/{re.sub(r'[-_.]+', '-', package).lower()}/"


def list_binaries(package, version, html, include_suffix="*"):
    """(folder, filename, key) of every file the s3 include pattern would match.

    key is the S3 key relative to whl/test/. The index links to "/<key>" with each
    "+" in the S3 key written as "%2B" (sanitize_key in s3_management/manage_v2.py,
    likewise manage.py), so that is undone to get the key S3 lists. folder and
    filename are unescaped, for display.
    """
    found = set()
    for href in re.findall(r'href="([^"#]+)(?:#[^"]*)?"', html):
        raw_path = urllib.parse.urlparse(href).path
        path = urllib.parse.unquote(raw_path)
        folder, _, name = path.rpartition("/")
        # "*{package}-{version}{PACKAGE_INCLUDE_SUFFIX}" in aws_promote
        if not fnmatch.fnmatchcase(name, f"{package}-{version}{include_suffix}"):
            continue
        key = raw_path.lstrip("/")
        if not key.startswith(CHANNEL_PREFIX):
            continue
        key = key.removeprefix(CHANNEL_PREFIX).replace("%2B", "+")
        if not SAFE_KEY.fullmatch(key) or ".." in key.split("/"):
            print(f"- skipping unexpected key in the index: {key!r}", file=sys.stderr)
            continue
        folder = folder.removeprefix("/whl/test").strip("/")
        found.add((folder, name, key))
    return sorted(found)


def is_skipped(folder, name, targets):
    # The three --exclude patterns aws_promote adds per target.
    return any(folder == t or f"+{t}-" in name or f"+{t}." in name for t in targets)


def split_skipped(binaries, targets):
    promoted = [b for b in binaries if not is_skipped(b[0], b[1], targets)]
    skipped = [b for b in binaries if is_skipped(b[0], b[1], targets)]
    return promoted, skipped


def write_manifest(path, keys):
    if path:
        with open(path, "w") as f:
            f.write("".join(f"{key}\n" for key in keys))


def render(package, version, targets, binaries):
    promoted, skipped = split_skipped(binaries, targets)

    out = [f"### Binaries to promote: `{package}` {version}", ""]
    out.append(f"Skipped targets: {', '.join(f'`{t}`' for t in targets) or 'none'}")
    out.append("")
    out.append(f"**{len(promoted)} to promote**, {len(skipped)} skipped.")
    out.append("")

    counts = defaultdict(lambda: [0, 0])
    for folder, _, _ in promoted:
        counts[folder][0] += 1
    for folder, _, _ in skipped:
        counts[folder][1] += 1
    out += ["| Folder | Promoted | Skipped |", "|---|---|---|"]
    for folder in sorted(counts):
        label = f"`{folder}/`" if folder else "(channel root)"
        out.append(f"| {label} | {counts[folder][0]} | {counts[folder][1]} |")
    out.append("")

    out.append(f"<details><summary>All {len(promoted)} binaries to promote</summary>")
    out.append("")
    out += [f"- `{(f + '/') if f else ''}{n}`" for f, n, _ in promoted]
    out += ["", "</details>", ""]
    if skipped:
        out.append(f"<details><summary>{len(skipped)} skipped binaries</summary>")
        out.append("")
        out += [f"- `{(f + '/') if f else ''}{n}`" for f, n, _ in skipped]
        out += ["", "</details>", ""]
    out.append(
        "> From the published test-channel index, which can lag the bucket by up to "
        "an hour. Approving promotes exactly these files, plus the `.metadata` file "
        "next to each wheel. If the bucket holds any other file matching the version "
        "(for example one uploaded after the index was last updated), the promote job "
        "fails before copying anything and lists it; start a new run once the index "
        "shows it."
    )
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(usage=__doc__)
    parser.add_argument("package")
    parser.add_argument("version")
    parser.add_argument("skip_targets", nargs="?", default="")
    parser.add_argument("--include-suffix", default="*")
    parser.add_argument("--manifest", help="write the S3 keys to promote here")
    args = parser.parse_args()
    package, version, manifest = args.package, args.version, args.manifest
    targets = [t for t in args.skip_targets.split(",") if t]
    for t in targets:
        if not re.fullmatch(r"[a-z0-9.]+", t):
            sys.exit(f"invalid skip target '{t}' (expected e.g. cu130)")

    if package.startswith("libtorch"):
        # The libtorch test channel has no public index to read, so there is
        # nothing to list from here. The promote job prints every object itself.
        print(f"### Binaries to promote: `{package}` {version}\n")
        print(f"Skipped targets: {', '.join(f'`{t}`' for t in targets) or 'none'}\n")
        print(
            "The libtorch test channel has no public index, so this preview cannot list "
            "the archives, and approving promotes every archive named after the version. "
            "The approved job prints every object it will copy, from a `--dryrun` pass, "
            "before it copies anything. Run with `dryrun=enabled` first to read that list."
        )
        return

    url = index_url(package)
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            html = resp.read().decode()
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        write_manifest(manifest, [])
        print(f"### Binaries to promote: `{package}` {version}\n")
        print(
            f"**Could not read `{url}` ({e}).** The promote job will fail for "
            f"`{package}` without copying anything; start a new run."
        )
        return

    binaries = list_binaries(package, version, html, args.include_suffix)
    promoted, _ = split_skipped(binaries, targets)
    write_manifest(manifest, [key for _, _, key in promoted])
    if not binaries:
        print(f"### Binaries to promote: `{package}` {version}\n")
        print(
            f"**No binaries named `{package}-{version}*` in `{url}`.** Nothing would be promoted."
        )
        return
    print(render(package, version, targets, binaries))


if __name__ == "__main__":
    main()
