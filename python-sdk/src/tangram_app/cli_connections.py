"""CLI handlers for developer connections (connect / disconnect / --connected).

Split from cli.py to keep the command shell small; these return the same
envelope-data dicts the other command branches do.
"""

from __future__ import annotations

import asyncio
import sys

from .connector_templates import upstream_routes
from .local_connections import (
    delete_connection,
    load_connection,
    load_connector_spec,
    render_connection,
    save_connection,
    template_values,
)
from .local_oauth import ensure_fresh, oauth_connect


class ConnectionArgumentsError(ValueError):
    """Raised for caller-actionable connect/call argument problems."""


def _pairs(items: list[str], flag: str, stdin_used: list[bool]) -> dict[str, str] | None:
    """NAME=VALUE flags; a single NAME=- reads the value from stdin (keeps secrets out of shell history)."""
    if not items:
        return None
    values: dict[str, str] = {}
    for item in items:
        name, sep, value = item.partition("=")
        if not sep or not name.strip():
            # never echo the argument: it may be the credential itself
            raise ConnectionArgumentsError(f"{flag} expects NAME=VALUE")
        if value == "-":
            if stdin_used[0]:
                raise ConnectionArgumentsError("only one value (token, --secret or --setting) can be read from stdin")
            stdin_used[0] = True
            # verbatim except one trailing newline (echo/printf pipelines); spaces can be part of a secret
            value = sys.stdin.read()
            value = value[:-2] if value.endswith("\r\n") else value[:-1] if value.endswith("\n") else value
        values[name.strip()] = value
    return values


def handle_connect(args, root, app_id: str) -> dict:
    stdin_used = [args.token == "-" or args.client_secret == "-"]
    secrets = _pairs(args.secret, "--secret", stdin_used)
    settings = _pairs(args.setting, "--setting", stdin_used)
    if not (args.oauth or args.token or secrets or settings):
        raise ConnectionArgumentsError("connect needs --token, --oauth, or --secret/--setting values")
    if args.oauth:
        secret = args.client_secret
        if secret == "-":
            secret = sys.stdin.read().strip()
        if args.no_browser:
            def on_url(url: str) -> None:
                print(f"Open to authorize: {url}", file=sys.stderr)
        else:
            import webbrowser

            on_url = webbrowser.open
        summary = oauth_connect(
            root,
            app_id,
            client_id=args.client_id,
            client_secret=secret,
            on_url=on_url,
            timeout_seconds=args.oauth_timeout,
            secrets=secrets,
            settings=settings,
        )
        return {"connected": app_id, "mode": "oauth", **summary}
    token = sys.stdin.read() if args.token == "-" else args.token
    load_connector_spec(root)  # refuse non-connector packages up front
    stored = save_connection(app_id, token, tenant=args.tenant, secrets=secrets, settings=settings)
    names = sorted([f"secrets.{k}" for k in secrets or {}] + [f"settings.{k}" for k in settings or {}])
    return {"connected": app_id, "mode": "token" if token else "values", "connection": str(stored), "values": names}


def handle_disconnect(app_id: str) -> dict:
    return {"disconnected": app_id, "removed": delete_connection(app_id)}


def connected_call(args, app, root, arguments, *, policy=None) -> dict:
    spec = load_connector_spec(root)
    connection = load_connection(app.graph.package.id)
    if connection is None:
        raise ConnectionArgumentsError(
            f"no developer connection for {app.graph.package.id}; run "
            f"`tangram connect {args.target} --oauth` (or --token ...) first"
        )
    connection = ensure_fresh(spec, app.graph.package.id, connection)
    endpoint, auth_headers = render_connection(
        spec, connection, endpoint_override=args.endpoint
    )
    operation_id = app.graph.resolve(args.binding)[1].operation_id
    routes = upstream_routes(root, spec, template_values(connection), only=operation_id)
    bound = app.bind(
        backend=endpoint,
        headers=auth_headers,
        policy=policy,
        audit_path=args.audit_path,
        timeout_seconds=args.timeout,
        allow_remote=True,
        upstream_routes=routes,
    )
    result = asyncio.run(bound.call(args.binding, arguments))
    binding_id = bound.graph.resolve(args.binding)[1].id
    return {"bindingId": binding_id, "result": result, "endpoint": endpoint}
