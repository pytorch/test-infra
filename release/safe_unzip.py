#!/usr/bin/env python3
"""
Extract a wheel (or any zip) into a directory, refusing entries that could write
outside it. Replaces `unzip` in the release scripts that unpack downloaded wheels.

`unzip` restores symlinks, so an archive holding a symlink `d -> /some/dir`
followed by `d/file` writes outside the target directory. This checks every entry
before extracting anything and fails on:
  - absolute names, drive letters, backslashes or ".." components;
  - symlinks and any other entry that is not a regular file or a directory;
  - a name that would resolve outside the target directory.
Permission bits are kept (executables stay executable), setuid/setgid/sticky are
dropped, and modification times are kept, as `unzip` does.

Usage: safe_unzip.py <archive> <target_dir>
"""

import os
import stat
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath


def checked_target(member: zipfile.ZipInfo, dest: Path) -> Path:
    name = member.filename
    parts = PurePosixPath(name).parts
    if (
        not parts
        or name.startswith("/")
        or "\\" in name
        or ":" in parts[0]
        or ".." in parts
    ):
        raise ValueError(f"unsafe entry name {name!r}")
    # Archives written by Python's zipfile often carry permission bits with no
    # file type, which means a regular file; only a type that is set and is not a
    # file or directory (symlink, device, fifo, ...) is refused.
    file_type = stat.S_IFMT(member.external_attr >> 16)
    if file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
        raise ValueError(f"{name!r} is not a regular file or directory")
    target = (dest / name).resolve()
    if target != dest and dest not in target.parents:
        raise ValueError(f"{name!r} resolves outside {dest}")
    return target


def safe_unzip(archive: str, target_dir: str) -> None:
    dest = Path(target_dir)
    dest.mkdir(parents=True, exist_ok=True)
    dest = dest.resolve()
    with zipfile.ZipFile(archive) as z:
        members = z.infolist()
        # Check every entry before writing any of them.
        for member in members:
            checked_target(member, dest)
        for member in members:
            path = Path(z.extract(member, dest))
            mode = (member.external_attr >> 16) & 0o777
            if member.is_dir():
                path.chmod(0o755)
            elif mode:
                path.chmod(mode | 0o600)
            mtime = time.mktime(member.date_time + (0, 0, -1))
            os.utime(path, (mtime, mtime))


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        safe_unzip(sys.argv[1], sys.argv[2])
    except (ValueError, zipfile.BadZipFile) as e:
        sys.exit(f"safe_unzip: {sys.argv[1]}: {e}")


if __name__ == "__main__":
    main()
