"""Connector developer lane parity with core: templates, upstream routes, form bodies, secret/setting connections."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tangram_app.connector_templates import (
    TemplateError,
    UpstreamRoute,
    render_template,
    split_upstream,
    upstream_problems,
    upstream_routes,
)
from tangram_app.http_driver import OpenApiRequestRenderer, RequestRenderError, _form_bytes
from tangram_app.local_connections import load_connection, save_connection, template_values
from tangram_app.models import OperationBinding

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "apikey-connector"
VALUES = {"secrets.user": "svc.1", "secrets.pass": "s3:cr", "settings.region": "eu", "settings.projectId": "42"}


class TemplateTest(unittest.TestCase):
    def test_references_joins_literals_and_b64encode(self):
        self.assertEqual(render_template("Bearer {{oauth.accessToken}}", {"oauth.accessToken": "t"}, where="h"), "Bearer t")
        rendered = render_template("Basic {{ (secrets.user ~ ':' ~ secrets.pass) | b64encode }}", VALUES, where="h")
        self.assertEqual(rendered, "Basic " + base64.b64encode(b"svc.1:s3:cr").decode())
        self.assertEqual(render_template('{{ "a" ~ settings.region }}x', VALUES, where="h"), "aeux")

    def test_missing_values_and_unsupported_syntax_fail_loudly(self):
        with self.assertRaisesRegex(TemplateError, "secrets.missing"):
            render_template("{{ secrets.missing }}", VALUES, where="h")
        for bad in ("{{ 'a\\'b' }}", "{{ 'a\\\\b' }}", "{{ secrets.user-1 }}", "{{ secrets.user | upper }}", "{{ secrets.user + 1 }}", "{{ (secrets.user }}", "{{ secrets.user"):
            with self.assertRaises(TemplateError, msg=bad):
                render_template(bad, VALUES, where="h")

    def test_filters_bind_tighter_than_joins_like_jinja(self):
        self.assertEqual(render_template("{{ 'a' ~ 'b' | b64encode }}", {}, where="h"), "aYg==")
        self.assertEqual(render_template("{{ ('a' ~ 'b') | b64encode }}", {}, where="h"), "YWI=")

    def test_blocks_and_comments_are_refused(self):
        for bad in ("{# {{ secrets.user }} #}", "{% if false %}{{ secrets.user }}{% endif %}"):
            with self.assertRaises(TemplateError, msg=bad):
                render_template(bad, VALUES, where="h")

    def test_split_is_jinja_aware(self):
        self.assertEqual(split_upstream("/a/{id}"), ("/a/{id}", []))
        self.assertEqual(
            split_upstream("/a?q={{ s | default('x&y?z') }}&v=2"),
            ("/a", [("q", "{{ s | default('x&y?z') }}"), ("v", "2")]),
        )


class UpstreamTest(unittest.TestCase):
    def test_routes_render_path_and_pinned_query(self):
        routes = upstream_routes(FIXTURE, {"apiSpecFile": "open_api.yml"}, VALUES)
        self.assertEqual(routes, {"getItem": UpstreamRoute("/v2/eu/items/{id}", (("project_id", "42"),))})
        self.assertEqual(upstream_routes(FIXTURE, {}, VALUES, only="other"), {})

    def test_blank_pin_and_traversal_are_refused(self):
        with self.assertRaisesRegex(TemplateError, "rendered empty"):
            upstream_routes(FIXTURE, {}, dict(VALUES, **{"settings.projectId": " "}))
        for region in ("..", "%2e%2E", "a%2Fb", "a\\b", "a?b", "{TOP_SECRET}", "a}b", "TOP_SECRET ", "a\nb", "a#b"):
            with self.assertRaisesRegex(TemplateError, "traversal|contains") as caught:
                upstream_routes(FIXTURE, {}, dict(VALUES, **{"settings.region": region}))
            self.assertNotIn(region, str(caught.exception))  # rendered values never reach error output

    def test_interpolation_inside_a_placeholder_is_refused_without_leaking(self):
        import yaml

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "manifests" / "api").mkdir(parents=True)
            (root / "manifests" / "api" / "open_api.yml").write_text(yaml.safe_dump({"paths": {"/items/{id}": {"get": {
                "operationId": "op", "x-tangram-upstream": {"path": "/v1/{id{{secrets.user}}}"}}}}}))
            with self.assertRaises(TemplateError) as caught:
                upstream_routes(root, {}, VALUES)
        self.assertNotIn("svc.1", str(caught.exception))

    def test_validator_rules_match_core(self):
        op = lambda path: {"x-tangram-upstream": {"path": path}}
        self.assertEqual(upstream_problems(op("/x/{id}?p={{settings.p}}"), {"id"}), [])
        self.assertEqual(upstream_problems({}, set()), [])
        self.assertTrue(upstream_problems(op("/x/{id}"), set()))
        self.assertTrue(upstream_problems(op("/x?p"), set()))
        self.assertTrue(upstream_problems(op("/x?p={id}"), {"id"}))
        self.assertTrue(upstream_problems({"x-tangram-upstream": {"path": " "}}, set()))

    def test_oauth_references_follow_core_rules(self):
        from tangram_app.connector_templates import oauth_ref_problems

        doc = lambda path: {"paths": {"/a": {"get": {"operationId": "op", "x-tangram-upstream": {"path": path}}}}}
        bearer = {"auth": {"httpHeaders": {"Authorization": {"template": "Bearer {{oauth.accessToken}}"}}}}
        self.assertTrue(oauth_ref_problems(bearer, {}))  # no oauth block
        self.assertEqual(oauth_ref_problems(dict(bearer, oauth={}), {}), [])
        self.assertTrue(oauth_ref_problems({"oauth": {}}, doc("/x/{{oauth.tenantId}}")))  # no oauth.tenant
        self.assertEqual(oauth_ref_problems({"oauth": {"tenant": {"kind": "UserInfo"}}}, doc("/x/{{oauth.tenantId}}")), [])
        self.assertTrue(oauth_ref_problems({"oauth": {}}, doc("/x?t={{oauth.refreshToken}}")))  # unknown field
        for malformed in ({"paths": ["a"]}, {"paths": "x"}, ["not", "a", "mapping"], {"paths": {"/a": ["get"]}}):
            self.assertEqual(oauth_ref_problems({}, malformed), [])

    def test_invalid_urls_never_echo_secrets(self):
        import asyncio

        from tangram_app.http_driver import DriverError, HttpExecutionDriver

        driver = HttpExecutionDriver(
            "http://127.0.0.1:9/base path", routes={"getItem": UpstreamRoute("/x", (("key", "TOP_SECRET"),))}
        )
        with self.assertRaises(DriverError) as caught:
            asyncio.run(driver.invoke(None, _binding(), {}))
        self.assertNotIn("TOP_SECRET", repr(caught.exception) + repr(caught.exception.__cause__))

    def test_validator_uses_the_client_paths_own_placeholders(self):
        from tangram_app.validation import _Findings, _index_openapi

        document = {"openapi": "3.0.3", "paths": {"/items": {"get": {
            "operationId": "op",
            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "x-tangram-upstream": {"path": "/v1/items/{id}"},
            "responses": {"200": {"description": "ok"}},
        }}}}
        findings = _Findings()
        _index_openapi(document, "open_api.yml", findings)
        self.assertTrue(any(f.code == "openapi.upstream_path" for f in findings.items))


def _binding(**extra) -> OperationBinding:
    return OperationBinding.from_dict(
        {
            "id": "b",
            "operationId": extra.pop("operationId", "getItem"),
            "method": extra.pop("method", "GET"),
            "path": extra.pop("path", "/items/{id}"),
            "inputSchema": {"type": "object"},
            **extra,
        },
        "b",
    )


class RendererTest(unittest.TestCase):
    def test_route_replaces_path_and_pins_query_over_the_caller(self):
        renderer = OpenApiRequestRenderer(
            "https://api.example.com", routes={"getItem": UpstreamRoute("/v2/eu/items/{id}", (("project_id", "4 2"),))}
        )
        binding = _binding(
            inputBindings={
                "id": {"location": "path", "name": "id"},
                "project_id": {"location": "query", "name": "project_id"},
                "q": {"location": "query", "name": "q"},
            }
        )
        request = renderer.render(binding, {"id": "a b", "project_id": "999", "q": "x"})
        self.assertEqual(request.url, "https://api.example.com/v2/eu/items/a%20b?q=x&project_id=4%202")

    def test_route_segments_encode_like_core(self):
        renderer = OpenApiRequestRenderer("https://api.example.com", routes={"getItem": UpstreamRoute("/x/{id}", ())})
        binding = _binding(inputBindings={"id": {"location": "path", "name": "id"}})
        self.assertEqual(renderer.render(binding, {"id": "a/b c"}).url, "https://api.example.com/x/a%2Fb%20c")
        for bad in ("", ".", ".."):
            with self.assertRaises(RequestRenderError):
                renderer.render(binding, {"id": bad})

    def test_route_may_drop_client_path_parameters(self):
        renderer = OpenApiRequestRenderer("https://api.example.com", routes={"getItem": UpstreamRoute("/fixed", ())})
        binding = _binding(inputBindings={"id": {"location": "path", "name": "id"}})
        self.assertEqual(renderer.render(binding, {"id": "7"}).url, "https://api.example.com/fixed")

    def test_form_bodies_are_bracket_encoded_like_core(self):
        renderer = OpenApiRequestRenderer("https://api.example.com")
        binding = _binding(
            method="POST",
            path="/v1/customers",
            bodyEncoding="form",
            inputBindings={"email": {"location": "body", "name": "email"}, "metadata": {"location": "body", "name": "metadata"}},
        )
        request = renderer.render(binding, {"email": "a b@x.com", "metadata": {"crm": "7"}})
        self.assertEqual(request.headers["Content-Type"], "application/x-www-form-urlencoded")
        self.assertEqual(request.body, b"email=a+b%40x.com&metadata%5Bcrm%5D=7")
        self.assertEqual(
            _form_bytes({"items": [{"price": "p_1", "qty": 2}], "amt": 1e-07, "on": True, "unset": None, "n": 3.0}),
            b"items%5B0%5D%5Bprice%5D=p_1&items%5B0%5D%5Bqty%5D=2&amt=0.0000001&on=true&unset=&n=3",
        )
        self.assertEqual(_form_bytes({"a": 1e23, "b": 1.5e20, "c": 0.1}), b"a=100000000000000000000000&b=150000000000000000000&c=0.1")
        with self.assertRaises(RequestRenderError):
            _form_bytes(["not", "an", "object"])

    def test_positional_construction_still_works(self):
        binding = OperationBinding("b", "op", "GET", "/p", {"type": "object"}, None, False, {"x": None})
        self.assertEqual(binding.input_bindings, {"x": None})
        self.assertEqual(binding.body_encoding, "json")

    def test_body_encoding_round_trips_and_rejects_unknown(self):
        self.assertEqual(_binding(bodyEncoding="form").to_dict()["bodyEncoding"], "form")
        self.assertNotIn("bodyEncoding", _binding().to_dict())
        with self.assertRaises(Exception):
            _binding(bodyEncoding="xml")


class ConnectionValuesTest(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        os.environ["TANGRAM_HOME"] = self._home.name
        self.addCleanup(os.environ.pop, "TANGRAM_HOME", None)

    def test_values_only_connection_and_refresh_keeps_them(self):
        save_connection("com.example/keyed", None, secrets={"user": "u"}, settings={"region": "eu"})
        entry = load_connection("com.example/keyed")
        self.assertEqual(template_values(entry), {"secrets.user": "u", "settings.region": "eu"})
        save_connection("com.example/keyed", "tok", refresh_token="r")  # an OAuth refresh rewrites the file
        self.assertEqual(
            template_values(load_connection("com.example/keyed")),
            {"oauth.accessToken": "tok", "secrets.user": "u", "settings.region": "eu"},
        )


class OAuthFailureTest(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        os.environ["TANGRAM_HOME"] = self._home.name
        self.addCleanup(os.environ.pop, "TANGRAM_HOME", None)

    def test_failed_oauth_keeps_the_previous_connection(self):
        import argparse
        from unittest import mock

        from tangram_app import cli_connections

        save_connection("com.example/keyed", "old-token")
        args = argparse.Namespace(oauth=True, token=None, client_secret=None, client_id="c", no_browser=True,
                                  oauth_timeout=1.0, secret=["user=u"], setting=[], tenant=None)
        with mock.patch.object(cli_connections, "oauth_connect", side_effect=RuntimeError("denied")):
            with self.assertRaises(RuntimeError):
                cli_connections.handle_connect(args, FIXTURE, "com.example/keyed")
        entry = load_connection("com.example/keyed")
        self.assertEqual(entry["token"], "old-token")
        self.assertNotIn("secrets", entry)


class _Vendor(BaseHTTPRequestHandler):
    seen: dict = {}

    def do_GET(self):
        _Vendor.seen = {"path": self.path, "auth": self.headers.get("Authorization")}
        payload = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class ConnectedKeyedCallTest(unittest.TestCase):
    def setUp(self):
        self._home = tempfile.TemporaryDirectory()
        self.addCleanup(self._home.cleanup)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Vendor)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def _cli(self, *arguments, stdin: str = ""):
        completed = subprocess.run(
            [sys.executable, "-m", "tangram_app", *arguments],
            capture_output=True,
            text=True,
            input=stdin,
            env={
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                "PATH": os.environ["PATH"],
                "TANGRAM_HOME": self._home.name,
                "HOME": os.environ.get("HOME", ""),
            },
        )
        return json.loads(completed.stdout)

    def test_secrets_settings_basic_auth_and_upstream_route(self):
        connected = self._cli(
            "connect", str(FIXTURE), "--secret", "user=svc.1", "--secret", "pass=-",
            "--setting", "region=eu", "--setting", "projectId=42", stdin=" s3:cr \n",
        )
        self.assertTrue(connected["ok"], connected)
        self.assertEqual(connected["data"]["mode"], "values")
        envelope = self._cli(
            "call", str(FIXTURE), "com.example/keyed#Item.Get@getItem", "--connected",
            "--endpoint", f"http://127.0.0.1:{self.server.server_port}",
            "--input-json", json.dumps({"id": "7", "project_id": "999", "q": "x"}),
        )
        self.assertTrue(envelope["ok"], envelope)
        self.assertEqual(_Vendor.seen["path"], "/v2/eu/items/7?q=x&project_id=42")
        self.assertEqual(_Vendor.seen["auth"], "Basic " + base64.b64encode(b"svc.1: s3:cr ").decode())

    def test_malformed_secret_is_not_echoed(self):
        envelope = self._cli("connect", str(FIXTURE), "--secret", "sk_live_SECRETVALUE")
        self.assertFalse(envelope["ok"])
        self.assertNotIn("SECRETVALUE", json.dumps(envelope))

    def test_bind_applies_routes_on_the_loopback_driver_too(self):
        import asyncio

        from tangram_app import TangramApp

        app = TangramApp.from_package(FIXTURE)
        routes = {"getItem": UpstreamRoute("/v2/eu/items/{id}", (("project_id", "42"),))}
        for remote in (False, True):
            bound = app.bind(backend=f"http://127.0.0.1:{self.server.server_port}", allow_remote=remote, upstream_routes=routes)
            asyncio.run(bound.call("com.example/keyed#Item.Get@getItem", {"id": "7"}))
            self.assertEqual(_Vendor.seen["path"], "/v2/eu/items/7?project_id=42", remote)

    def test_connect_needs_some_credential(self):
        envelope = self._cli("connect", str(FIXTURE))
        self.assertFalse(envelope["ok"])
        self.assertIn("--secret", envelope["error"]["message"])


if __name__ == "__main__":
    unittest.main()
