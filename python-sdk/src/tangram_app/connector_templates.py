"""Connector templates for the developer lane (`call --connected`), matching what Tangram OS core renders.

Core evaluates auth-header and `x-tangram-upstream.path` templates with Jinja (Jinjava). This module covers the subset
connector manifests use — `{{ secrets.k }}`, `{{ settings.k }}`, `{{ oauth.accessToken }}`, string literals, `~`
joins, parentheses and the `b64encode` filter — and refuses anything else rather than guessing.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Mapping

import yaml


class TemplateError(ValueError):
    """A template uses a value this connection lacks, or syntax outside the supported subset."""


_TOKEN = re.compile(r"\s*(?:(?P<ref>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
                    r"|'(?P<sq>[^'\\]*)'|\"(?P<dq>[^\"\\]*)\"|(?P<op>[~|()]))")  # no escapes in literals
_FILTERS = {"b64encode": lambda s: base64.b64encode(s.encode("utf-8")).decode("ascii"), "trim": str.strip}


def render_template(template: str, values: Mapping[str, str], *, where: str) -> str:
    """Render `{{ ... }}` expressions; `values` maps dotted names (`secrets.apiKey`) to strings."""
    if "{%" in template or "{#" in template:
        # blocks and comments would change what is rendered (or hide interpolations) — not in the supported subset
        raise TemplateError(f"{where}: Jinja blocks/comments are not supported locally")
    out: list[str] = []
    pos = 0
    while True:
        start = template.find("{{", pos)
        if start < 0:
            out.append(template[pos:])
            return "".join(out)
        end = template.find("}}", start + 2)
        if end < 0:
            raise TemplateError(f"{where}: unterminated '{{{{' in template")
        out.append(template[pos:start])
        out.append(_Expr(template[start + 2 : end], values, where).value())
        pos = end + 2


class _Expr:
    """expr := term ('~' term)* ; term := primary ('|' filter)* ; primary := name | 'literal' | '(' expr ')'
    (filters bind tighter than `~`, as in Jinja: `a ~ b | f` is `a ~ (b | f)`)"""

    def __init__(self, text: str, values: Mapping[str, str], where: str) -> None:
        self.tokens: list[tuple[str, str]] = []
        i = 0
        while i < len(text):
            if text[i:].strip() == "":
                break
            m = _TOKEN.match(text, i)
            if not m:
                raise TemplateError(f"{where}: unsupported template syntax {text.strip()!r}")
            kind = next(k for k in ("ref", "sq", "dq", "op") if m.group(k) is not None)
            self.tokens.append(("lit" if kind in ("sq", "dq") else kind, m.group(kind)))
            i = m.end()
        self.i = 0
        self.values = values
        self.where = where
        self.text = text.strip()

    def value(self) -> str:
        result = self._expr()
        if self.i != len(self.tokens):
            raise TemplateError(f"{self.where}: unsupported template syntax {self.text!r}")
        return result

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def _expr(self) -> str:
        result = self._term()
        while self._peek() == ("op", "~"):
            self.i += 1
            result += self._term()
        return result

    def _term(self) -> str:
        result = self._primary()
        while self._peek() == ("op", "|"):
            self.i += 1
            name = self._peek()
            if not name or name[0] != "ref" or name[1] not in _FILTERS:
                raise TemplateError(f"{self.where}: unsupported filter in {self.text!r} (supported: {', '.join(_FILTERS)})")
            self.i += 1
            result = _FILTERS[name[1]](result)
        return result

    def _primary(self) -> str:
        token = self._peek()
        if token is None:
            raise TemplateError(f"{self.where}: incomplete template expression {self.text!r}")
        self.i += 1
        kind, text = token
        if kind == "lit":
            return text
        if kind == "ref":
            if text not in self.values:
                raise TemplateError(
                    f"{self.where} needs {{{{{text}}}}}, which this developer connection does not carry "
                    "(connect with --token/--oauth for oauth.*, --secret NAME=VALUE, --setting NAME=VALUE)"
                )
            return self.values[text]
        if token == ("op", "("):
            inner = self._expr()
            if self._peek() != ("op", ")"):
                raise TemplateError(f"{self.where}: unbalanced parentheses in {self.text!r}")
            self.i += 1
            return inner
        raise TemplateError(f"{self.where}: unsupported template syntax {self.text!r}")


def split_upstream(template: str) -> tuple[str, list[tuple[str, str]]]:
    """Path part and pinned `?name=value&...` pairs; `?`, `&`, `=` inside `{{ }}` belong to the expression."""
    index = _top_level(template, "?")
    if index < 0:
        return template, []
    pairs = []
    for part in _split_top_level(template[index + 1 :], "&"):
        if part:
            eq = _top_level(part, "=")
            pairs.append((part, "") if eq < 0 else (part[:eq], part[eq + 1 :]))
    return template[:index], pairs


def _top_level(text: str, char: str) -> int:
    depth = False
    i = 0
    while i < len(text):
        if not depth and text.startswith("{{", i):
            depth, i = True, i + 2
        elif depth and text.startswith("}}", i):
            depth, i = False, i + 2
        elif not depth and text[i] == char:
            return i
        else:
            i += 1
    return -1


def _split_top_level(text: str, char: str) -> list[str]:
    parts = []
    while (i := _top_level(text, char)) >= 0:
        parts.append(text[:i])
        text = text[i + 1 :]
    return parts + [text]


@dataclass(frozen=True)
class UpstreamRoute:
    """A rendered `x-tangram-upstream.path`: the path (still holding `{param}` placeholders) and pinned query."""

    path: str
    pinned: tuple[tuple[str, str], ...] = ()


def upstream_routes(
    package_root: str | Path, spec: Mapping[str, Any], values: Mapping[str, str], *, only: str | None = None
) -> dict[str, UpstreamRoute]:
    """operationId → rendered upstream route for operations declaring `x-tangram-upstream.path` (or just `only`)."""
    api_file = Path(package_root).resolve() / "manifests" / "api" / str(spec.get("apiSpecFile") or "open_api.yml")
    try:
        document = yaml.safe_load(api_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        raise TemplateError(f"cannot read {api_file}: {error}") from error
    routes: dict[str, UpstreamRoute] = {}
    paths = document.get("paths") if isinstance(document, Mapping) else None
    for path_item in (paths.values() if isinstance(paths, Mapping) else ()):
        if not isinstance(path_item, Mapping):
            continue
        for operation in path_item.values():
            if not isinstance(operation, Mapping) or not isinstance(operation.get("operationId"), str):
                continue
            upstream = operation.get("x-tangram-upstream")
            template = upstream.get("path") if isinstance(upstream, Mapping) else None
            if not isinstance(template, str) or not template.strip():
                continue
            op_id = operation["operationId"]
            if only is not None and op_id != only:
                continue
            where = f"x-tangram-upstream.path of {op_id}"
            path_tpl, pinned_tpl = split_upstream(template.strip())
            pinned = []
            for name, value_tpl in pinned_tpl:
                value = render_template(value_tpl, values, where=where)
                if not value.strip():
                    raise TemplateError(f"{where}: pinned query parameter {name!r} rendered empty")
                pinned.append((name, value))
            path = render_template(path_tpl, values, where=where)
            # rendered values must not add or remove `{param}` placeholders (and never reach error text)
            literal = _JINJA.sub("", path_tpl)
            if any(path.count(c) != literal.count(c) for c in "{}") or sorted(_SINGLE_BRACE.findall(path)) != sorted(
                _SINGLE_BRACE.findall(literal)
            ):
                raise TemplateError(f"{where}: a rendered value contains '{{' or '}}'")
            if _unsafe_path(path):
                # no rendered value in the message: it may carry a secret
                raise TemplateError(f"{where}: rendered path has a traversal segment or reserved character")
            routes[op_id] = UpstreamRoute(path if path.startswith("/") else "/" + path, tuple(pinned))
    return routes


_ENCODED_UNSAFE = re.compile(r"%(2e|2f|5c|3f|23|00)", re.IGNORECASE)
# anything outside RFC 3986 path characters (plus `{}` placeholders): spaces, controls, `?`, `#`, `\`
_NOT_PATH_CHAR = re.compile(r"[^A-Za-z0-9\-._~!$&'()*+,;=:@/%{}]")


def _unsafe_path(path: str) -> bool:
    """`.`/`..` segments, `?`, `#`, `\\`, or their percent-encoded forms (servers may decode before routing)."""
    if _ENCODED_UNSAFE.search(path) or _NOT_PATH_CHAR.search(path):
        return True
    return any(seg in (".", "..") for seg in path.split("/"))


_SINGLE_BRACE = re.compile(r"\{([A-Za-z0-9_.\-]+)\}")
_PINNED_NAME = re.compile(r"[A-Za-z0-9_.\-\[\]]+")


def upstream_problems(operation: Mapping[str, Any], path_params: set[str]) -> list[str]:
    """Core's ManifestValidator rules for `x-tangram-upstream.path`: `{name}` placeholders must be path parameters of
    the client path; pinned query parameters need a name and a value, with Jinja values only."""
    upstream = operation.get("x-tangram-upstream")
    if upstream is None:
        return []
    template = upstream.get("path") if isinstance(upstream, Mapping) else None
    if not isinstance(template, str) or not template.strip():
        return ["x-tangram-upstream needs a non-empty path"]
    path, pinned = split_upstream(template.strip())
    problems = [
        f"x-tangram-upstream.path uses {{{name}}}, not a path parameter of this operation"
        for name in _SINGLE_BRACE.findall(_JINJA.sub("", path))
        if name not in path_params
    ]
    for name, value in pinned:
        if not _PINNED_NAME.fullmatch(name) or not value or re.search(r"[{}]", _JINJA.sub("", value)):
            problems.append(f"x-tangram-upstream.path has an invalid pinned query parameter {name}={value!r}")
    return problems


_JINJA = re.compile(r"\{\{.*?\}\}")


_OAUTH_REF = re.compile(r"\{\{\s*oauth\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
_OAUTH_FIELDS = ("accessToken", "tenantId", "tokenType")


def oauth_ref_problems(spec: Mapping[str, Any], document: Any) -> list[tuple[str, str]]:
    """Core's {{oauth.*}} reference rules over auth-header templates and every `x-tangram-upstream.path`:
    an oauth block must exist, tenantId needs oauth.tenant, and only known fields resolve."""
    templates: list[tuple[str, str]] = []
    auth = spec.get("auth") if isinstance(spec.get("auth"), Mapping) else {}
    for name, header in (auth.get("httpHeaders") or {}).items():
        text = header.get("template") if isinstance(header, Mapping) else header
        if isinstance(text, str):
            templates.append((f"manifests/api/spec.pkl#auth.httpHeaders[{name}]", text))
    paths = document.get("paths") if isinstance(document, Mapping) else None
    # malformed documents are reported by the OpenAPI index (openapi.paths), not here
    for path_item in (paths.values() if isinstance(paths, Mapping) else ()):
        for operation in (path_item.values() if isinstance(path_item, Mapping) else ()):
            upstream = operation.get("x-tangram-upstream") if isinstance(operation, Mapping) else None
            text = upstream.get("path") if isinstance(upstream, Mapping) else None
            if isinstance(text, str):
                templates.append((f"x-tangram-upstream.path of {operation.get('operationId')}", text))
    oauth = spec.get("oauth")
    problems = []
    for where, text in templates:
        refs = list(dict.fromkeys(_OAUTH_REF.findall(text)))
        if refs and not isinstance(oauth, Mapping):
            problems.append((where, f"references {{{{oauth.{refs[0]}}}}} but no oauth block is declared"))
        elif "tenantId" in refs and not oauth.get("tenant"):
            problems.append((where, "references {{oauth.tenantId}} but oauth.tenant is not configured"))
        else:
            problems += [(where, f"unknown oauth field {{{{oauth.{r}}}}} (known: {', '.join(_OAUTH_FIELDS)})")
                         for r in refs if r not in _OAUTH_FIELDS]
    return problems
