"""OpenAPI schema walking for the operation-hint checks (operation_hints.py).

Follows `$ref` chains (OpenAPI 3.1 siblings included), allOf/anyOf/oneOf,
maps, pattern properties and tuples; every walk is cycle-safe and visits a
shared schema once.
"""

from __future__ import annotations

import re
from typing import Any, Iterator, Mapping

_MAX_DEPTH = 32
_PATH = re.compile(r"(?:[^.\[\]]+|\[\d+\])(?:\[\d+\])*(?:\.[^.\[\]]+(?:\[\d+\])*)*")
_SEGMENT = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def _obj(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _resolve(document: Mapping[str, Any], node: Any) -> Any:
    for _ in range(_MAX_DEPTH):
        if not isinstance(node, Mapping) or not isinstance(node.get("$ref"), str):
            return node
        reference = node["$ref"]
        if not reference.startswith("#/"):
            return None
        target: Any = document
        for part in reference[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            target = target.get(part) if isinstance(target, Mapping) else None
        node = target
    return None


def _lookup(document: Mapping[str, Any], reference: str) -> Any:
    """One `$ref` hop inside the document (no further following)."""
    if not reference.startswith("#/"):
        return None
    target: Any = document
    for part in reference[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        target = target.get(part) if isinstance(target, Mapping) else None
    return target


# node id -> (node, expansion); holding the node keeps its id unique. Cleared per validation run.
_EXPANSIONS: dict[int, tuple[Any, Any]] = {}


def _schema(document: Mapping[str, Any], node: Any, depth: int = 0) -> Any:
    """A schema with its `$ref` chain followed; OpenAPI 3.1 keywords next to a
    `$ref`, at any hop of the chain, still apply. The same node always expands
    to the same object, so identity-based cycle checks keep working."""
    if not isinstance(node, Mapping) or not isinstance(node.get("$ref"), str):
        return node
    cached = _EXPANSIONS.get(id(node))
    if cached is not None and cached[0] is node:
        return cached[1]
    _EXPANSIONS[id(node)] = (node, None)  # a chain back to this node expands to nothing
    target = None
    if depth <= _MAX_DEPTH:
        target = _schema(document, _lookup(document, node["$ref"]), depth + 1)
        if target is True:  # the boolean schema `true` accepts anything
            target = {}
        siblings = {k: v for k, v in node.items() if k != "$ref"}
        if siblings and isinstance(target, Mapping):
            target = {"allOf": [target, siblings]}
    _EXPANSIONS[id(node)] = (node, target)
    return target


def _variants(document: Mapping[str, Any], schema: Any) -> Iterator[Mapping[str, Any]]:
    """Every schema that may describe the value: the schema itself, its allOf parts
    and its non-null anyOf/oneOf branches. Each schema is visited once."""
    stack, seen = [schema], {}  # id -> schema, which keeps it alive so ids stay unique
    while stack:
        current = _schema(document, stack.pop())
        if not isinstance(current, Mapping) or id(current) in seen or len(seen) > 512:
            continue
        seen[id(current)] = current
        yield current
        for key in ("allOf", "anyOf", "oneOf"):
            for part in _list(current.get(key)):
                if _obj(_schema(document, part)).get("type") != "null":
                    stack.append(part)


def _meet(a: set[str], b: set[str]) -> set[str]:
    both = a & b
    if ("number" in a and "integer" in b) or ("integer" in a and "number" in b):
        both.add("integer")
    return both


def _types_of(document: Mapping[str, Any], schema: Any, memo: dict[int, tuple[Any, Any]] | None = None) -> set[str] | None:
    """The JSON types a value may have; None when the schema doesn't constrain it.
    A schema met again while it is being evaluated (a cycle) constrains nothing."""
    memo = {} if memo is None else memo
    schema = _schema(document, schema)
    if not isinstance(schema, Mapping):
        return None
    key = id(schema)
    if key in memo:
        return memo[key][1]
    memo[key] = (schema, None)  # in progress: a cycle back here adds no constraint; holding schema keeps its id unique
    kind = schema.get("type")
    own: set[str] | None = None
    if isinstance(kind, (str, list)):
        own = {k for k in ([kind] if isinstance(kind, str) else kind) if isinstance(k, str) and k != "null"}
    values = [schema["const"]] if "const" in schema else _list(schema.get("enum")) if "enum" in schema else None
    if values is not None:  # the listed values decide the type
        listed = {_json_type(v) for v in values} - {"null"}
        own = listed if own is None else _meet(own, listed)
    for part in _list(schema.get("allOf")):
        t = _types_of(document, part, memo)
        if t is not None:
            own = t if own is None else _meet(own, t)
    for name in ("anyOf", "oneOf"):
        branches = [b for b in _list(schema.get(name)) if _obj(_schema(document, b)).get("type") != "null"]
        if not branches:
            continue
        union: set[str] | None = set()
        for branch in branches:
            t = _types_of(document, branch, memo)
            if t is None:  # an unconstrained branch: the union constrains nothing
                union = None
                break
            union |= t
        if union is not None:
            own = union if own is None else _meet(own, union)
    memo[key] = (schema, own)
    return own


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "array" if isinstance(value, (list, tuple)) else "object"


def _declares_structure(document: Mapping[str, Any], schema: Any) -> bool:
    """Whether the schema says anything about its shape (a type, properties or items).
    A bare `type: object` names no fields, so it counts as untyped."""
    types = _types_of(document, schema)
    return (types is not None and types != {"object"}) or any(
        isinstance(v.get("properties"), Mapping)
        or v.get("items") is not None
        or isinstance(v.get("prefixItems"), list)
        or isinstance(v.get("additionalProperties"), Mapping)
        or v.get("additionalProperties") is False  # a closed object: no field exists
        or isinstance(v.get("patternProperties"), Mapping)
        or "const" in v
        or "enum" in v
        for v in _variants(document, schema)
    )


def _child(
    document: Mapping[str, Any],
    schema: Any,
    name: str,
    index: str,
    memo: dict[tuple[int, str, str], tuple[Any, Any]] | None = None,
) -> Mapping[str, Any] | None:
    """The schema of one path step, keeping composition: allOf parts all apply,
    anyOf/oneOf branches are alternatives (a branch not defining the step is
    unconstrained there), and a map's value schema covers any key. None when
    nothing defines the step. Each (schema, step) is worked out once; a cycle
    back to a schema in progress defines nothing."""
    memo = {} if memo is None else memo
    schema = _schema(document, schema)
    if not isinstance(schema, Mapping):
        return None
    key = (id(schema), name, index)
    if key in memo:
        return memo[key][1]
    memo[key] = (schema, None)  # holding schema keeps its id unique
    if _forbids(document, schema, name, index):
        return None  # a value of this schema can't have the step
    parts: list[Mapping[str, Any]] = []
    if index:
        tuple_items = _list(schema.get("prefixItems"))
        candidates = [tuple_items[int(index)] if int(index) < len(tuple_items) else schema.get("items")]
    else:
        # the named property and every matching pattern apply; the map's value schema only for other keys
        properties = _obj(schema.get("properties"))
        patterns = [v for p, v in _obj(schema.get("patternProperties")).items() if _matches(p, name)]
        candidates = ([properties[name]] if name in properties else []) + patterns
        if not candidates:
            candidates = [schema.get("additionalProperties")]
    for candidate in candidates:
        candidate = _schema(document, candidate)
        if candidate is True:  # the boolean schema `true`: the step exists, unconstrained
            candidate = {}
        if isinstance(candidate, Mapping):
            parts.append(candidate)
    for part in _list(schema.get("allOf")):
        child = _child(document, part, name, index, memo)
        if child is not None:
            parts.append(child)
    for composition in ("anyOf", "oneOf"):
        branches = [b for b in _list(schema.get(composition)) if _obj(_schema(document, b)).get("type") != "null"]
        alternatives, defined = [], False
        for branch in branches:
            if _forbids(document, branch, name, index):
                continue  # a value of this branch can't have the step at all
            child = _child(document, branch, name, index, memo)
            if child is not None:
                alternatives.append(child)
                defined = True
            else:
                alternatives.append({})  # the branch leaves this step open
        if defined:
            parts.append({"anyOf": alternatives})
    result = None if not parts else parts[0] if len(parts) == 1 else {"allOf": parts}
    memo[key] = (schema, result)
    return result


def _forbids(
    document: Mapping[str, Any],
    schema: Any,
    name: str,
    index: str,
    memo: dict[int, tuple[Any, bool]] | None = None,
    active: set[int] | None = None,
) -> bool:
    """Whether a value of this schema can't have the step: its types exclude
    objects (or arrays, for an index); a closed object (`additionalProperties:
    false`) rules the key out; the array is too short for the index; an allOf
    part forbids it; or every anyOf/oneOf alternative does. A cycle back to a
    schema being checked forbids nothing."""
    memo = {} if memo is None else memo  # id -> (schema, result); holding schema keeps ids unique
    active = set() if active is None else active
    current = _schema(document, schema)
    if current is False:
        return True
    if not isinstance(current, Mapping) or id(current) in active or len(memo) > 512:
        return False
    key = id(current)
    if key in memo:
        return memo[key][1]
    active.add(key)
    result = _forbids_here(document, current, name, index) or any(
        _forbids(document, part, name, index, memo, active) for part in _list(current.get("allOf"))
    )
    for composition in ("anyOf", "oneOf"):
        if result:
            break
        branches = [b for b in _list(current.get(composition)) if _obj(_schema(document, b)).get("type") != "null"]
        result = bool(branches) and all(_forbids(document, b, name, index, memo, active) for b in branches)
    active.discard(key)
    memo[key] = (current, result)
    return result


def _forbids_here(document: Mapping[str, Any], schema: Mapping[str, Any], name: str, index: str) -> bool:
    kinds = _types_of(document, schema)
    if kinds is not None and ("array" if index else "object") not in kinds:
        return True
    if index:
        position = int(index)
        limit = schema.get("maxItems")
        if isinstance(limit, int) and not isinstance(limit, bool) and position >= limit:
            return True
        closed = schema.get("items") is False or schema.get("additionalItems") is False
        return closed and position >= len(_list(schema.get("prefixItems")))
    properties = _obj(schema.get("properties"))
    if _schema(document, properties.get(name)) is False:
        return True  # `memoryMi: false`: the property must not appear
    patterns = [v for p, v in _obj(schema.get("patternProperties")).items() if _matches(p, name)]
    if any(_schema(document, v) is False for v in patterns):
        return True
    return schema.get("additionalProperties") is False and name not in properties and not patterns


def _matches(pattern: Any, name: str) -> bool:
    try:
        return isinstance(pattern, str) and re.search(pattern, name) is not None
    except re.error:
        return False


def _at(document: Mapping[str, Any], schema: Any, path: str) -> Mapping[str, Any] | None:
    """The schema at a dotted path with inline indices (`items[0].name`), or None."""
    node = _schema(document, schema)
    if not isinstance(node, Mapping) or not _PATH.fullmatch(path):
        return None
    memo: dict[tuple[int, str, str], tuple[Any, Any]] = {}
    for name, index in _SEGMENT.findall(path):
        node = _child(document, node, name, index, memo)
        if node is None:
            return None
    return node


def _path_item_parameters(document: Mapping[str, Any], operation: Mapping[str, Any]) -> list[Any]:
    for item in _obj(document.get("paths")).values():
        if isinstance(item, Mapping) and any(value is operation for value in item.values()):
            return _list(item.get("parameters"))
    return []


def _parameter_schema(
    document: Mapping[str, Any], operation: Mapping[str, Any], where: str, name: str
) -> Mapping[str, Any] | None:
    # operation-level parameters override path-level ones with the same (name, in)
    parameters = _path_item_parameters(document, operation) + _list(operation.get("parameters"))
    found = None
    for parameter in parameters:
        parameter = _obj(_resolve(document, parameter))
        if parameter.get("in") != where:
            continue
        declared = str(parameter.get("name", ""))
        if declared == name or (where == "header" and declared.lower() == name.lower()):
            schema = parameter.get("schema")
            if schema is None:
                schema = _json_schema(document, parameter.get("content"))
            found = _obj(_schema(document, schema))
    return found


def _json_schema(document: Mapping[str, Any], content: Any) -> Any:
    content = _obj(_resolve(document, content))
    if not content:
        return None
    media = content.get("application/json")
    if media is None:
        media = next(iter(content.values()))
    return _obj(_resolve(document, media)).get("schema")


def _body_schema(document: Mapping[str, Any], operation: Mapping[str, Any]) -> Any:
    body = _obj(_resolve(document, operation.get("requestBody")))
    return _json_schema(document, body.get("content"))


def _ok_response(document: Mapping[str, Any], operation: Mapping[str, Any]) -> tuple[Any, set[str]]:
    """The 200 response's body schema and its header names (lower case)."""
    responses = _obj(operation.get("responses"))
    response = responses.get("200", responses.get(200))
    response = _obj(_resolve(document, response))
    headers = {str(h).lower() for h in _obj(response.get("headers"))}
    return _json_schema(document, response.get("content")), headers
