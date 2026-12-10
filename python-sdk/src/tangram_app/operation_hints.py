"""Registration checks for operation hints (manifest 1.1.0, spec/operations.md).

The Pkl schema already checks shapes; these checks need the OpenAPI document:
every location exists on its operation, units sit on numeric inputs, the read
behind `readCurrent` fits, search inputs are strings, `openWith` targets exist.
Malformed hints or OpenAPI never crash the validator; they are reported.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from .manifest import ApplicationType, ManifestPackage

if TYPE_CHECKING:  # pragma: no cover
    from .validation import OperationParameters, _Findings

_MAX_DEPTH = 32
_PATH = re.compile(r"(?:[^.\[\]]+|\[\d+\])(?:\[\d+\])*(?:\.[^.\[\]]+(?:\[\d+\])*)*")
_SEGMENT = re.compile(r"([^.\[\]]+)|\[(\d+)\]")
_PARAMETER_LOCATIONS = {"PathParam": "path", "QueryParam": "query", "HeaderParam": "header"}


def _obj(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def validate_operation_hints(
    package: ManifestPackage,
    operations: Mapping[str, "OperationParameters"],
    findings: "_Findings",
) -> None:
    _EXPANSIONS.clear()
    actions = {
        (resource_type.name, action.name)
        for resource_type in package.resource_type_definitions
        for version in resource_type.versions
        for action in version.actions
    }
    for resource_type in package.resource_type_definitions:
        # operationId -> effect of the action mapping it, within this resource type
        effects = {
            mapping.operation_id: (action.effect.value if action.effect else None)
            for version in resource_type.versions
            for action in version.actions
            for mapping in action.all_open_api_mappings
        }
        for version in resource_type.versions:
            for action in version.actions:
                for mapping in action.all_open_api_mappings:
                    hints = mapping.hints
                    operation = operations.get(mapping.operation_id)
                    if not hints or operation is None or operation.operation is None:
                        continue  # a missing operation is reported by the mapping checks
                    where = (
                        "manifests/api/resources.pkl#"
                        f"{resource_type.name}.{version.version}.{action.name}"
                        f"[{mapping.operation_id}]"
                    )
                    _Checker(operation, findings, where).check(
                        hints, operations, effects, actions, package.application.app_type
                    )
    _EXPANSIONS.clear()


class _Checker:
    def __init__(self, operation: "OperationParameters", findings: "_Findings", where: str):
        self.operation = operation
        self.raw = _obj(operation.operation)
        self.document = _obj(operation.document)
        self.findings = findings
        self.where = where

    def error(self, code: str, message: str) -> None:
        self.findings.error(code, self.where, message)

    def check(self, hints, operations, effects, actions, app_type) -> None:
        units = hints.get("inputUnits")
        if units is not None and not isinstance(units, (list, tuple)):
            self.error("hints.shape", "inputUnits must be a list")
        for unit in _list(units):
            if not isinstance(unit, Mapping):
                self.error("hints.shape", "inputUnits entries must be objects")
                continue
            self.input(unit.get("input"), "inputUnits", numeric=True)
        for name, run in (
            ("readCurrent", lambda v: self.read_current(v, operations, effects)),
            ("search", lambda v: self.search(v, actions)),
            ("agentView", self.agent_view),
        ):
            value = hints.get(name)
            if value is None:
                continue
            if not isinstance(value, Mapping):
                self.error("hints.shape", f"{name} must be an object")
                continue
            run(value)
        if hints.get("responseTransform") is not None and app_type is not ApplicationType.CONNECTOR:
            self.error(
                "hints.transform_connector_only",
                "responseTransform is for Connector apps; an app with a backend returns readable data itself",
            )

    # --- request inputs ---------------------------------------------------

    def input(self, location: Any, field: str, *, numeric: bool = False, string: bool = False) -> None:
        schema = self.request_schema(location, field)
        if schema is None:
            return
        kinds = _types_of(self.document, schema) or {"any"}
        if numeric and not (kinds and kinds <= {"integer", "number"}):
            self.error("hints.not_numeric", f"{field}: {_describe(location)} must be an integer or number input")
        if string and kinds != {"string"}:
            self.error("hints.not_string", f"{field}: {_describe(location)} must be a string input")

    def request_schema(self, location: Any, field: str) -> Mapping[str, Any] | None:
        """The input's schema, or None after reporting that it doesn't exist."""
        if not isinstance(location, Mapping):
            self.error("hints.location", f"{field}: not a location")
            return None
        kind = location.get("type")
        kind = kind if isinstance(kind, str) else None
        if kind in _PARAMETER_LOCATIONS:
            where = _PARAMETER_LOCATIONS[kind]
            name = str(location.get("name", ""))
            schema = _parameter_schema(self.document, self.raw, where, name)
            if schema is None:
                self.error("hints.input_missing", f"{field}: {where} parameter {name!r} is not declared")
            return schema
        if kind == "BodyField":
            body = _body_schema(self.document, self.raw)
            schema = None if body is None else _at(self.document, body, str(location.get("path", "")))
            if schema is None:
                self.error(
                    "hints.input_missing",
                    f"{field}: request body field {location.get('path')!r} is not in the request body schema",
                )
            return schema
        self.error("hints.location", f"{field}: {kind!r} is not a request location")
        return None

    # --- this operation's own answer ------------------------------------------

    def own_answer(self, location: Any, field: str) -> None:
        """A ResponseField in this operation's 200 answer; checked only when that answer is typed."""
        if location is None:
            return
        if not isinstance(location, Mapping) or location.get("type") != "ResponseField":
            self.error("hints.location", f"{field}: must be a ResponseField")
            return
        answer, _ = _ok_response(self.document, self.raw)
        if answer is None or not _declares_structure(self.document, answer):
            self.findings.warn(
                "hints.answer_untyped",
                self.where,
                f"{field}: the 200 response has no typed schema, so {location.get('path')!r} can't be checked",
            )
        elif _at(self.document, answer, str(location.get("path", ""))) is None:
            self.error("hints.answer_path", f"{field}: {location.get('path')!r} is not in the 200 response schema")

    # --- readCurrent -------------------------------------------------------

    def read_current(self, declared, operations, effects) -> None:
        read_id = declared.get("operationId")
        read = operations.get(read_id) if isinstance(read_id, str) else None
        if read is None or read.operation is None:
            self.error("hints.read_operation", f"readCurrent: operation {read_id!r} was not found")
            return
        if read_id not in effects:
            self.error("hints.read_operation", f"readCurrent: {read_id!r} is not an operation of this resource type")
            return
        if effects[read_id] != "Stateless":
            self.error("hints.read_not_stateless", f"readCurrent: {read_id!r} must belong to a Stateless action")
        missing = sorted(read.path - self.operation.path)
        if missing:
            self.error(
                "hints.read_path_params",
                f"readCurrent: {read_id!r} needs path parameters this operation doesn't have: {', '.join(missing)}",
            )
        read_document = _obj(read.document)
        answer, headers = _ok_response(read_document, _obj(read.operation))
        if answer is not None and not _declares_structure(read_document, answer):
            answer = None
        values = _obj(declared.get("values"))
        if answer is None:
            self.error("hints.read_untyped", f"readCurrent: {read_id!r} needs a typed 200 response schema")
        elif _at(read_document, answer, str(values.get("path", ""))) is None:
            self.error(
                "hints.values_path",
                f"readCurrent.values: {values.get('path')!r} is not in {read_id!r}'s 200 response schema",
            )
        revision = declared.get("revision")
        if revision is None:
            return
        if not isinstance(revision, Mapping):
            self.error("hints.shape", "readCurrent.revision must be an object")
            return
        source = _obj(revision.get("readFrom"))
        if source.get("type") == "ResponseHeader":
            if str(source.get("name", "")).lower() not in headers:
                self.error(
                    "hints.revision_read_from",
                    f"readCurrent.revision.readFrom: {read_id!r} doesn't declare response header {source.get('name')!r}",
                )
        elif answer is not None and _at(read_document, answer, str(source.get("path", ""))) is None:
            self.error(
                "hints.revision_read_from",
                f"readCurrent.revision.readFrom: {source.get('path')!r} is not in {read_id!r}'s 200 response schema",
            )
        self.input(revision.get("sendAs"), "readCurrent.revision.sendAs", string=True)

    # --- search and agentView -----------------------------------------------

    def search(self, declared, actions) -> None:
        if declared.get("query") is not None:
            self.input(declared["query"], "search.query", string=True)
        self.own_answer(_obj(declared.get("hits")).get("items"), "search.hits.items")
        open_with = declared.get("openWith")
        if open_with is not None and not isinstance(open_with, Mapping):
            self.error("hints.shape", "search.openWith must be an object")
        for kind, target in _obj(open_with).items():
            resource, _, action = str(target).partition(".")
            if (resource, action) not in actions:
                self.error("hints.open_with", f"search.openWith[{kind!r}]: {target!r} is not a declared action")

    def agent_view(self, declared) -> None:
        self.own_answer(_obj(declared.get("document")).get("items"), "agentView.document.items")


# --- OpenAPI helpers --------------------------------------------------------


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
    """Whether the schema says anything about its shape (a type, properties or items)."""
    return _types_of(document, schema) is not None or any(
        isinstance(v.get("properties"), Mapping)
        or v.get("items") is not None
        or isinstance(v.get("prefixItems"), list)
        or isinstance(v.get("additionalProperties"), Mapping)
        or isinstance(v.get("patternProperties"), Mapping)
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


def _describe(location: Any) -> str:
    location = _obj(location)
    return f"{location.get('type')} {location.get('name') or location.get('path')!r}"
