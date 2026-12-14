"""Shape checks for knowledge sources, mirroring src/knowledge.pkl for JSON that
did not come through the typed schema: required fields, value types, path
syntax and the simple constraints. Field names are the wire contract."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Mapping

from .openapi_schema import _PATH

if TYPE_CHECKING:  # pragma: no cover
    from .validation import _Findings

ACTION = re.compile(r"[^.\s]+\.[^.\s]+")

# Value kinds: "str" non-empty string, "path" dotted path, "path0" path or "",
# "action", "bool", ("int", lo, hi), ("enum", ...), ("obj", Class),
# ("map", kind), ("pmap", kind) keyed by paths, ("list", kind), ("nonempty", kind).
# Field suffix "?" = nullable (absent or null); "=" = has a default (may be absent, never null).
_ARGS = ("map", "str_any")
_PAGES = ("obj", "Pages")
SCHEMA: dict[str, dict[str, Any]] = {
    "Source": {
        "doc": "str", "full": ("obj", "Scan"), "incremental?": ("obj", "Changes"), "reader": ("obj", "Reader"),
        "containers=": ("map", ("obj", "ContainerList")), "complete=": "bool",
    },
    "Scan": {
        "action": "action", "arguments=": _ARGS, "items": ("obj", "ResponseField"), "id": "path",
        "title?": "path", "url?": "path", "urlBase?": "path", "modified?": "path", "type?": "path",
        "containerOf=": ("list", ("obj", "Ref")), "scopes=": ("map", ("obj", "Scope")),
        "skipWhen=": ("pmap", ("list", "str_any")), "incompleteWhen?": "path", "pages?": _PAGES,
    },
    "Ref": {"path": "path", "kinds": ("nonempty", ("list", "str"))},
    "Scope": {"argument?": "str", "arguments=": _ARGS, "coverage": ("enum", "direct", "subtree")},
    "ContainerList": {
        "action": "action", "arguments=": _ARGS, "items": ("obj", "ResponseField"), "id": "path",
        "title": "path", "url?": "path", "urlBase?": "path", "resource?": "str", "parentOf=": ("list", ("obj", "Ref")), "incompleteWhen?": "path",
        "scopes=": ("map", ("obj", "Scope")), "pages?": _PAGES,
    },
    "Changes": {
        "action": "action", "arguments=": _ARGS, "baseline": "action", "baselineArguments=": _ARGS,
        "baselineField": "path", "items": ("obj", "ResponseField"), "eventType?": "path",
        "events": ("nonempty", ("map", ("obj", "Event"))), "lookup?": ("obj", "Lookup"),
        "containerLookup=": ("map", ("obj", "Lookup")), "perContainer?": "str", "perContainerArgument?": "str",
        "pages": _PAGES, "checkpoint": _PAGES, "expired=": ("int", 400, 599),
    },
    "Lookup": {"action": "action", "id": "str", "arguments=": _ARGS, "item=": "path0"},
    "Event": {
        "id": "path", "deleted?": "path", "item?": "path", "container?": "str",
        "containerWhen=": ("map", ("pmap", "str_any")),
    },
    "Pages": {"readFrom": "path", "sendAs": "str", "urlParam?": "str"},
    "Reader": {
        "action": "action", "id": "str", "arguments=": _ARGS,
        "format": ("enum", "text", "markdown", "html", "file"), "content?": "path",
        "parts?": ("obj", "ResponseField"), "partText?": "path", "pages?": _PAGES,
        "children?": ("obj", "Children"), "byType=": ("map", ("obj", "Reader")),
    },
    "Children": {"hasChildren": "path", "id": "path", "maxDepth=": ("int", 1, 10)},
    "ResponseField": {"type=": ("enum", "ResponseField"), "path": "path0"},
}


def is_path(value: Any, *, empty: bool = False) -> bool:
    return isinstance(value, str) and ((empty and value == "") or bool(_PATH.fullmatch(value)))


class ShapeChecker:
    """Reports every shape problem; `ok` stays True only when the value is well formed."""

    def __init__(self, findings: "_Findings"):
        self.findings = findings
        self.ok = True

    def error(self, code: str, where: str, message: str) -> None:
        self.ok = False
        self.findings.error(code, where, message)

    def object(self, value: Any, cls: str, where: str) -> None:
        if not isinstance(value, Mapping):
            self.error("knowledge.shape", where, f"must be an object ({cls})")
            return
        fields = SCHEMA[cls]
        names = {name.rstrip("?=") for name in fields}
        for key in value:
            if key not in names:
                self.error("knowledge.unknown_field", f"{where}.{key}", f"{cls} has no field {key!r}")
        for name, kind in fields.items():
            mark = name[-1] if name[-1] in "?=" else ""
            name = name.rstrip("?=")
            item = value.get(name)
            if mark == "=" and name in value and item is None:
                self.error("knowledge.shape", f"{where}.{name}", f"{cls}.{name} can't be null; omit it for the default")
                continue
            if item is None:
                if not mark:
                    self.error("knowledge.required", f"{where}.{name}", f"{cls}.{name} is required")
                continue
            self.value(item, kind, f"{where}.{name}")

    def value(self, value: Any, kind: Any, where: str) -> None:
        if kind == "str_any":
            if not isinstance(value, str):
                self.error("knowledge.shape", where, "must be a string")
        elif kind == "str":
            if not isinstance(value, str) or not value:
                self.error("knowledge.shape", where, "must be a non-empty string")
        elif kind in ("path", "path0"):
            if not is_path(value, empty=kind == "path0"):
                self.error("knowledge.path", where, f"{value!r} is not a dotted path like a.b[0].c")
        elif kind == "action":
            if not isinstance(value, str) or not ACTION.fullmatch(value):
                self.error("knowledge.action_name", where, f"{value!r} is not Resource.Action")
        elif kind == "bool":
            if not isinstance(value, bool):
                self.error("knowledge.shape", where, "must be true or false")
        elif kind[0] == "int":
            if isinstance(value, bool) or not isinstance(value, int) or not kind[1] <= value <= kind[2]:
                self.error("knowledge.constraint", where, f"must be an integer from {kind[1]} to {kind[2]}")
        elif kind[0] == "enum":
            if not isinstance(value, str) or value not in kind[1:]:
                self.error("knowledge.constraint", where, f"must be one of {', '.join(kind[1:])}")
        elif kind[0] == "obj":
            self.object(value, kind[1], where)
        elif kind[0] == "nonempty":
            if isinstance(value, (Mapping, list, tuple)) and not value:
                self.error("knowledge.constraint", where, "must not be empty")
            self.value(value, kind[1], where)
        elif kind[0] in ("map", "pmap"):
            if not isinstance(value, Mapping):
                self.error("knowledge.shape", where, "must be a mapping")
                return
            for key, item in value.items():
                if kind[0] == "pmap" and not is_path(key):
                    self.error("knowledge.path", f"{where}.{key}", f"{key!r} is not a dotted path like a.b[0].c")
                elif not key:
                    self.error("knowledge.shape", where, "keys must be non-empty")
                self.value(item, kind[1], f"{where}.{key}")
        elif kind[0] == "list":
            if not isinstance(value, (list, tuple)):
                self.error("knowledge.shape", where, "must be a list")
                return
            for index, item in enumerate(value):
                self.value(item, kind[1], f"{where}[{index}]")
