#!/usr/bin/env python3
"""Regenerate index pages of download.pytorch.org/whl/test/variant.

This only ever writes under whl/test/variant: the page of each given package, built from
that package's files in the prefix, and the root page, to which the given packages are
added. The other packages of the prefix, and every other prefix, are left alone.

release-wheel-variants.yml runs it once its uploads are done. The hourly index update
(s3_management/manage_v2.py through update-s3-html.yml) doesn't cover this prefix.

A file links to /whl/test/variant/<file>, with #sha256=<digest> when the object has
checksum-sha256 metadata, and with the PEP 658 data-dist-info-metadata and
data-core-metadata attributes when <file>.metadata is next to it, as manage_v2.py writes
them.

Usage:
    python release/pypi/update_variant_index.py torch nvidia-cublas ... [--dry-run]
"""

import argparse
import hashlib
import html
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import boto3
from packaging.utils import canonicalize_name


BUCKET = "pytorch"
PREFIX = "whl/test/variant"
CACHE_CONTROL = "no-cache,no-store,must-revalidate"


def package_name(filename: str) -> str | None:
    if filename.endswith(".whl") or filename.endswith("-variants.json"):
        return canonicalize_name(filename.split("-")[0])
    return None


def list_root(s3) -> set[str]:
    """Keys of the files directly under the prefix (the wheels sit there)."""
    keys = set()
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=BUCKET, Prefix=f"{PREFIX}/", Delimiter="/"):
        keys.update(obj["Key"] for obj in page.get("Contents", []))
    return keys


def link(s3, key: str, keys: set[str]) -> str:
    filename = key.rsplit("/", 1)[1]
    sha256 = s3.head_object(Bucket=BUCKET, Key=key)["Metadata"].get("checksum-sha256")
    href = f"/{key}" + (f"#sha256={sha256}" if sha256 else "")
    attrs = ""
    if f"{key}.metadata" in keys:
        body = s3.get_object(Bucket=BUCKET, Key=f"{key}.metadata")["Body"].read()
        digest = f"sha256={hashlib.sha256(body).hexdigest()}"
        attrs = f' data-dist-info-metadata="{digest}" data-core-metadata="{digest}"'
    return f'    <a href="{html.escape(href)}"{attrs}>{html.escape(filename)}</a><br/>'


def page(title: str | None, lines: list[str]) -> str:
    out = ["<!DOCTYPE html>", "<html>", "  <body>"]
    if title is not None:
        out.append(f"    <h1>Links for {html.escape(title)}</h1>")
    out += lines
    out += ["  </body>", "</html>", f"<!--TIMESTAMP {int(time.time())}-->"]
    return "\n".join(out)


def put(s3, key: str, body: str, dry_run: bool) -> None:
    if dry_run:
        print(f"(dryrun) s3://{BUCKET}/{key}:\n{body}\n")
        return
    print(f"Uploading s3://{BUCKET}/{key}")
    s3.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=body.encode(),
        ACL="public-read",
        CacheControl=CACHE_CONTROL,
        ContentType="text/html",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("packages", nargs="+", help="Packages whose pages to update")
    parser.add_argument("--dry-run", action="store_true", help="Print the pages only")
    args = parser.parse_args()

    s3 = boto3.client("s3")
    keys = list_root(s3)
    by_package: dict[str, list[str]] = {}
    for key in keys:
        name = package_name(key.rsplit("/", 1)[1])
        if name is not None:
            by_package.setdefault(name, []).append(key)

    packages = sorted({canonicalize_name(p) for p in args.packages})
    missing = [p for p in packages if p not in by_package]
    if missing:
        sys.exit(f"ERROR: no files under s3://{BUCKET}/{PREFIX}/ for {missing}")

    with ThreadPoolExecutor(max_workers=32) as pool:
        for name in packages:
            lines = list(
                pool.map(lambda k: link(s3, k, keys), sorted(by_package[name]))
            )
            put(s3, f"{PREFIX}/{name}/index.html", page(name, lines), args.dry_run)

    root_key = f"{PREFIX}/index.html"
    root = s3.get_object(Bucket=BUCKET, Key=root_key)["Body"].read().decode()
    names = set(re.findall(r'<a href="([^"/]+)/">', root)) | set(packages)
    lines = [
        f'    <a href="{html.escape(n)}/">{html.escape(n)}</a><br/>'
        for n in sorted(names)
    ]
    put(s3, root_key, page(None, lines), args.dry_run)


if __name__ == "__main__":
    main()
