from __future__ import annotations

import copy
from types import SimpleNamespace
import unittest

from tangram_app.manifest import AppResourceTypeDefinition, ApplicationType
from tangram_app.operation_hints import validate_operation_hints
from tangram_app.validation import _Findings, _index_openapi


def _schema(**properties):
    return {"type": "object", "properties": properties}


DOCUMENT = {
    "openapi": "3.0.3",
    "components": {
        "schemas": {
            "Spec": _schema(compute=_schema(memoryMi={"type": "integer"}, name={"type": "string"})),
            "Cluster": _schema(
                spec={"$ref": "#/components/schemas/Spec"},
                revision={"type": "string"},
                facts=_schema(oom={"type": "boolean"}),
            ),
        },
        "responses": {"Ok": {"description": "ok", "content": {"application/json": {"schema": _schema(results={"type": "array", "items": _schema(id={"type": "string"})})}}}},
    },
    "paths": {
        "/clusters/{name}": {
            "parameters": [{"name": "name", "in": "path", "required": True, "schema": {"type": "string"}}],
            "get": {
                "operationId": "getCluster",
                "responses": {200: {
                    "description": "ok",
                    "headers": {"ETag": {"schema": {"type": "string"}}},
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Cluster"}}},
                }},
            },
            "patch": {
                "operationId": "configureCluster",
                "parameters": [
                    {"name": "If-Match", "in": "header", "schema": {"type": "string"}},
                    {"name": "X-Timeout", "in": "header", "schema": {"type": "integer"}},
                ],
                "requestBody": {"content": {"application/json": {"schema": _schema(
                    compute=_schema(memoryMi={"anyOf": [{"type": "integer"}, {"type": "null"}]}, name={"type": "string"}),
                    expectedRevision={"type": "string"},
                )}}},
                "responses": {"200": {"description": "ok"}},
            },
        },
        "/search": {"get": {
            "operationId": "search",
            "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}},
                           {"name": "limit", "in": "query", "schema": {"type": "integer"}}],
            "responses": {"200": {"$ref": "#/components/responses/Ok"}},
        }},
        "/other/{id}": {"get": {
            "operationId": "getOther",
            "parameters": [{"name": "id", "in": "path", "schema": {"type": "string"}}],
            "responses": {"200": {"description": "ok"}},
        }},
    },
}


def _mapping(operation_id, **hints):
    return {"operationId": operation_id, **hints}


def _action(name, effect, *mappings):
    return {"name": name, "effect": effect, "idempotent": True, "doc": name, "openApiMappings": list(mappings)}


CONFIGURE = _mapping(
    "configureCluster",
    inputUnits=[
        {"input": {"type": "BodyField", "path": "compute.memoryMi"}, "unit": "MiB"},
        {"input": {"type": "HeaderParam", "name": "x-timeout"}, "unit": "seconds"},
    ],
    readCurrent={
        "operationId": "getCluster",
        "values": {"type": "ResponseField", "path": "spec"},
        "revision": {"readFrom": {"type": "ResponseHeader", "name": "etag"},
                     "sendAs": {"type": "HeaderParam", "name": "If-Match"}},
    },
)
SEARCH = _mapping(
    "search",
    search={"query": {"type": "QueryParam", "name": "q"}, "openWith": {"cluster": "Cluster.Get"}},
)


def _validate(configure=CONFIGURE, search=SEARCH, app_type=ApplicationType.APP, get_effect="Stateless", document=DOCUMENT, warnings=False):
    findings = _Findings()
    operations = _index_openapi(copy.deepcopy(document), "open_api.yml", findings)
    cluster = AppResourceTypeDefinition.from_dict({
        "name": "Cluster", "activeVersion": "v1", "doc": "c",
        "versions": [{"version": "v1", "served": True, "actions": [
            _action("Get", get_effect, _mapping("getCluster")),
            _action("Configure", "Reversible", configure),
            _action("Search", "Stateless", search),
        ]}],
    }, "Cluster")
    other = AppResourceTypeDefinition.from_dict({
        "name": "Other", "activeVersion": "v1", "doc": "o",
        "versions": [{"version": "v1", "served": True, "actions": [_action("Get", "Stateless", _mapping("getOther"))]}],
    }, "Other")
    package = SimpleNamespace(
        resource_type_definitions=(cluster, other),
        application=SimpleNamespace(app_type=app_type),
    )
    validate_operation_hints(package, operations, findings)
    wanted = ("error", "warning") if warnings else ("error",)
    return [(f.code, f.message) for f in findings.items if f.severity.value in wanted]


def _with(base, **changes):
    merged = copy.deepcopy(base)
    merged.update(changes)
    return merged


class OperationHintTests(unittest.TestCase):
    def test_every_hint_that_fits_passes(self):
        self.assertEqual(_validate(), [])

    def test_body_revision_and_body_etag_pass(self):
        for revision in (
            {"readFrom": {"type": "ResponseField", "path": "revision"}, "sendAs": {"type": "BodyField", "path": "expectedRevision"}},
            {"readFrom": {"type": "ResponseField", "path": "revision"}, "sendAs": {"type": "HeaderParam", "name": "If-Match"}},
        ):
            read = _with(CONFIGURE["readCurrent"], revision=revision)
            self.assertEqual(_validate(_with(CONFIGURE, readCurrent=read)), [])

    def _codes(self, **kwargs):
        return {code for code, _ in _validate(**kwargs)}

    def test_unit_on_missing_or_non_numeric_input(self):
        for unit_input, code in (
            ({"type": "BodyField", "path": "compute.cpu"}, "hints.input_missing"),
            ({"type": "BodyField", "path": "compute.name"}, "hints.not_numeric"),
            ({"type": "QueryParam", "name": "nope"}, "hints.input_missing"),
            ({"type": "ResponseField", "path": "spec"}, "hints.location"),
        ):
            units = [{"input": unit_input, "unit": "MiB"}]
            self.assertIn(code, self._codes(configure=_with(CONFIGURE, inputUnits=units)), unit_input)

    def test_read_current_must_fit(self):
        def read(**changes):
            return _with(CONFIGURE, readCurrent=_with(CONFIGURE["readCurrent"], **changes))

        self.assertIn("hints.read_operation", self._codes(configure=read(operationId="missing")))
        self.assertIn("hints.read_operation", self._codes(configure=read(operationId="getOther")))
        self.assertIn("hints.read_not_stateless", self._codes(get_effect="Reversible"))
        self.assertIn("hints.values_path", self._codes(configure=read(values={"type": "ResponseField", "path": "status"})))
        self.assertEqual(set(), self._codes(configure=read(values={"type": "ResponseField", "path": ""})))
        self.assertIn("hints.location", self._codes(configure=read(values={"type": "ResponseField"})))
        self.assertIn("hints.location", self._codes(configure=read(values={"type": "ResponseField", "path": 7})))
        self.assertIn("hints.location", self._codes(configure=read(values={"type": "BodyField", "path": "spec"})))

    def test_read_must_take_this_operations_path_params(self):
        moved = copy.deepcopy(DOCUMENT)
        moved["paths"]["/clusters/{name}/{zone}"] = {"get": moved["paths"]["/clusters/{name}"].pop("get")}
        errors = _validate(document=moved)
        self.assertIn(("hints.read_path_params", "readCurrent: 'getCluster' needs path parameters this operation doesn't have: zone"), errors)

    def test_revision_must_fit(self):
        def revision(**changes):
            read = _with(CONFIGURE["readCurrent"], revision=_with(CONFIGURE["readCurrent"]["revision"], **changes))
            return _with(CONFIGURE, readCurrent=read)

        self.assertIn("hints.revision_read_from", self._codes(configure=revision(readFrom={"type": "ResponseHeader", "name": "Version"})))
        self.assertIn("hints.revision_read_from", self._codes(configure=revision(readFrom={"type": "ResponseField", "path": "nope"})))
        self.assertIn("hints.not_string", self._codes(configure=revision(sendAs={"type": "HeaderParam", "name": "X-Timeout"})))
        self.assertIn("hints.input_missing", self._codes(configure=revision(sendAs={"type": "HeaderParam", "name": "If-None-Match"})))

    def test_search_must_fit(self):
        self.assertIn("hints.not_string", self._codes(search=_with(SEARCH, search={"query": {"type": "QueryParam", "name": "limit"}})))
        self.assertIn("hints.open_with", self._codes(search=_with(SEARCH, search={"openWith": {"page": "Page.Get"}})))

    def test_response_transform_is_for_connectors(self):
        search = _with(SEARCH, responseTransform="mime-text-parts")
        self.assertIn("hints.transform_connector_only", self._codes(search=search))
        self.assertEqual(_validate(search=search, app_type=ApplicationType.CONNECTOR), [])

    def test_response_locations_in_own_answer(self):
        hits = _with(SEARCH, search={"hits": {"items": {"type": "ResponseField", "path": "nope"}}})
        self.assertIn("hints.answer_path", self._codes(search=hits))
        view = _with(SEARCH, agentView={"document": {"items": {"type": "ResponseField", "path": "nope"}, "text": "x"}})
        self.assertIn("hints.answer_path", self._codes(search=view))
        good = _with(SEARCH, search={"hits": {"items": {"type": "ResponseField", "path": "results"}}})
        self.assertEqual(_validate(search=good), [])
        untyped = copy.deepcopy(DOCUMENT)
        untyped["components"]["responses"]["Ok"] = {"description": "ok"}
        codes = {c for c, _ in _validate(search=hits, document=untyped, warnings=True)}
        self.assertEqual(codes, {"hints.answer_untyped"})
        bare = copy.deepcopy(DOCUMENT)  # a bare object names no fields: untyped too
        bare["components"]["responses"]["Ok"] = {"description": "ok", "content": {"application/json": {"schema": {"type": "object"}}}}
        codes = {c for c, _ in _validate(search=hits, document=bare, warnings=True)}
        self.assertEqual(codes, {"hints.answer_untyped"})
        closed = copy.deepcopy(bare)  # a closed object declares that no field exists
        closed["components"]["responses"]["Ok"]["content"]["application/json"]["schema"]["additionalProperties"] = False
        self.assertIn("hints.answer_path", self._codes(search=hits, document=closed))
        for listed in ({"const": {}}, {"enum": [{}]}):  # listed values decide the shape
            only = copy.deepcopy(bare)
            only["components"]["responses"]["Ok"]["content"]["application/json"]["schema"] = {"type": "object", **listed}
            self.assertIn("hints.answer_path", self._codes(search=hits, document=only))

    def test_read_current_uses_the_200_response_only(self):
        created = copy.deepcopy(DOCUMENT)
        get = created["paths"]["/clusters/{name}"]["get"]
        get["responses"] = {"201": get["responses"][200], "200": {"description": "untyped"}}
        self.assertIn("hints.read_untyped", self._codes(document=created))
        get["responses"] = {"200": get["responses"]["201"]}
        self.assertEqual(_validate(document=created), [])

    def test_malformed_hints_are_reported_not_raised(self):
        for configure in (
            _with(CONFIGURE, inputUnits=[1]),
            _with(CONFIGURE, inputUnits="MiB"),
            _with(CONFIGURE, readCurrent="bad"),
            _with(CONFIGURE, readCurrent=_with(CONFIGURE["readCurrent"], revision="x")),
        ):
            self.assertIn("hints.shape", self._codes(configure=configure))
        self.assertIn("hints.shape", self._codes(search=_with(SEARCH, search="q")))
        self.assertIn("hints.shape", self._codes(search=_with(SEARCH, search={"openWith": ["Cluster.Get"]})))

    def test_malformed_openapi_does_not_crash(self):
        broken = copy.deepcopy(DOCUMENT)
        broken["paths"]["/clusters/{name}"]["patch"]["parameters"] = 1
        broken["paths"]["/clusters/{name}"]["parameters"] = 1
        broken["paths"]["/clusters/{name}"]["get"]["responses"] = ["200"]
        codes = self._codes(document=broken)
        self.assertIn("hints.input_missing", codes)
        self.assertIn("hints.read_untyped", codes)

    def test_cyclic_all_of_terminates(self):
        cyclic = copy.deepcopy(DOCUMENT)
        cyclic["components"]["schemas"]["Loop"] = {"allOf": [{"$ref": "#/components/schemas/Loop"}]}
        body = cyclic["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"]["properties"]["memoryMi"] = {"$ref": "#/components/schemas/Loop"}
        self.assertIn("hints.not_numeric", self._codes(document=cyclic))

    def test_parameters_typed_through_content(self):
        content = copy.deepcopy(DOCUMENT)
        content["components"]["parameters"] = {"Timeout": {
            "name": "X-Timeout", "in": "header",
            "content": {"application/json": {"schema": {"type": "integer"}}},
        }}
        content["paths"]["/clusters/{name}"]["patch"]["parameters"][1] = {"$ref": "#/components/parameters/Timeout"}
        self.assertEqual(_validate(document=content), [])

    def test_numeric_unions(self):
        unions = copy.deepcopy(DOCUMENT)
        body = unions["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        memory = body["properties"]["compute"]["properties"]
        memory["memoryMi"] = {"anyOf": [{"type": "integer"}, {"type": "number"}, {"type": "null"}]}
        self.assertEqual(_validate(document=unions), [])
        memory["memoryMi"] = {"oneOf": [{"type": "integer"}, {"type": "string"}]}
        self.assertIn("hints.not_numeric", self._codes(document=unions))

    def test_malformed_paths_never_match(self):
        for path in ("compute..memoryMi", ".compute", "compute.", "compute[x]", "compute.memoryMi]"):
            units = [{"input": {"type": "BodyField", "path": path}, "unit": "MiB"}]
            self.assertIn("hints.input_missing", self._codes(configure=_with(CONFIGURE, inputUnits=units)), path)

    def test_scalar_answers_are_typed(self):
        scalar = copy.deepcopy(DOCUMENT)
        scalar["components"]["responses"]["Ok"]["content"]["application/json"]["schema"] = {"type": "string"}
        hits = _with(SEARCH, search={"hits": {"items": {"type": "ResponseField", "path": "results"}}})
        self.assertIn("hints.answer_path", self._codes(search=hits, document=scalar))

    def test_malformed_location_types_are_reported(self):
        for bad in ([], {}, 3):
            units = [{"input": {"type": bad, "name": "x"}, "unit": "MiB"}]
            self.assertIn("hints.location", self._codes(configure=_with(CONFIGURE, inputUnits=units)))

    def _memory(self, schema):
        doc = copy.deepcopy(DOCUMENT)
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"] = schema
        return doc

    def test_union_siblings_are_kept(self):
        doc = self._memory({"properties": {"memoryMi": {"type": "integer"}, "name": {"type": "string"}},
                            "anyOf": [{"required": ["memoryMi"]}, {"required": ["name"]}]})
        self.assertEqual(_validate(document=doc), [])

    def test_unconstrained_union_branch_is_not_numeric(self):
        doc = self._memory(_schema(memoryMi={"anyOf": [{"type": "integer"}, {}]}, name={"type": "string"}))
        self.assertIn("hints.not_numeric", self._codes(document=doc))

    def test_paths_follow_every_all_of_branch(self):
        doc = self._memory({"allOf": [_schema(name={"type": "string"}), _schema(memoryMi={"type": "integer"})]})
        self.assertEqual(_validate(document=doc), [])
        doc = self._memory({"allOf": [_schema(memoryMi={"type": "number"}), _schema(memoryMi={"type": "integer"}),
                                      _schema(name={"type": "string"})]})
        self.assertEqual(_validate(document=doc), [])

    def test_alternative_branches_keep_their_meaning(self):
        doc = self._memory({"anyOf": [_schema(memoryMi={"type": "integer"}),
                                      _schema(memoryMi={"type": ["integer", "string"]})]})
        self.assertIn("hints.not_numeric", self._codes(document=doc))
        doc = self._memory({"anyOf": [_schema(memoryMi={"type": "integer"}), _schema(name={"type": "string"})]})
        self.assertIn("hints.not_numeric", self._codes(document=doc))  # the second branch leaves memoryMi open

    def test_unconstrained_branches_do_not_erase_the_type(self):
        doc = self._memory(_schema(memoryMi={"type": "integer", "anyOf": [{"minimum": 0}, {"maximum": 10}]},
                                   name={"type": "string"}))
        self.assertEqual(_validate(document=doc), [])

    def test_branching_cycles_finish_quickly(self):
        import time

        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Tree"] = {"anyOf": [{"$ref": "#/components/schemas/Tree"}] * 4,
                                                "allOf": [{"$ref": "#/components/schemas/Tree"}] * 4}
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"]["properties"]["memoryMi"] = {"$ref": "#/components/schemas/Tree"}
        body["properties"]["compute"]["properties"]["deep"] = {"$ref": "#/components/schemas/Tree"}
        units = [{"input": {"type": "BodyField", "path": "compute.memoryMi"}, "unit": "MiB"},
                 {"input": {"type": "BodyField", "path": "compute.deep.a.b.c"}, "unit": "MiB"}]
        started = time.monotonic()
        self.assertIn("hints.not_numeric", self._codes(configure=_with(CONFIGURE, inputUnits=units), document=doc))
        self.assertLess(time.monotonic() - started, 2)

    def test_ref_siblings_apply(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Count"] = {"minimum": 0}
        doc = self._memory(_schema(memoryMi={"$ref": "#/components/schemas/Count", "type": "integer"},
                                   name={"type": "string"}))
        doc["components"]["schemas"]["Count"] = {"minimum": 0}
        self.assertEqual(_validate(document=doc), [])

    def test_map_values_are_followed(self):
        doc = self._memory({"type": "object", "additionalProperties": {"type": "integer"}})
        units = [{"input": {"type": "BodyField", "path": "compute.anyKey"}, "unit": "MiB"}]
        self.assertEqual(_validate(configure=_with(CONFIGURE, inputUnits=units), document=doc), [])

    def test_shared_branches_are_walked_once(self):
        import time

        doc = copy.deepcopy(DOCUMENT)
        schemas = doc["components"]["schemas"]
        schemas["L0"] = _schema(memoryMi={"type": "integer"})
        for level in range(1, 40):  # each level shares the one below twice
            below = {"$ref": f"#/components/schemas/L{level - 1}"}
            schemas[f"L{level}"] = {"anyOf": [below, below], "allOf": [below]}
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"] = {"$ref": "#/components/schemas/L39"}
        units = [{"input": {"type": "BodyField", "path": "compute.memoryMi"}, "unit": "MiB"}]
        started = time.monotonic()
        self.assertEqual(_validate(configure=_with(CONFIGURE, inputUnits=units), document=doc), [])
        self.assertLess(time.monotonic() - started, 2)

    def test_parameter_ref_siblings_apply(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Bounded"] = {"minimum": 1}
        doc["paths"]["/clusters/{name}"]["patch"]["parameters"][1]["schema"] = {
            "$ref": "#/components/schemas/Bounded", "type": "integer"}
        self.assertEqual(_validate(document=doc), [])

    def test_ref_chain_keeps_every_hops_siblings(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Base"] = {"minimum": 0}
        doc["components"]["schemas"]["Count"] = {"$ref": "#/components/schemas/Base", "type": "integer"}
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"]["properties"]["memoryMi"] = {"$ref": "#/components/schemas/Count"}
        self.assertEqual(_validate(document=doc), [])

    def test_self_reference_with_siblings_terminates(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Self"] = {"allOf": [{"$ref": "#/components/schemas/Self", "description": "again"}],
                                                "anyOf": [{"$ref": "#/components/schemas/Self", "title": "x"}]}
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"]["properties"]["memoryMi"] = {"$ref": "#/components/schemas/Self"}
        units = [{"input": {"type": "BodyField", "path": "compute.memoryMi.a.b"}, "unit": "MiB"},
                 {"input": {"type": "BodyField", "path": "compute.memoryMi"}, "unit": "MiB"}]
        codes = self._codes(configure=_with(CONFIGURE, inputUnits=units), document=doc)
        self.assertEqual(codes, {"hints.input_missing", "hints.not_numeric"})

    def test_tuple_items(self):
        doc = self._memory(_schema(memoryMi={"type": "integer"}, name={"type": "string"},
                                   pair={"type": "array", "prefixItems": [{"type": "integer"}, {"type": "string"}]}))
        units = [{"input": {"type": "BodyField", "path": "compute.pair[0]"}, "unit": "MiB"}]
        self.assertEqual(_validate(configure=_with(CONFIGURE, inputUnits=units), document=doc), [])
        units = [{"input": {"type": "BodyField", "path": "compute.pair[1]"}, "unit": "MiB"}]
        self.assertIn("hints.not_numeric", self._codes(configure=_with(CONFIGURE, inputUnits=units), document=doc))

    def test_untyped_tuple_and_map_answers_count_as_typed(self):
        for answer, values in (
            ({"additionalProperties": _schema(memoryMi={"type": "integer"})}, "anyCluster"),
            ({"prefixItems": [_schema(compute=_schema(memoryMi={"type": "integer"}))]}, "[0]"),
        ):
            doc = copy.deepcopy(DOCUMENT)
            get = doc["paths"]["/clusters/{name}"]["get"]["responses"][200]
            get["content"]["application/json"]["schema"] = answer
            read = _with(CONFIGURE["readCurrent"], values={"type": "ResponseField", "path": values}, revision=None)
            self.assertEqual(_validate(configure=_with(CONFIGURE, readCurrent=read), document=doc), [], answer)

    def test_pattern_properties(self):
        doc = self._memory({"type": "object", "patternProperties": {"^memory": {"type": "integer"}, "(": {}},
                            "additionalProperties": {"type": "string"}, "properties": {"name": {"type": "string"}}})
        self.assertEqual(_validate(document=doc), [])
        doc = self._memory({"type": "object", "patternProperties": {"^memory": {"type": "integer"}, "Mi$": {"type": "string"}}})
        self.assertIn("hints.not_numeric", self._codes(document=doc))  # both patterns apply: no value fits both

    def test_closed_union_branches_are_not_open(self):
        closed = {"type": "object", "additionalProperties": False, "properties": {"name": {"type": "string"}}}
        doc = self._memory({"anyOf": [_schema(memoryMi={"type": "integer"}, name={"type": "string"}), closed]})
        self.assertEqual(_validate(document=doc), [])

    def test_ref_to_true_keeps_siblings(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Anything"] = True
        doc = self._memory(_schema(memoryMi={"$ref": "#/components/schemas/Anything", "type": "integer"},
                                   name={"type": "string"}))
        doc["components"]["schemas"]["Anything"] = True
        self.assertEqual(_validate(document=doc), [])

    def test_closed_branches_through_wrappers(self):
        closed = {"type": "object", "additionalProperties": False, "properties": {"name": {"type": "string"}}}
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Closed"] = closed
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"] = {"anyOf": [
            _schema(memoryMi={"type": "integer"}, name={"type": "string"}),
            {"allOf": [closed]},
            {"$ref": "#/components/schemas/Closed", "description": "closed too"},
        ]}
        self.assertEqual(_validate(document=doc), [])

    def test_true_schema_fields_exist(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Cluster"]["properties"]["extra"] = True
        hits = _with(SEARCH, search={"hits": {"items": {"type": "ResponseField", "path": "results"}}})
        read = _with(CONFIGURE["readCurrent"], values={"type": "ResponseField", "path": "extra"}, revision=None)
        self.assertEqual(_validate(configure=_with(CONFIGURE, readCurrent=read), search=hits, document=doc), [])

    def test_scalar_union_branches_cannot_hold_properties(self):
        doc = self._memory({"anyOf": [{"type": "string"},
                                      _schema(memoryMi={"type": "integer"}, name={"type": "string"})]})
        self.assertEqual(_validate(document=doc), [])

    def test_enum_and_const_decide_the_type(self):
        for memory, ok in (({"enum": [128, 256, 512]}, True), ({"const": 1024}, True),
                           ({"enum": [1.5, 2]}, True), ({"enum": ["small", "large"]}, False),
                           ({"type": "integer", "enum": ["x"]}, False)):
            doc = self._memory(_schema(memoryMi=memory, name={"type": "string"}))
            codes = self._codes(document=doc)
            self.assertEqual("hints.not_numeric" not in codes, ok, memory)

    def test_short_array_branches_cannot_hold_the_index(self):
        for other in ({"type": "array", "maxItems": 0},
                      {"type": "array", "prefixItems": [{"type": "string"}], "items": False},
                      {"allOf": [{"type": "array", "maxItems": 1}]}):
            doc = self._memory(_schema(memoryMi={"type": "integer"}, name={"type": "string"},
                                       sizes={"anyOf": [{"type": "array", "items": {"type": "integer"}}, other]}))
            units = [{"input": {"type": "BodyField", "path": "compute.sizes[1]"}, "unit": "MiB"}]
            self.assertEqual(_validate(configure=_with(CONFIGURE, inputUnits=units), document=doc), [], other)

    def test_nested_unions_that_all_forbid(self):
        closed = {"type": "object", "additionalProperties": False, "properties": {"name": {"type": "string"}}}
        doc = self._memory({"anyOf": [_schema(memoryMi={"type": "integer"}, name={"type": "string"}),
                                      {"anyOf": [closed, {"type": "string"}]}]})
        self.assertEqual(_validate(document=doc), [])

    def test_shared_closed_branch_is_judged_the_same_everywhere(self):
        doc = copy.deepcopy(DOCUMENT)
        doc["components"]["schemas"]["Closed"] = {"type": "object", "additionalProperties": False,
                                                  "properties": {"name": {"type": "string"}}}
        ref = {"$ref": "#/components/schemas/Closed"}
        body = doc["paths"]["/clusters/{name}"]["patch"]["requestBody"]["content"]["application/json"]["schema"]
        body["properties"]["compute"] = {"anyOf": [_schema(memoryMi={"type": "integer"}, name={"type": "string"}),
                                                   {"anyOf": [ref, ref]}, {"allOf": [ref]}]}
        self.assertEqual(_validate(document=doc), [])

    def test_branches_too_short_contribute_nothing(self):
        doc = self._memory(_schema(memoryMi={"type": "integer"}, name={"type": "string"},
                                   sizes={"anyOf": [{"type": "array", "items": {"type": "integer"}},
                                                    {"type": "array", "items": {"type": "string"}, "maxItems": 1}]}))
        units = [{"input": {"type": "BodyField", "path": "compute.sizes[1]"}, "unit": "MiB"}]
        self.assertEqual(_validate(configure=_with(CONFIGURE, inputUnits=units), document=doc), [])

    def test_false_property_schemas_forbid(self):
        doc = self._memory({"anyOf": [_schema(memoryMi={"type": "integer"}, name={"type": "string"}),
                                      {"type": "object", "properties": {"memoryMi": False}}]})
        self.assertEqual(_validate(document=doc), [])

    def test_forbidden_steps_outside_unions(self):
        doc = self._memory(_schema(memoryMi={"type": "integer"}, name={"type": "string"},
                                   sizes={"type": "array", "maxItems": 1, "items": {"type": "integer"}}))
        units = [{"input": {"type": "BodyField", "path": "compute.sizes[1]"}, "unit": "MiB"}]
        self.assertIn("hints.input_missing", self._codes(configure=_with(CONFIGURE, inputUnits=units), document=doc))
        doc = self._memory({"allOf": [_schema(memoryMi={"type": "integer"}),
                                      {"type": "object", "additionalProperties": False,
                                       "properties": {"name": {"type": "string"}}}]})
        self.assertIn("hints.input_missing", self._codes(document=doc))

    def test_raw_hints_do_not_affect_mapping_equality(self):
        from tangram_app.manifest import OpenApiMapping

        plain = OpenApiMapping.from_dict({"operationId": "a"}, "m")
        hinted = OpenApiMapping.from_dict({"operationId": "a", "search": {}, "agentView": {"dropEmpty": True}}, "m")
        self.assertEqual(plain, hinted)
        self.assertEqual(hash(plain), hash(hinted))
        self.assertEqual(dict(hinted.hints), {"agentView": {"dropEmpty": True}, "search": {}})


if __name__ == "__main__":
    unittest.main()
