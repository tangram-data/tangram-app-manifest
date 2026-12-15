"""Which Tangram OS an app needs: the declared `minimumTangramOSVersion` and the floor implied by the
tangram-app-manifest schema version the package pins. Mirrors core's AppOsCompatibility."""

from __future__ import annotations

import re
from typing import Any, Mapping

# schema "major.minor" -> first Tangram OS release that understands it; keep in step with core's
# TangramOSRelease.ManifestSchemas.
MANIFEST_SCHEMAS: dict[str, str] = {"1.0": "1.0.0", "1.1": "1.1.0", "1.2": "1.1.0"}

# ASCII digits only (Python's \d is Unicode-aware); same grammar as core and manifest.TangramOSVersion.
_NUM = r"(?:0|[1-9][0-9]*)"
_PRE_ID = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_SEMVER = re.compile(
    rf"({_NUM})\.({_NUM})\.({_NUM})"
    rf"(?:-({_PRE_ID}(?:\.{_PRE_ID})*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_PIN = re.compile(r"/tangram-data/tangram-app-manifest/tangram-app-manifest@([0-9A-Za-z.+-]+)$")


def _numeric(digits: str) -> tuple[int, str]:
    """Orders decimal strings without converting them (no leading zeros, so longer is larger)."""
    return len(digits), digits


def parse(version: str) -> tuple | None:
    """A sortable key for a semantic version (pre-release before release, build metadata ignored), or None."""
    m = _SEMVER.fullmatch(version) if isinstance(version, str) else None
    if not m:
        return None
    core = (_numeric(m.group(1)), _numeric(m.group(2)), _numeric(m.group(3)))
    if m.group(4) is None:
        return core + ((1,),)
    ids = tuple(
        (0, _numeric(p), "") if p.isascii() and p.isdigit() else (1, (0, ""), p) for p in m.group(4).split(".")
    )
    return core + ((0,) + ids,)


def pinned_schema(lock: Mapping[str, Any]) -> str | None:
    """The highest valid tangram-app-manifest version a PklProject.deps.json resolves, or None. Only the canonical
    package identity counts; a vendored `local` dependency is taken at the version its URI names."""
    resolved = lock.get("resolvedDependencies")
    if not isinstance(resolved, Mapping):
        return None
    found = []
    for entry in resolved.values():
        uri = entry.get("uri") if isinstance(entry, Mapping) else None
        m = _PIN.search(uri) if isinstance(uri, str) else None
        if m and parse(m.group(1)) is not None:
            found.append(m.group(1))
    return max(found, key=parse) if found else None


def derived_minimum(schema: str | None) -> tuple[str | None, str | None]:
    """(minimum Tangram OS implied by the pinned schema, problem) — problem when the schema is newer than known."""
    m = _SEMVER.fullmatch(schema) if schema else None
    if m is None:
        return None, None
    found = MANIFEST_SCHEMAS.get(f"{m.group(1)}.{m.group(2)}")
    if found is None:
        return None, f"tangram-app-manifest@{schema} is newer than this SDK knows"
    return found, None


def effective_minimum(declared: str | None, derived: str | None) -> str | None:
    candidates = [v for v in (declared, derived) if v is not None and parse(v) is not None]
    return max(candidates, key=parse) if candidates else None


def validate(app: Any, schema: str | None, findings: Any) -> None:
    """Findings for the declared minimum and the floor the pinned schema implies."""
    where = "manifests/app.pkl#minimumTangramOSVersion"
    declared = app.minimum_tangram_os_version
    if declared is not None and parse(declared) is None:
        findings.error("application.min_os_version", where, f"{declared!r} is not a version like 1.1.0")
        declared = None
    derived, problem = derived_minimum(schema)
    if problem:
        findings.warn("application.min_os_derived", "manifests/PklProject.deps.json", problem)
    effective = effective_minimum(declared, derived)
    if declared is not None and derived is not None and parse(declared) < parse(derived):
        findings.warn(
            "application.min_os_derived",
            where,
            f"the pinned tangram-app-manifest needs Tangram OS {derived}; the effective minimum is {effective}",
        )
    if effective is not None:
        findings.ok("application.min_os", where, f"needs Tangram OS {effective} or newer")
