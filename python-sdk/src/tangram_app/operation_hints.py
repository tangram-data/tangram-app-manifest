"""Registration checks for operation hints (manifest 1.1.0, spec/operations.md).

The Pkl schema already checks shapes; these checks need the OpenAPI document:
every location exists on its operation, units sit on numeric inputs, the read
behind `readCurrent` fits, search inputs are strings, `openWith` targets exist.
Malformed hints or OpenAPI never crash the validator; they are reported.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from .manifest import ApplicationType, ManifestPackage
from .openapi_schema import (
    _EXPANSIONS,
    _at,
    _body_schema,
    _declares_structure,
    _list,
    _obj,
    _ok_response,
    _parameter_schema,
    _types_of,
)

if TYPE_CHECKING:  # pragma: no cover
    from .validation import OperationParameters, _Findings

_PARAMETER_LOCATIONS = {"PathParam": "path", "QueryParam": "query", "HeaderParam": "header"}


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
        values = declared.get("values")
        path = values.get("path") if isinstance(values, Mapping) and values.get("type") == "ResponseField" else None
        if not isinstance(path, str):
            self.error("hints.location", "readCurrent.values: must be a ResponseField")
        if answer is None:
            self.error("hints.read_untyped", f"readCurrent: {read_id!r} needs a typed 200 response schema")
        elif isinstance(path, str) and path and _at(read_document, answer, path) is None:  # "" = whole answer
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


def _describe(location: Any) -> str:
    location = _obj(location)
    return f"{location.get('type')} {location.get('name') or location.get('path')!r}"
