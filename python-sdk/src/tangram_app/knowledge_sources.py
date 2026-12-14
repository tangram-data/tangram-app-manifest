"""Registration checks for knowledge sources (manifest 1.2.0, spec/knowledge.md).

Shapes are checked first (knowledge_shape.py); a source with a malformed shape
gets no further checks. Then: every action named exists and is Read +
Stateless, request arguments are inputs of that action's operation, every
container kind used is declared, readers say where content comes from.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from .knowledge_shape import ShapeChecker, is_path
from .manifest import ActionEffect, ManifestPackage
from .openapi_schema import _EXPANSIONS, _at, _body_schema, _declares_structure, _obj

if TYPE_CHECKING:  # pragma: no cover
    from .validation import OperationParameters, _Findings

_BASE = "manifests/app.pkl#knowledgeSources"


def validate_knowledge_sources(
    package: ManifestPackage,
    operations: Mapping[str, "OperationParameters"],
    findings: "_Findings",
) -> None:
    sources = package.application.knowledge_sources
    if sources is None:
        return
    if not isinstance(sources, Mapping):
        findings.error("knowledge.shape", _BASE, "knowledgeSources must be a mapping of source name to source")
        return
    actions = _actions(package)
    types = {t.name: t for t in package.resource_type_definitions}
    before = len(findings.items)
    _EXPANSIONS.clear()
    for name, source in sources.items():
        where = f"{_BASE}.{name}"
        shape = ShapeChecker(findings)
        if not name:
            shape.error("knowledge.shape", _BASE, "source names must be non-empty")
        shape.object(source, "Source", where)
        if shape.ok:
            _Source(findings, where, actions, operations, source, types).check()
    _EXPANSIONS.clear()
    if len(findings.items) == before:
        findings.ok("knowledge.sources", _BASE, f"{len(sources)} knowledge source(s) declared")


def _actions(package: ManifestPackage) -> dict[str, Any]:
    """`Resource.Action` → the action in the resource type's active version."""
    found: dict[str, Any] = {}
    for resource_type in package.resource_type_definitions:
        versions = [v for v in resource_type.versions if v.version == resource_type.active_version]
        for version in versions or resource_type.versions[-1:]:
            for action in version.actions:
                found[f"{resource_type.name}.{action.name}"] = action
    return found


class _Source:
    def __init__(self, findings, where, actions, operations, source: Mapping[str, Any], types=None):
        self.types = types or {}
        self.findings = findings
        self.where = where
        self.actions = actions
        self.operations = operations
        self.source = source
        self.kinds = set(source.get("containers") or {})

    def error(self, code: str, field: str, message: str) -> None:
        self.findings.error(code, f"{self.where}.{field}", message)

    def check(self) -> None:
        self.listing(self.source["full"], "full")
        for kind, listing in (self.source.get("containers") or {}).items():
            self.listing(listing, f"containers.{kind}")
            self.refs(listing.get("parentOf"), f"containers.{kind}.parentOf")
            if listing.get("resource") is not None:
                self.resource(listing["resource"], f"containers.{kind}.resource")
        if self.source.get("incremental") is not None:
            self.changes(self.source["incremental"])
        self.reader(self.source["reader"], "reader")

    # --- actions and their inputs ----------------------------------------

    def action(self, name: str, field: str) -> bool:
        """True when the action exists (its arguments can then be checked)."""
        action = self.actions.get(name)
        if action is None:
            self.error("knowledge.action_unknown", field, f"{name!r} is not a declared Resource.Action")
            return False
        if action.effective_privilege != "Read":
            self.error(
                "knowledge.action_not_read", field,
                f"{name} needs privilege Read (has {action.effective_privilege or 'none'})",
            )
        if action.effect is not ActionEffect.STATELESS:
            effect = action.effect.value if action.effect else "none"
            self.error("knowledge.action_not_stateless", field, f"{name} must be Stateless (is {effect})")
        return True

    def call(self, name: str, field: str, arguments: dict[str, Any]) -> None:
        """Checks the action at `field`, then each argument (where → name) against its operation."""
        if not self.action(name, field):
            return
        if not self.actions[name].all_open_api_mappings:
            self.error("knowledge.action_unmapped", field, f"{name} has no openApiMapping, so it can't be called")
            return
        ops = [
            self.operations[m.operation_id]
            for m in self.actions[name].all_open_api_mappings
            if m.operation_id in self.operations
        ]
        if not ops:
            return  # a mapped operation missing from the OpenAPI document: reported by the mapping checks
        for where, argument in arguments.items():
            if argument is None:
                continue
            if not any(_accepts(op, argument) for op in ops):
                self.error(
                    "knowledge.argument_unknown", where,
                    f"{argument!r} is not an input of {name} (use parameters.<name> or requestBody.<field>)",
                )

    def listing(self, listing: Mapping[str, Any], field: str) -> None:
        args = _named(listing.get("arguments"), f"{field}.arguments")
        args.update(_pages(listing.get("pages"), f"{field}.pages"))
        for kind, scope in (listing.get("scopes") or {}).items():
            self.kind(kind, f"{field}.scopes.{kind}")
            args[f"{field}.scopes.{kind}.argument"] = scope.get("argument")
            args.update(_named(scope.get("arguments"), f"{field}.scopes.{kind}.arguments"))
        self.call(listing["action"], f"{field}.action", args)
        self.refs(listing.get("containerOf"), f"{field}.containerOf")
        if listing.get("urlBase") is not None and listing.get("url") is None:
            self.error("knowledge.url_base", f"{field}.urlBase", "urlBase prefixes url; declare url too")

    def lookup(self, lookup: Mapping[str, Any], field: str) -> None:
        args = _named(lookup.get("arguments"), f"{field}.arguments")
        args[f"{field}.id"] = lookup["id"]
        self.call(lookup["action"], f"{field}.action", args)

    # --- containers ------------------------------------------------------

    def kind(self, kind: str, field: str) -> None:
        if kind not in self.kinds:
            self.error("knowledge.container_unknown", field, f"container kind {kind!r} is not declared in containers")

    def resource(self, name: str, field: str) -> None:
        """A container's resource type: the app's own, named by its id alone under the workspace."""
        declared = self.types.get(name)
        if declared is None:
            self.error("knowledge.resource_unknown", field, f"{name!r} is not a resource type this app declares")
        elif declared.scope_type is None or (declared.scope_type.app.group, declared.scope_type.app.name,
                                             declared.scope_type.name) != ("ai.tangram-os", "core", "Workspace"):
            self.error(
                "knowledge.resource_scope", field,
                f"{name} must be scoped to the workspace (scopeType = r.WORKSPACE_TYPE), so a container id names it",
            )

    def refs(self, refs: Any, field: str) -> None:
        for index, ref in enumerate(refs or ()):
            for kind in ref["kinds"]:
                self.kind(kind, f"{field}[{index}].kinds")

    # --- incremental -----------------------------------------------------

    def changes(self, changes: Mapping[str, Any]) -> None:
        field = "incremental"
        per, per_arg = changes.get("perContainer"), changes.get("perContainerArgument")
        args = _named(changes.get("arguments"), f"{field}.arguments")
        args.update(_pages(changes["pages"], f"{field}.pages"))
        args.update(_pages(changes["checkpoint"], f"{field}.checkpoint"))
        args[f"{field}.perContainerArgument"] = per_arg
        self.call(changes["action"], f"{field}.action", args)
        base_args = _named(changes.get("baselineArguments"), f"{field}.baselineArguments")
        base_args[f"{field}.perContainerArgument"] = per_arg
        self.call(changes["baseline"], f"{field}.baseline", base_args)
        if changes.get("lookup") is not None:
            self.lookup(changes["lookup"], f"{field}.lookup")
        for kind, lookup in (changes.get("containerLookup") or {}).items():
            self.kind(kind, f"{field}.containerLookup.{kind}")
            self.lookup(lookup, f"{field}.containerLookup.{kind}")
        events = changes["events"]
        if changes.get("eventType") is None and set(events) != {"default"}:
            self.error(
                "knowledge.events_default", f"{field}.events",
                "without eventType, the only event must be keyed \"default\"",
            )
        for key, event in events.items():
            if event.get("container") is not None:
                self.kind(event["container"], f"{field}.events.{key}.container")
            for kind in event.get("containerWhen") or {}:
                self.kind(kind, f"{field}.events.{key}.containerWhen.{kind}")
        if (per is None) != (per_arg is None):
            self.error(
                "knowledge.per_container", f"{field}.perContainer",
                "perContainer and perContainerArgument are set together",
            )
        if per is not None:
            self.kind(per, f"{field}.perContainer")

    # --- readers ---------------------------------------------------------

    def reader(self, reader: Mapping[str, Any], field: str) -> None:
        args = _named(reader.get("arguments"), f"{field}.arguments")
        args[f"{field}.id"] = reader["id"]
        args.update(_pages(reader.get("pages"), f"{field}.pages"))
        self.call(reader["action"], f"{field}.action", args)
        fmt = reader["format"]
        has_content = reader.get("content") is not None
        has_parts = reader.get("parts") is not None
        if fmt == "file":
            if has_content or has_parts:
                self.error(
                    "knowledge.file_content", f"{field}.content",
                    "a file reader takes the raw answer; remove content/parts",
                )
        elif not (has_content or has_parts):
            self.error("knowledge.reader_content", f"{field}.content", f"a {fmt} reader needs content or parts")
        if has_content and has_parts:
            self.error("knowledge.reader_content", f"{field}.parts", "set content or parts, not both")
        if has_parts != (reader.get("partText") is not None):
            self.error("knowledge.reader_parts", f"{field}.partText", "parts and partText are set together")
        if reader.get("children") is not None and not has_parts:
            self.error("knowledge.reader_children", f"{field}.children", "children walk parts; declare parts")
        by_type = reader.get("byType") or {}
        if by_type and self.source["full"].get("type") is None:
            self.error("knowledge.reader_by_type", f"{field}.byType", "byType needs full.type to pick a reader")
        for key, nested in by_type.items():
            self.reader(nested, f"{field}.byType.{key}")


def _named(arguments: Any, field: str) -> dict[str, Any]:
    return {f"{field}.{name}": name for name in (arguments or {})}


def _pages(pages: Any, field: str) -> dict[str, Any]:
    return {} if pages is None else {f"{field}.sendAs": pages["sendAs"]}


def _accepts(operation: "OperationParameters", argument: str) -> bool:
    if argument.startswith("parameters."):
        name = argument[len("parameters."):]
        headers = {h.lower() for h in operation.header}
        return name in operation.path | operation.query | operation.cookie or name.lower() in headers
    if argument == "requestBody":
        rest = None
    elif argument.startswith("requestBody.") and is_path(argument[len("requestBody."):]):
        rest = argument[len("requestBody."):]
    else:
        return False
    if operation.operation is None:
        return False
    document = _obj(operation.document)
    body = _body_schema(document, _obj(operation.operation))
    if body is None:
        return False
    if rest is None or not _declares_structure(document, body):
        return True
    return _at(document, body, rest) is not None
