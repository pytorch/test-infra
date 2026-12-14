"""Whether what GitHub or the disk holds is one usable ``config.yml``, and that file's top-level YAML mapping."""

from __future__ import annotations

import base64
import errno
import logging
import reprlib
import stat
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

import yaml

from greenlight.constants import CONFIG_MAX_BYTES, REPO_CONFIG_PATH
from greenlight.guards import IterationTimeout

if TYPE_CHECKING:
    import os
    from pathlib import Path

logger = logging.getLogger(__name__)


class InvalidConfig(ValueError):
    """The file cannot be used as a config; the message is the reason."""


_REPR = reprlib.Repr(maxstring=60, maxother=60)


def cut(text: str) -> str:
    return text if len(text) <= _REPR.maxstring else text[: _REPR.maxstring - 3] + "..."


def shown(value: object) -> str:
    """``value`` for a problem message: a string's repr cut to a bounded length, anything else by type."""
    return _REPR.repr(value) if isinstance(value, str) else f"a {type(value).__name__}"


class _Loader(yaml.SafeLoader):
    """``yaml.SafeLoader`` with YAML 1.1 bools/merges disabled and anchors, aliases, tags and duplicate keys refused."""

    def compose_node(self, parent: yaml.Node | None, index: int) -> yaml.Node | None:
        event = self.peek_event()  # type: ignore[no-untyped-call]
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise InvalidConfig("anchors and aliases are not allowed")
        if getattr(event, "tag", None) is not None:
            raise InvalidConfig(f"explicit YAML tags are not allowed (found {shown(event.tag)})")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[object, object]:
        mapping: dict[object, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                present = key in mapping
            except TypeError as exc:
                raise InvalidConfig(f"unhashable key {shown(key)}") from exc
            if present:
                raise InvalidConfig(f"duplicate key {shown(key)}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


_Loader.yaml_implicit_resolvers = {
    first: [
        (tag, regexp) for tag, regexp in resolvers if tag not in {"tag:yaml.org,2002:bool", "tag:yaml.org,2002:merge"}
    ]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def too_big(size: int) -> str:
    return f"the file is {size} bytes, over the {CONFIG_MAX_BYTES}-byte limit"


def load(text: str | bytes) -> Mapping[object, object]:
    """The file's top-level mapping; ``InvalidConfig`` when it cannot be one."""
    size = len(text.encode() if isinstance(text, str) else text)
    if size > CONFIG_MAX_BYTES:
        raise InvalidConfig(too_big(size))
    try:
        document = yaml.load(text, Loader=_Loader)  # noqa: S506 -- _Loader is a yaml.SafeLoader
    except (InvalidConfig, IterationTimeout):
        raise
    except Exception as exc:
        logger.error("cannot parse a %s", REPO_CONFIG_PATH, exc_info=True)
        raise InvalidConfig(f"not valid YAML: {type(exc).__name__}: {exc}") from exc
    if not isinstance(document, dict):
        raise InvalidConfig(f"the top level must be a mapping, got {type(document).__name__}")
    return document


def _field(entry: object, name: str, default: object) -> object:
    return entry.get(name, default) if isinstance(entry, Mapping) else getattr(entry, name, default)


def check_entry(entry: object) -> None:
    """``InvalidConfig`` unless a contents-API answer (a ContentFile, or its JSON) is one base64 file within the
    size limit; a sequence is a directory listing."""
    if isinstance(entry, Sequence):
        raise InvalidConfig("it is a directory, not a file")
    content_type = _field(entry, "type", "file")
    if content_type != "file":
        raise InvalidConfig(f"it is a {content_type}, not a file")
    size = _field(entry, "size", None)
    if isinstance(size, int) and size > CONFIG_MAX_BYTES:
        raise InvalidConfig(too_big(size))
    encoding = _field(entry, "encoding", "base64")
    if encoding != "base64":
        raise InvalidConfig(f"unsupported encoding {encoding!r}, not base64")


def decode_answer(answer: object) -> bytes:
    """The file's bytes from the contents API's parsed JSON answer; ``InvalidConfig`` when it is not one usable
    file, ``TypeError`` when the answer is neither an object nor a listing."""
    if not isinstance(answer, Mapping | list):
        raise TypeError(f"the contents API answered a {type(answer).__name__}, not an object")
    check_entry(answer)
    content = _field(answer, "content", None)
    if not isinstance(content, str):
        raise InvalidConfig(f"its content is {shown(content)}, not base64 text")
    try:
        return base64.b64decode(content)
    except ValueError as exc:
        raise InvalidConfig(f"its content is not valid base64: {exc}") from exc


def check_stat(st: os.stat_result, path: Path) -> None:
    if stat.S_ISLNK(st.st_mode):
        raise InvalidConfig("it is a symlink, not a file")
    if stat.S_ISDIR(st.st_mode):
        raise IsADirectoryError(errno.EISDIR, "Is a directory", str(path))
    if not stat.S_ISREG(st.st_mode):
        raise InvalidConfig("it is not a regular file")
    if st.st_size > CONFIG_MAX_BYTES:
        raise InvalidConfig(too_big(st.st_size))
