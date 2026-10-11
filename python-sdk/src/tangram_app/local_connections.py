"""Developer connections for standalone connector execution (bring-your-own token).

`tangram-app connect <app> --token …` stores a developer-supplied OAuth
access token (and/or `--secret`/`--setting` values for API-key connectors) under `~/.tangram/connections/`; `call --connected` then
executes the connector's actions directly against the vendor endpoint
declared in `manifests/api/spec.pkl`, rendering the manifest's auth header
templates with that token. The platform's OAuth broker, publisher
credentials, and multi-user connection model stay in Tangram OS — this
lane is single-developer test tooling, still governed: the manifest's host
allowlist applies, the endpoint must be https (loopback excepted, for
tests), overriding the endpoint requires `endpointOverridable = true`, and
the default read-only policy gates mutations exactly as for apps.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
from urllib.parse import urlsplit

from .connector_templates import TemplateError, render_template
from .local_store import tangram_home
from .pkl import PklEvaluator


class LocalConnectionError(ValueError):
    """A connection operation failed for a caller-actionable reason."""


def connections_root() -> Path:
    return tangram_home() / "connections"


def save_connection(
    app_id: str,
    token: str | None,
    tenant: str | None = None,
    *,
    refresh_token: str | None = None,
    expires_at: str | None = None,
    secrets: dict[str, str] | None = None,
    settings: dict[str, str] | None = None,
) -> Path:
    """Store a connection. Secrets/settings left as None carry over from the stored one (token refreshes keep them)."""
    previous = _read_entry(app_id) or {}
    secrets = previous.get("secrets") if secrets is None else secrets
    settings = previous.get("settings") if settings is None else settings
    if (token is None or not token.strip()) and not secrets and not settings:
        raise LocalConnectionError("a connection needs a non-empty token, --secret or --setting values")
    target = connections_root() / f"{app_id.replace('/', '__')}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    entry: dict = {"id": app_id, "createdAt": datetime.now(timezone.utc).isoformat()}
    if token is not None and token.strip():
        entry["token"] = token.strip()
    if secrets:
        entry["secrets"] = dict(secrets)
    if settings:
        entry["settings"] = dict(settings)
    if tenant is not None:
        entry["tenant"] = tenant
    if refresh_token is not None:
        entry["refreshToken"] = refresh_token
    if expires_at is not None:
        entry["expiresAt"] = expires_at
    # The token is a live credential: the file is BORN 0600 (no chmod window).
    descriptor = os.open(
        target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as sink:
        sink.write(json.dumps(entry))
    target.chmod(stat.S_IRUSR | stat.S_IWUSR)  # O_CREAT mode ignores pre-existing files
    return target


def _read_entry(app_id: str) -> dict | None:
    target = connections_root() / f"{app_id.replace('/', '__')}.json"
    try:
        entry = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def load_connection(app_id: str) -> dict | None:
    entry = _read_entry(app_id)
    return entry if entry and (entry.get("token") or entry.get("secrets") or entry.get("settings")) else None


def template_values(connection: dict) -> dict[str, str]:
    """Dotted template names this connection can fill: oauth.*, secrets.*, settings.*."""
    values: dict[str, str] = {}
    if connection.get("token"):
        values["oauth.accessToken"] = connection["token"]
    if connection.get("tenant"):
        values["oauth.tenantId"] = connection["tenant"]
    for scope in ("secrets", "settings"):
        for key, value in (connection.get(scope) or {}).items():
            values[f"{scope}.{key}"] = str(value)
    return values


def delete_connection(app_id: str) -> bool:
    target = connections_root() / f"{app_id.replace('/', '__')}.json"
    try:
        target.unlink()
        return True
    except OSError:
        return False


def load_connector_spec(package_root: str | Path) -> dict:
    """Evaluate `manifests/api/spec.pkl` and return the connector fields."""
    root = Path(package_root).resolve()
    module = root / "manifests" / "api" / "spec.pkl"
    if not module.is_file():
        raise LocalConnectionError(f"{root} has no manifests/api/spec.pkl")
    spec = PklEvaluator().evaluate(
        module, expression=None, root_dir=root, project_dir=root / "manifests"
    )
    if not isinstance(spec, dict) or not isinstance(spec.get("endpoint"), str):
        raise LocalConnectionError(
            "api/spec.pkl declares no connector endpoint — is this a connector package?"
        )
    return spec


def render_connection(
    spec: dict, connection: dict, *, endpoint_override: str | None = None
) -> tuple[str, dict[str, str]]:
    """Resolve (endpoint, auth headers) for one connected invocation."""
    endpoint = spec["endpoint"]
    if endpoint_override is not None:
        if spec.get("endpointOverridable") is not True:
            raise LocalConnectionError(
                "this connector declares endpointOverridable = false"
            )
        endpoint = endpoint_override
    host = urlsplit(endpoint).hostname or ""
    scheme = urlsplit(endpoint).scheme
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if scheme != "https" and not loopback:
        raise LocalConnectionError(f"connector endpoint must be https, got {endpoint!r}")
    allowlist = spec.get("endpointHostAllowlist") or []
    # The allowlist governs overrides too — credentials must never travel to
    # an arbitrary host. Loopback is exempt (fake-vendor test harnesses).
    if allowlist and not loopback and not _host_allowed(host, allowlist):
        raise LocalConnectionError(
            f"endpoint host {host!r} is not in endpointHostAllowlist {allowlist}"
        )
    values = template_values(connection)
    headers: dict[str, str] = {}
    auth = spec.get("auth") or {}
    for name, template in (auth.get("httpHeaders") or {}).items():
        text = template.get("template") if isinstance(template, dict) else template
        if not isinstance(text, str):
            raise LocalConnectionError(f"auth header {name!r} has no template")
        headers[name] = _render(text, values, header=name)
    if not headers:
        raise LocalConnectionError("connector declares no auth.httpHeaders to render")
    return endpoint, headers


def _render(template: str, values: dict[str, str], *, header: str) -> str:
    try:
        return render_template(template, values, where=f"auth header {header!r}")
    except TemplateError as error:
        raise LocalConnectionError(str(error)) from error


def _host_allowed(host: str, allowlist: list) -> bool:
    for pattern in allowlist:
        if not isinstance(pattern, str):
            continue
        if pattern.startswith("*.") and host.endswith(pattern[1:]):
            return True
        if host == pattern:
            return True
    return False
