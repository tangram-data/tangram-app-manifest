"""Bounded OpenAPI request rendering and HTTP execution."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
import ipaddress
import json
import math
import re
from typing import Any, Mapping, Sequence
from http.client import InvalidURL
from urllib.error import HTTPError, URLError
from urllib.parse import quote, quote_plus, urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from .errors import DriverError, HttpResponseError, RequestRenderError
from .models import Action, ActionBinding


_PATH_PARAMETER = re.compile(r"\{([^{}]+)\}")
_RESERVED_HEADERS = {
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "host",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}


@dataclass(frozen=True, slots=True)
class RenderedHttpRequest:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None


class OpenApiRequestRenderer:
    """Reverse a compiled binding's flat arguments into an HTTP request."""

    def __init__(
        self,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_url_length: int = 8192,
        max_header_bytes: int = 16 * 1024,
        max_request_bytes: int = 1024 * 1024,
        routes: Mapping[str, Any] | None = None,
    ) -> None:
        self._base = _validate_base_url(base_url)
        self._headers = _validate_fixed_headers(headers or {})
        # operationId → UpstreamRoute (connector_templates): the vendor path + pinned query for `call --connected`
        self._routes = dict(routes or {})
        self.max_url_length = _positive(max_url_length, "max_url_length")
        self.max_header_bytes = _positive(max_header_bytes, "max_header_bytes")
        self.max_request_bytes = _positive(max_request_bytes, "max_request_bytes")

    @property
    def hostname(self) -> str:
        assert self._base.hostname is not None
        return self._base.hostname

    def render(self, binding: ActionBinding, arguments: Any) -> RenderedHttpRequest:
        if not isinstance(arguments, Mapping):
            raise RequestRenderError("HTTP action arguments must be an object")
        route = self._routes.get(binding.operation_id)
        path = route.path if route else binding.path
        pinned_names = {name for name, _ in route.pinned} if route else set()
        query: list[str] = []
        rendered_headers: dict[str, str] = {}
        body_fields: dict[str, Any] = {}
        whole_body: Any = _MISSING

        for exposed_name, value in arguments.items():
            input_binding = binding.input_bindings.get(exposed_name)
            if input_binding is None:
                raise RequestRenderError(
                    f"binding {binding.id!r} has no HTTP input mapping for {exposed_name!r}"
                )
            location, name = input_binding.location, input_binding.name
            if location == "path":
                assert name is not None
                token = "{" + name + "}"
                if token not in path and route:
                    continue  # the upstream path does not use this client path parameter
                if token not in path:
                    raise RequestRenderError(
                        f"path parameter {name!r} is not present in {path!r}"
                    )
                path = path.replace(token, _upstream_segment(value, name) if route else _path_value(value, name))
            elif location == "query":
                assert name is not None
                if name in pinned_names:
                    continue  # pinned upstream values win over the caller's
                query.extend(
                    _query_values(name, value, explode=input_binding.effective_explode)
                )
            elif location == "header":
                assert name is not None
                _validate_header_name(name)
                rendered_headers[name] = _header_value(value, name)
            elif location == "body":
                if name is None:
                    if body_fields or whole_body is not _MISSING:
                        raise RequestRenderError(
                            "binding mixes whole-body and body-field inputs"
                        )
                    whole_body = value
                else:
                    if whole_body is not _MISSING:
                        raise RequestRenderError(
                            "binding mixes whole-body and body-field inputs"
                        )
                    body_fields[name] = value
            else:  # Defensive for graphs constructed without from_dict.
                raise RequestRenderError(
                    f"unsupported HTTP input location {location!r}"
                )

        if route:
            for name, value in route.pinned:
                query.append(f"{quote(name, safe='')}={quote(value, safe='')}")
        unresolved = _PATH_PARAMETER.findall(path)
        if unresolved and route:
            # an upstream path is rendered from secrets/settings — keep it out of error text
            raise RequestRenderError(f"upstream path of {binding.operation_id} has unfilled path parameters")
        if unresolved:
            raise RequestRenderError(
                f"missing path parameter(s): {', '.join(unresolved)}"
            )

        body_value = whole_body if whole_body is not _MISSING else body_fields
        has_body = (
            whole_body is not _MISSING or bool(body_fields) or binding.body_required
        )
        form = binding.body_encoding == "form"
        if not has_body:
            body = None
        else:
            body = _form_bytes(body_value) if form else _json_bytes(body_value)
        if body is not None and len(body) > self.max_request_bytes:
            raise RequestRenderError(
                f"HTTP request body exceeds {self.max_request_bytes} byte limit"
            )

        configured_names = {name.lower() for name in self._headers}
        headers = {
            name: value
            for name, value in rendered_headers.items()
            if name.lower() not in configured_names
        }
        headers.update(
            self._headers
        )  # Configured credentials cannot be agent-overridden.
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else headers.get("Content-Type", "application/json")
        headers.setdefault("Accept", "application/json")
        _check_header_size(headers, self.max_header_bytes)

        base_path = self._base.path.rstrip("/")
        relative_path = path if path.startswith("/") else "/" + path
        url = urlunsplit(
            (
                self._base.scheme,
                self._base.netloc,
                base_path + relative_path,
                "&".join(query),
                "",
            )
        )
        if len(url.encode("utf-8")) > self.max_url_length:
            raise RequestRenderError(
                f"HTTP URL exceeds {self.max_url_length} byte limit"
            )
        return RenderedHttpRequest(binding.method, url, headers, body)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpExecutionDriver:
    """Execute compiled HTTP bindings with explicit network and size bounds.

    Loopback is the default. Set ``allow_remote=True`` only when the configured
    base URL itself is an explicitly trusted connector endpoint. Redirects and
    ambient proxy configuration are disabled in both modes.
    """

    def __init__(
        self,
        base_url: str,
        *,
        headers: Mapping[str, str] | None = None,
        allow_remote: bool = False,
        timeout_seconds: float = 15.0,
        max_url_length: int = 8192,
        max_header_bytes: int = 16 * 1024,
        max_request_bytes: int = 1024 * 1024,
        max_response_bytes: int = 4 * 1024 * 1024,
        routes: Mapping[str, Any] | None = None,
    ) -> None:
        self.renderer = OpenApiRequestRenderer(
            base_url,
            headers=headers,
            max_url_length=max_url_length,
            max_header_bytes=max_header_bytes,
            max_request_bytes=max_request_bytes,
            routes=routes,
        )
        if not allow_remote and not _is_loopback(self.renderer.hostname):
            raise DriverError(
                "remote HTTP backends are disabled; configure a loopback URL or set "
                "allow_remote=True for an explicitly trusted connector endpoint"
            )
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.timeout_seconds = float(timeout_seconds)
        self.max_response_bytes = _positive(max_response_bytes, "max_response_bytes")
        self._opener = build_opener(ProxyHandler({}), _NoRedirect())

    async def invoke(
        self, action: Action, binding: ActionBinding, arguments: Any
    ) -> Any:
        rendered = self.renderer.render(binding, arguments)
        return await asyncio.to_thread(self._invoke_sync, rendered)

    def _invoke_sync(self, rendered: RenderedHttpRequest) -> Any:
        request = Request(
            rendered.url,
            data=rendered.body,
            headers=dict(rendered.headers),
            method=rendered.method,
        )
        try:
            response = self._opener.open(request, timeout=self.timeout_seconds)
        except (InvalidURL, ValueError):
            # InvalidURL (not a ValueError) echoes the URL, which may carry rendered secrets
            raise DriverError("invalid upstream URL") from None
        except HTTPError as error:
            _read_bounded(error, self.max_response_bytes)
            raise HttpResponseError(
                error.code,
                "upstream request failed",
                retryable=error.code == 429 or error.code >= 500,
            ) from error
        except (URLError, TimeoutError, OSError) as error:
            raise DriverError("HTTP transport error") from error
        with response:
            payload = _read_bounded(response, self.max_response_bytes)
            return _decode_response(payload, response.headers.get("Content-Type"))


class LocalHttpDriver(HttpExecutionDriver):
    """Loopback-only HTTP execution driver."""

    def __init__(self, base_url: str, **kwargs: Any) -> None:
        if kwargs.pop("allow_remote", False):
            raise ValueError("LocalHttpDriver cannot enable remote access")
        super().__init__(base_url, allow_remote=False, **kwargs)


def _validate_base_url(value: str):
    if not isinstance(value, str) or not value:
        raise ValueError("base_url must be a non-empty string")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("base_url must be an absolute HTTP or HTTPS URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain a query or fragment")
    return parsed


def _validate_fixed_headers(value: Mapping[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, item in value.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise ValueError("configured HTTP headers must be strings")
        _validate_header_name(name, allow_authorization=True)
        _validate_header_value(item, name)
        result[name] = item
    return result


def _validate_header_name(name: str, *, allow_authorization: bool = False) -> None:
    if not name or any(character in name for character in "\r\n:"):
        raise RequestRenderError(f"invalid HTTP header name {name!r}")
    if name.lower() in _RESERVED_HEADERS and not (
        allow_authorization and name.lower() == "authorization"
    ):
        raise RequestRenderError(f"HTTP header {name!r} is reserved")


def _validate_header_value(value: str, name: str) -> None:
    if "\r" in value or "\n" in value:
        raise RequestRenderError(f"HTTP header {name!r} contains a newline")


def _upstream_segment(value: Any, name: str) -> str:
    """Core's ConnectorUpstreamPath.fill: one percent-encoded segment (`a/b` → `a%2Fb`); empty, `.`, `..` refused."""
    if isinstance(value, (Mapping, list, tuple)):
        raise RequestRenderError(f"path parameter {name!r} must be a single value")
    rendered = _scalar(value, name)
    if rendered in {"", ".", ".."}:
        raise RequestRenderError(f"path parameter {name!r} is empty or a dot segment")
    return quote(rendered, safe="")


def _path_value(value: Any, name: str) -> str:
    values = (
        value if isinstance(value, Sequence)
        and not isinstance(value, (str, bytes, bytearray)) else [value]
    )
    encoded = []
    for item in values:
        rendered = _scalar(item, name)
        if "/" in rendered or "\\" in rendered or rendered in {".", ".."}:
            raise RequestRenderError(
                f"path parameter {name!r} contains a path separator or traversal segment"
            )
        encoded.append(quote(rendered, safe=""))
    # Keep simple-style separators distinct from commas inside a value.
    return ",".join(encoded)


def _query_values(name: str, value: Any, *, explode: bool = True) -> list[str]:
    if isinstance(value, Mapping):
        raise RequestRenderError(
            f"query parameter {name!r} cannot be an object in this SDK version"
        )
    key = quote(name, safe="")
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        encoded = [quote(_scalar(item, name), safe="") for item in value]
        if explode:
            return [f"{key}={item}" for item in encoded]
        return [f"{key}={','.join(encoded)}"]
    return [f"{key}={quote(_scalar(value, name), safe='')}"]


def _header_value(value: Any, name: str) -> str:
    if isinstance(value, Mapping):
        raise RequestRenderError(f"header parameter {name!r} cannot be an object")
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        rendered = ",".join(_scalar(item, name) for item in value)
    else:
        rendered = _scalar(value, name)
    _validate_header_value(rendered, name)
    return rendered


def _scalar(value: Any, name: str) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    raise RequestRenderError(
        f"HTTP parameter {name!r} must be a scalar or array of scalars"
    )


def _form_bytes(value: Any) -> bytes:
    """Bracket-notation form body, as core's ConnectorWireFormat: ``metadata[k]=v``, ``items[0][price]=p``;
    ``None`` sends an empty value."""
    if not isinstance(value, Mapping):
        raise RequestRenderError("a form-encoded request body must be an object")
    pairs: list[tuple[str, str]] = []

    def walk(prefix: str, item: Any) -> None:
        if item is None:
            pairs.append((prefix, ""))
        elif isinstance(item, bool):
            pairs.append((prefix, "true" if item else "false"))
        elif isinstance(item, int):
            pairs.append((prefix, str(item)))
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise RequestRenderError(f"form field {prefix!r} is not a finite number")
            # plain notation, never exponent (1e-07 → 0.0000001)
            exact = Decimal(repr(item))  # shortest repr, never the binary expansion (1e23 → 100000000000000000000000)
            pairs.append((prefix, str(int(exact)) if exact == exact.to_integral_value() else format(exact, "f")))
        elif isinstance(item, str):
            pairs.append((prefix, item))
        elif isinstance(item, Mapping):
            for key, child in item.items():
                walk(f"{prefix}[{key}]", child)
        elif isinstance(item, Sequence):
            for index, child in enumerate(item):
                walk(f"{prefix}[{index}]", child)
        else:
            raise RequestRenderError(f"form field {prefix!r} has an unsupported value")

    for key, item in value.items():
        walk(str(key), item)
    return "&".join(f"{quote_plus(k, safe='*')}={quote_plus(v, safe='*')}" for k, v in pairs).encode("utf-8")


def _json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise RequestRenderError(
            f"HTTP request body is not valid JSON: {error}"
        ) from error


def _check_header_size(headers: Mapping[str, str], limit: int) -> None:
    size = sum(
        len(name.encode("utf-8")) + len(value.encode("utf-8")) + 4
        for name, value in headers.items()
    )
    if size > limit:
        raise RequestRenderError(f"HTTP headers exceed {limit} byte limit")


def _read_bounded(stream, limit: int) -> bytes:
    payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise DriverError(f"HTTP response exceeds {limit} byte limit")
    return payload


def _decode_response(payload: bytes, content_type: str | None) -> Any:
    if not payload:
        return None
    if _is_json_content_type(content_type):
        try:
            return json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DriverError(
                f"HTTP response contains invalid JSON: {error}"
            ) from error
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise DriverError("binary HTTP responses are not supported yet") from error


def _is_json_content_type(value: str | None) -> bool:
    if value is None:
        return False
    media_type = value.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


def _is_loopback(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _positive(value: int, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


_MISSING = object()
