# 0.1.0rc11

Connector development lane brought to parity with Tangram OS core, plus validator, skill and local UI fixes.

- `tangram inspect` / `tangram call` accept form-only request bodies (`application/x-www-form-urlencoded`, e.g. Stripe, Mixpanel) and send them bracket-encoded exactly as core does.
- `call --connected` follows `x-tangram-upstream.path`: Jinja-rendered vendor paths, `{param}` placeholders, and pinned `?name={{...}}` query parameters that replace the caller's.
- `tangram connect . --secret NAME=VALUE --setting NAME=VALUE` stores values for `{{secrets.*}}` / `{{settings.*}}` templates (`NAME=-` reads stdin), so API-key connectors can be live-tested locally; they survive OAuth refreshes, and a failed OAuth dance leaves the previous connection intact.
- Auth and upstream templates support references, `~` joins, string literals and `| b64encode` (Basic auth from two secrets); other Jinja syntax is refused rather than guessed. Rendered values never appear in error output.
- `tangram validate` applies core's rules to `x-tangram-upstream.path` (path placeholders, pinned query parameters) and to `{{oauth.*}}` references in auth headers and upstream paths; `HttpEndpoint` bindings must use https with a literal host.
- The local UI runtime stages the app's `ui/shared` kit; the connector- and app-builder skills document shared UI kits, the `Search` action convention, and the new connect lane.
- Packaged skill installation honors `CODEX_HOME`, and the pip shim prefers the native CLI for the skill namespace.

Install with `python -m pip install --upgrade tangram-app-sdk==0.1.0rc11`.

# 0.1.0rc10

This release publishes the workspace command surface previously available in newer source checkouts and Desktop bundles but absent from the PyPI rc9 wheel.

- Adds pinned target resolution with `tangram-app context resolve` and installed-app discovery and invocation with `tangram-app app search`, `inspect`, and `call`.
- Adds durable invocation status and resume, Desktop-mediated approvals, workspace knowledge commands, and installed-app skill projection.
- Adds the unified `tangram` entry point and packaged SQL skill, alongside lifecycle, endpoint parsing, and credential matching fixes.
- Keeps the local app development workflow. Workspace operations require a compatible Tangram server and native CLI; interactive approvals require Desktop. Installing this wheel does not update those components.

Install with `python -m pip install --upgrade tangram-app-sdk==0.1.0rc10`.

The release workflow checks the workspace command help from a clean wheel installation before publishing, preventing source-only availability from being mistaken for released capabilities.
