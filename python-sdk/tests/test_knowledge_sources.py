from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest

from tangram_app.knowledge_sources import validate_knowledge_sources
from tangram_app.manifest import AppResourceTypeDefinition, Application, ManifestPackage
from tangram_app.os_compat import MANIFEST_SCHEMAS
from tangram_app.validation import OperationParameters, _Findings

FIXTURES = Path(__file__).parent / "fixtures" / "knowledge"
# Rendered from examples/knowledge/{confluence,drive}.pkl.
CONFLUENCE = json.loads((FIXTURES / "confluence.json").read_text())
DRIVE = json.loads((FIXTURES / "drive.json").read_text())
# Rendered from examples/knowledge/folders.pkl (its `knowledgeSources`).
FOLDERS = json.loads((FIXTURES / "folders.json").read_text())["knowledgeSources"]


WORKSPACE = {"app": {"group": "ai.tangram-os", "name": "core"}, "name": "Workspace"}


def _type(name, *actions, scope=None):
    return AppResourceTypeDefinition.from_dict(
        {
            "name": name,
            **({"scopeType": scope} if scope else {}),
            "activeVersion": "v1",
            "versions": [{
                "version": "v1",
                "served": True,
                "actions": [
                    {"name": a, "effect": effect, "privilege": privilege, "idempotent": True, "doc": a,
                     "openApiMapping": {"operationId": f"{name}{a}"}}
                    for a, effect, privilege in actions
                ],
            }],
        },
        name,
    )


def _read(name):
    return (name, "Stateless", "Read")


RESOURCE_TYPES = (
    _type("Space", _read("List")),
    _type("Page", _read("List"), _read("Get"), ("Update", "Reversible", "Write"), ("Peek", "Stateless", "Describe")),
    _type("Drive", _read("List"), _read("Get")),
    _type("File", _read("Get"), _read("Search"), _read("Download"), _read("Export")),
    _type("Change", _read("List"), _read("StartPageToken")),
    _type("Folder", _read("ListAll"), scope=WORKSPACE),
    _type("Note", _read("ListAll"), _read("Get"), scope={"app": {"group": "com.example", "name": "x"}, "name": "Folder"}),
)


def _parameter_names(value):
    """Every `parameters.<name>` the example fixtures send, as one permissive input set."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key.startswith("parameters."):
                yield key.split(".", 1)[1]
            yield from _parameter_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from _parameter_names(item)
    elif isinstance(value, str) and value.startswith("parameters."):
        yield value.split(".", 1)[1]


_NAMES = frozenset(_parameter_names([CONFLUENCE, DRIVE, FOLDERS])) | {"filter[id]"}
BODY_DOC = {"openapi": "3.0.3", "paths": {}}
BODY_OP = {"requestBody": {"content": {"application/json": {"schema": {
    "type": "object", "properties": {"start_cursor": {"type": "string"}}}}}}}
OPERATIONS = {
    f"{t.name}{a.name}": OperationParameters(frozenset(), _NAMES, frozenset({"X-Trace"}), frozenset())
    for t in RESOURCE_TYPES for a in t.active.actions
}
OPERATIONS["PageList"] = OperationParameters(
    frozenset(), _NAMES, frozenset(), frozenset(), operation=BODY_OP, document=BODY_DOC
)


def _validate(sources, resource_types=RESOURCE_TYPES):
    app = Application.from_dict({
        "manifestSpecVersion": "v1", "group": "com.example", "name": "x", "version": "0.1.0",
        "appType": "Connector", "knowledgeSources": sources,
    })
    package = ManifestPackage(app, resource_types, (), (), None, None, None, Path("."))
    findings = _Findings()
    validate_knowledge_sources(package, OPERATIONS, findings)
    return findings.items


def _errors(sources, resource_types=RESOURCE_TYPES):
    return {(f.code, f.path.split("#", 1)[1]) for f in _validate(sources, resource_types) if f.severity.value == "error"}


class KnowledgeSourcesTest(unittest.TestCase):
    def test_examples_are_valid(self):
        for sources in (CONFLUENCE, DRIVE, FOLDERS, {**CONFLUENCE, **DRIVE}):
            items = _validate(sources)
            self.assertEqual([f.code for f in items], ["knowledge.sources"], items)

    def test_absent_is_silent(self):
        app = Application.from_dict({
            "manifestSpecVersion": "v1", "group": "g", "name": "n", "version": "1", "appType": "App",
        })
        self.assertIsNone(app.knowledge_sources)
        findings = _Findings()
        validate_knowledge_sources(ManifestPackage(app, (), (), (), None, None, None, Path(".")), {}, findings)
        self.assertEqual(findings.items, [])

    def test_schema_1_2_needs_os_1_2(self):
        self.assertEqual(MANIFEST_SCHEMAS["1.2"], "1.2.0")

    def drive(self):
        return copy.deepcopy(DRIVE)

    def confluence(self):
        return copy.deepcopy(CONFLUENCE)

    def test_url_base_needs_url(self):
        s = self.confluence()
        del s["pages"]["full"]["url"]
        del s["pages"]["containers"]["space"]["url"]
        base = "knowledgeSources.pages."
        self.assertEqual(_errors(s), {
            ("knowledge.url_base", base + "full.urlBase"),
            ("knowledge.url_base", base + "containers.space.urlBase"),
        })

    def test_container_resource_is_a_workspace_type_of_the_app(self):
        field = "knowledgeSources.notes.containers.folder.resource"
        s = copy.deepcopy(FOLDERS)
        s["notes"]["containers"]["folder"]["resource"] = "Missing"
        self.assertEqual(_errors(s), {("knowledge.resource_unknown", field)})
        # Note sits under Folder: an id alone doesn't name it
        s["notes"]["containers"]["folder"]["resource"] = "Note"
        self.assertEqual(_errors(s), {("knowledge.resource_scope", field)})
        s["notes"]["containers"]["folder"]["resource"] = ""
        self.assertEqual(_errors(s), {("knowledge.shape", field)})

    def test_container_resource_is_optional(self):
        s = copy.deepcopy(FOLDERS)
        del s["notes"]["containers"]["folder"]["resource"]
        self.assertEqual(_errors(s), set())

    def test_url_base_is_a_path(self):
        s = self.confluence()
        s["pages"]["full"]["urlBase"] = "_links..base"
        self.assertEqual(_errors(s), {("knowledge.path", "knowledgeSources.pages.full.urlBase")})

    def test_unknown_action(self):
        s = self.confluence()
        s["pages"]["full"]["action"] = "Page.Missing"
        self.assertEqual(_errors(s), {("knowledge.action_unknown", "knowledgeSources.pages.full.action")})

    def test_actions_everywhere_are_checked(self):
        s = self.drive()
        f = s["files"]
        f["containers"]["drive"]["action"] = "Nope.List"
        f["incremental"]["action"] = "Nope.Changes"
        f["incremental"]["baseline"] = "Nope.Start"
        f["incremental"]["lookup"]["action"] = "Nope.Get"
        f["incremental"]["containerLookup"]["drive"]["action"] = "Nope.Drive"
        f["reader"]["action"] = "Nope.Download"
        f["reader"]["byType"]["application/vnd.google-apps.document"]["action"] = "Nope.Export"
        base = "knowledgeSources.files."
        self.assertEqual(_errors(s), {("knowledge.action_unknown", base + p) for p in (
            "containers.drive.action", "incremental.action", "incremental.baseline", "incremental.lookup.action",
            "incremental.containerLookup.drive.action", "reader.action",
            "reader.byType.application/vnd.google-apps.document.action",
        )})

    def test_action_must_be_read_and_stateless(self):
        s = self.confluence()
        s["pages"]["reader"]["action"] = "Page.Update"
        self.assertEqual(_errors(s), {
            ("knowledge.action_not_read", "knowledgeSources.pages.reader.action"),
            ("knowledge.action_not_stateless", "knowledgeSources.pages.reader.action"),
        })
        s["pages"]["reader"]["action"] = "Page.Peek"
        self.assertEqual(_errors(s), {("knowledge.action_not_read", "knowledgeSources.pages.reader.action")})

    def test_container_kinds_must_be_declared(self):
        s = self.drive()
        f = s["files"]
        del f["containers"]["my-drive"]
        base = "knowledgeSources.files."
        self.assertEqual(_errors(s), {("knowledge.container_unknown", base + p) for p in (
            "full.containerOf[0].kinds", "full.scopes.my-drive",
            "containers.folder.parentOf[0].kinds", "containers.folder.scopes.my-drive",
        )})

    def test_container_kinds_in_changes(self):
        s = self.drive()
        inc = s["files"]["incremental"]
        inc["perContainer"] = "team"
        inc["containerLookup"]["album"] = {"action": "File.Get", "id": "parameters.fileId"}
        inc["events"]["drive"]["container"] = "shared"
        inc["events"]["file"]["containerWhen"]["dir"] = {"mimeType": "x"}
        base = "knowledgeSources.files.incremental."
        self.assertEqual(_errors(s), {("knowledge.container_unknown", base + p) for p in (
            "perContainer", "containerLookup.album", "events.drive.container", "events.file.containerWhen.dir",
        )})

    def test_no_containers_means_no_kinds(self):
        s = self.confluence()
        del s["pages"]["containers"]
        self.assertEqual(_errors(s), {
            ("knowledge.container_unknown", "knowledgeSources.pages.full.containerOf[0].kinds"),
            ("knowledge.container_unknown", "knowledgeSources.pages.full.scopes.space"),
        })

    def test_text_readers_need_content_or_parts(self):
        s = self.confluence()
        del s["pages"]["reader"]["content"]
        self.assertEqual(_errors(s), {("knowledge.reader_content", "knowledgeSources.pages.reader.content")})
        s["pages"]["reader"]["parts"] = {"type": "ResponseField", "path": "results"}
        s["pages"]["reader"]["partText"] = "text"
        self.assertEqual(_errors(s), set())

    def test_parts_and_part_text_go_together(self):
        s = self.confluence()
        r = s["pages"]["reader"]
        del r["content"]
        r["parts"] = {"type": "ResponseField", "path": "results"}
        self.assertEqual(_errors(s), {("knowledge.reader_parts", "knowledgeSources.pages.reader.partText")})

    def test_children_need_parts(self):
        s = self.confluence()
        s["pages"]["reader"]["children"] = {"hasChildren": "has_children", "id": "id", "maxDepth": 8}
        self.assertEqual(_errors(s), {("knowledge.reader_children", "knowledgeSources.pages.reader.children")})

    def test_file_reader_must_not_set_content(self):
        s = self.drive()
        s["files"]["reader"]["byType"]["application/vnd.google-apps.document"]["content"] = "body"
        self.assertEqual(_errors(s), {(
            "knowledge.file_content",
            "knowledgeSources.files.reader.byType.application/vnd.google-apps.document.content",
        )})

    def test_by_type_readers_recurse(self):
        s = self.drive()
        inner = s["files"]["reader"]["byType"]["application/vnd.google-apps.document"]
        inner["byType"] = {"nested": {"action": "File.Export", "id": "parameters.fileId", "format": "markdown"}}
        self.assertEqual(_errors(s), {(
            "knowledge.reader_content",
            "knowledgeSources.files.reader.byType.application/vnd.google-apps.document.byType.nested.content",
        )})

    def test_by_type_needs_full_type(self):
        s = self.drive()
        del s["files"]["full"]["type"]
        self.assertEqual(_errors(s), {("knowledge.reader_by_type", "knowledgeSources.files.reader.byType")})

    def test_unknown_format(self):
        s = self.confluence()
        s["pages"]["reader"]["format"] = "pdf"
        self.assertEqual(_errors(s), {("knowledge.constraint", "knowledgeSources.pages.reader.format")})
        s["pages"]["reader"]["format"] = {}
        self.assertEqual(_errors(s), {("knowledge.constraint", "knowledgeSources.pages.reader.format")})

    def test_events_must_not_be_empty(self):
        s = self.drive()
        s["files"]["incremental"]["events"] = {}
        self.assertEqual(_errors(s), {("knowledge.constraint", "knowledgeSources.files.incremental.events")})

    def test_events_without_event_type_use_default(self):
        s = self.drive()
        inc = s["files"]["incremental"]
        del inc["eventType"]
        self.assertEqual(_errors(s), {("knowledge.events_default", "knowledgeSources.files.incremental.events")})
        inc["events"] = {"default": {"id": "fileId", "deleted": "removed", "item": "file"}}
        self.assertEqual(_errors(s), set())

    def test_per_container_pair(self):
        for drop in ("perContainer", "perContainerArgument"):
            s = self.drive()
            del s["files"]["incremental"][drop]
            self.assertEqual(
                _errors(s), {("knowledge.per_container", "knowledgeSources.files.incremental.perContainer")}, drop
            )

    def test_scope_coverage(self):
        s = self.confluence()
        s["pages"]["full"]["scopes"]["space"]["coverage"] = "all"
        self.assertEqual(_errors(s), {("knowledge.constraint", "knowledgeSources.pages.full.scopes.space.coverage")})

    def test_malformed_never_crashes(self):
        self.assertEqual(_errors(["x"]), {("knowledge.shape", "knowledgeSources")})
        self.assertEqual(_errors({"p": "x"}), {("knowledge.shape", "knowledgeSources.p")})
        self.assertEqual(
            _errors({"p": {"doc": "d"}}),
            {("knowledge.required", "knowledgeSources.p.full"), ("knowledge.required", "knowledgeSources.p.reader")},
        )
        s = self.drive()
        s["files"]["incremental"] = "x"
        s["files"]["reader"]["byType"] = {"t": "x"}
        s["files"]["containers"]["drive"] = 3
        self.assertEqual(_errors(s), {
            ("knowledge.shape", "knowledgeSources.files.incremental"),
            ("knowledge.shape", "knowledgeSources.files.reader.byType.t"),
            ("knowledge.shape", "knowledgeSources.files.containers.drive"),
        })

    def test_required_fields_and_constraints(self):
        s = self.confluence()
        del s["pages"]["full"]["items"]
        del s["pages"]["full"]["id"]
        s["pages"]["reader"]["children"] = {"hasChildren": "has_children", "id": "id", "maxDepth": 11}
        s["pages"]["full"]["containerOf"][0]["kinds"] = []
        s["pages"]["full"]["skipWhen"] = {"a..b": ["x"]}
        s["pages"]["full"]["typo"] = "x"
        self.assertEqual(_errors(s), {
            ("knowledge.required", "knowledgeSources.pages.full.items"),
            ("knowledge.required", "knowledgeSources.pages.full.id"),
            ("knowledge.constraint", "knowledgeSources.pages.reader.children.maxDepth"),
            ("knowledge.constraint", "knowledgeSources.pages.full.containerOf[0].kinds"),
            ("knowledge.path", "knowledgeSources.pages.full.skipWhen.a..b"),
            ("knowledge.unknown_field", "knowledgeSources.pages.full.typo"),
        })

    def test_null_only_for_nullable_fields(self):
        s = self.confluence()
        s["pages"]["complete"] = None
        s["pages"]["reader"]["byType"] = None
        s["pages"]["full"]["title"] = None  # nullable
        self.assertEqual(_errors(s), {
            ("knowledge.shape", "knowledgeSources.pages.complete"),
            ("knowledge.shape", "knowledgeSources.pages.reader.byType"),
        })

    def test_paths_and_action_names(self):
        s = self.drive()
        f = s["files"]
        f["full"]["modified"] = "version..at"
        f["incremental"]["events"]["file"]["id"] = ""
        f["reader"]["action"] = "FileDownload"
        f["incremental"]["lookup"]["item"] = ""  # whole answer is allowed here
        self.assertEqual(_errors(s), {
            ("knowledge.path", "knowledgeSources.files.full.modified"),
            ("knowledge.path", "knowledgeSources.files.incremental.events.file.id"),
            ("knowledge.action_name", "knowledgeSources.files.reader.action"),
        })

    def test_arguments_must_be_inputs_of_the_action(self):
        s = self.drive()
        f = s["files"]
        f["full"]["arguments"]["parameters.nope"] = "x"
        f["full"]["scopes"]["drive"]["argument"] = "query.driveId"
        f["incremental"]["pages"]["sendAs"] = "parameters.missing"
        f["incremental"]["baselineArguments"]["parameters.gone"] = "x"
        f["incremental"]["lookup"]["id"] = "parameters.absent"
        f["reader"]["byType"]["application/vnd.google-apps.document"]["id"] = "requestBody.id"
        base = "knowledgeSources.files."
        self.assertEqual(_errors(s), {("knowledge.argument_unknown", base + p) for p in (
            "full.arguments.parameters.nope", "full.scopes.drive.argument", "incremental.pages.sendAs",
            "incremental.baselineArguments.parameters.gone", "incremental.lookup.id",
            "reader.byType.application/vnd.google-apps.document.id",
        )})

    def test_action_needs_an_openapi_mapping(self):
        bare = AppResourceTypeDefinition.from_dict({"name": "Space", "activeVersion": "v1", "versions": [{
            "version": "v1", "served": True,
            "actions": [{"name": "List", "effect": "Stateless", "privilege": "Read", "idempotent": True, "doc": "x"}],
        }]}, "Space")
        self.assertEqual(_errors(self.confluence(), (bare,) + RESOURCE_TYPES[1:]), {
            ("knowledge.action_unmapped", "knowledgeSources.pages.containers.space.action"),
        })

    def test_body_and_header_arguments(self):
        s = self.confluence()
        s["pages"]["full"]["pages"]["sendAs"] = "requestBody.start_cursor"
        s["pages"]["reader"]["arguments"]["parameters.x-trace"] = "1"
        self.assertEqual(_errors(s), set())
        s["pages"]["full"]["pages"]["sendAs"] = "requestBody"
        self.assertEqual(_errors(s), set())
        s["pages"]["full"]["pages"]["sendAs"] = "requestBody."
        self.assertEqual(_errors(s), {("knowledge.argument_unknown", "knowledgeSources.pages.full.pages.sendAs")})
        s["pages"]["full"]["pages"]["sendAs"] = "parameters.filter[id]"
        self.assertEqual(_errors(s), set())
        s["pages"]["full"]["pages"]["sendAs"] = "requestBody.a..b"
        self.assertEqual(_errors(s), {("knowledge.argument_unknown", "knowledgeSources.pages.full.pages.sendAs")})
        s["pages"]["full"]["pages"]["sendAs"] = "requestBody.cursor"
        self.assertEqual(_errors(s), {("knowledge.argument_unknown", "knowledgeSources.pages.full.pages.sendAs")})


if __name__ == "__main__":
    unittest.main()
