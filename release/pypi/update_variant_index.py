#!/usr/bin/env python3
"""Regenerate index pages of download.pytorch.org/whl/test/variant.

This only ever writes under whl/test/variant: the page of each given package and the root
page, to which the given packages are added. The other packages of the prefix, and every
other prefix, are left alone.

release-wheel-variants.yml runs it once its uploads are done. The hourly index update
(s3_management/manage_v2.py through update-s3-html.yml) doesn't cover this prefix.

A package is either:

- Hosted: its files are in the prefix. A file links to /whl/test/variant/<file>, with
  #sha256=<digest> when the object has checksum-sha256 metadata, and with the PEP 658
  data-dist-info-metadata and data-core-metadata attributes when <file>.metadata is next
  to it, as manage_v2.py writes them.
- Linked (--linked): its page is the package's page on --linked-index, with every link
  made absolute and its attributes (sha256, PEP 658 metadata, requires-python) kept, so
  installers download the files from that index. This is how the NVIDIA wheel variants
  are served: no file is copied.

Usage:
    python release/pypi/update_variant_index.py torch [torchvision] \
        [--linked-index https://pypi.nvidia.com/nvidia-variants/0.2.0.0/ \
         --linked cuda-toolkit nvidia-cublas ...] [--dry-run]

A dry run prints the pages instead of uploading them. With only linked packages it needs
no AWS credentials.
"""

import argparse
import hashlib
import html
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from packaging.utils import canonicalize_name


BUCKET = "pytorch"
PREFIX = "whl/test/variant"
PUBLIC_URL = f"https://download.pytorch.org/{PREFIX}/"
CACHE_CONTROL = "no-cache,no-store,must-revalidate"

ANCHOR_RE = re.compile(r"<a\s+([^>]*)>([^<]*)</a>", re.IGNORECASE)
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')


def fetch(url: str) -> str:
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:
                return resp.read().decode()
        except OSError as err:
            if attempt == 4:
                raise
            print(f"Retrying {url}: {err}", file=sys.stderr)
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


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


def hosted_link(s3, key: str, keys: set[str]) -> str:
    filename = key.rsplit("/", 1)[1]
    sha256 = s3.head_object(Bucket=BUCKET, Key=key)["Metadata"].get("checksum-sha256")
    href = f"/{key}" + (f"#sha256={sha256}" if sha256 else "")
    attrs = ""
    if f"{key}.metadata" in keys:
        body = s3.get_object(Bucket=BUCKET, Key=f"{key}.metadata")["Body"].read()
        digest = f"sha256={hashlib.sha256(body).hexdigest()}"
        attrs = f' data-dist-info-metadata="{digest}" data-core-metadata="{digest}"'
    return f'    <a href="{html.escape(href)}"{attrs}>{html.escape(filename)}</a><br/>'


def linked_lines(index: str, name: str) -> list[str]:
    page_url = urllib.parse.urljoin(index, f"{name}/")
    lines = []
    for attrs_text, text in ANCHOR_RE.findall(fetch(page_url)):
        attrs = {k: html.unescape(v) for k, v in ATTR_RE.findall(attrs_text)}
        filename = html.unescape(text).strip()
        if "href" not in attrs or package_name(filename) != name:
            continue
        attrs["href"] = urllib.parse.urljoin(page_url, attrs["href"])
        rendered = "".join(f' {k}="{html.escape(v)}"' for k, v in attrs.items())
        lines.append(f"    <a{rendered}>{html.escape(filename)}</a><br/>")
    if not lines:
        sys.exit(f"ERROR: no files for {name} on {page_url}")
    return lines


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
    parser.add_argument(
        "packages", nargs="*", help="Hosted packages whose pages to update"
    )
    parser.add_argument("--linked", nargs="*", default=[], help="Linked packages")
    parser.add_argument("--linked-index", help="The index the linked packages are on")
    parser.add_argument("--dry-run", action="store_true", help="Print the pages only")
    args = parser.parse_args()

    hosted = sorted({canonicalize_name(p) for p in args.packages})
    linked = sorted({canonicalize_name(p) for p in args.linked})
    if not hosted and not linked:
        parser.error("no packages given")
    if linked and not args.linked_index:
        parser.error("--linked needs --linked-index")
    if set(hosted) & set(linked):
        parser.error(f"packages both hosted and linked: {set(hosted) & set(linked)}")

    s3 = None
    if hosted or not args.dry_run:
        import boto3

        s3 = boto3.client("s3")

    keys = list_root(s3) if s3 is not None else set()
    by_package: dict[str, list[str]] = {}
    for key in keys:
        name = package_name(key.rsplit("/", 1)[1])
        if name is not None:
            by_package.setdefault(name, []).append(key)
    missing = [p for p in hosted if p not in by_package]
    if missing:
        sys.exit(f"ERROR: no files under s3://{BUCKET}/{PREFIX}/ for {missing}")
    # A linked page would hide the files in the prefix, so refuse to link those packages
    clash = [p for p in linked if p in by_package]
    if clash:
        sys.exit(f"ERROR: {clash} have files under s3://{BUCKET}/{PREFIX}/")

    with ThreadPoolExecutor(max_workers=32) as pool:
        for name in hosted:
            lines = list(
                pool.map(lambda k: hosted_link(s3, k, keys), sorted(by_package[name]))
            )
            put(s3, f"{PREFIX}/{name}/index.html", page(name, lines), args.dry_run)

    for name in linked:
        lines = linked_lines(args.linked_index, name)
        put(s3, f"{PREFIX}/{name}/index.html", page(name, lines), args.dry_run)

    root_key = f"{PREFIX}/index.html"
    if s3 is not None:
        root = s3.get_object(Bucket=BUCKET, Key=root_key)["Body"].read().decode()
    else:
        root = fetch(PUBLIC_URL)
    names = set(re.findall(r'<a href="([^"/]+)/">', root)) | set(hosted) | set(linked)
    lines = [
        f'    <a href="{html.escape(n)}/">{html.escape(n)}</a><br/>'
        for n in sorted(names)
    ]
    put(s3, root_key, page(None, lines), args.dry_run)


if __name__ == "__main__":
    main()
