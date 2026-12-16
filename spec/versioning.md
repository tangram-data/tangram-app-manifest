# Versioning

**Spec revision:** 1.0

Three version numbers are in play, with distinct roles:

| Version | Declared where | Governs |
|---|---|---|
| **Manifest spec version** (`"v1"`) | `app.pkl` → `manifestSpecVersion` | The manifest *vocabulary* a package targets. Platforms advertise the spec versions they accept. |
| **Schema package version** (`tangram-app-manifest@1.0.0`) | `PklProject` dependency pin | The exact authoring schema. Semantic versioning; consumers pin exact versions and record checksums in `PklProject.deps.json`. |
| **Application version** (`0.1.0`, …) | `app.pkl` → `version` | The application package itself; drives catalog updates and upgrade flows. |

## Compatibility rules for the schema package

Because the JSON projection is the wire contract ([Package Layout](package.md#evaluation-model)), the following are **breaking changes** and REQUIRE a major version bump:

- Renaming or removing a serialized field.
- Changing a discriminator value (`kind`/`type` literals).
- Removing or renaming a schema module.
- Narrowing a type or constraint such that previously valid manifests fail.

Additive changes — new optional fields, new discriminated-union variants, new modules, new constants — are minor versions. Purely internal changes (docs, constraint error messages) are patches.

A contract fixture (a manifest exercising the full vocabulary, rendered to JSON and snapshot-diffed) guards these rules in the schema repository; intentional drift is regenerated and reviewed in the release commit.

## Replacing the original 1.1.0 package

The replacement of `tangram-app-manifest@1.1.0` is a one-time exception to the major version rule.
The original and replacement have different checksums. The manifest vocabulary remains `v1`.
The replacement rejects `all` and blank reasons. Remove unnecessary `actAsUser` declarations or
list the specific features the app needs. Check that the target Core supports those features
before upgrading. Existing wildcard grants do not establish consent for new permissions.

After the replacement is published, clear the cached copy of this package version on developer
machines and CI runners. Run `pkl project resolve` in each affected manifest directory, review
the new checksum in `PklProject.deps.json`, and commit the updated lockfile. Rebuild and test the app.
A clean build with an old lockfile can fail checksum verification.

For the standard registry URI, the package is under
`~/.pkl/cache/package-{1,2}/pkg.pkl-lang.org/github.com/tangram-data/tangram-app-manifest/tangram-app-manifest@1.1.0`.
Remove only that version from the applicable cache directories, including any custom cache directory,
and invalidate CI cache keys containing it.

Check existing App Hub archives, generated projects and SDK templates for old lockfiles.
If a published Pkl package embeds the old dependency checksum, its maintainer must resolve the
dependency again and republish the dependent package. Updating only the consumer’s lockfile
cannot repair embedded checksums. Older apps that request `all` need a new manifest before rebuilding.

## Platform compatibility

An app version can need platform features an older Tangram OS lacks. Two inputs decide the oldest Tangram OS it runs on:

- **Declared:** `minimumTangramOSVersion` in `app.pkl` (optional, `MAJOR.MINOR.PATCH`). Type it with `manifest.TangramOSVersion` to have Pkl check the format.
- **Derived:** the `tangram-app-manifest` version pinned in `PklProject.deps.json`. Each schema minor maps to the first Tangram OS release that understands it:

| Schema | First Tangram OS |
|---|---|
| `1.0.x` | `1.0.0` |
| `1.1.x` | `1.1.0` |

The **effective minimum** is the higher of the two. Versions compare by semantic versioning (a pre-release sorts before its release; build metadata is ignored).

- A platform MUST refuse to install or upgrade to an app version whose effective minimum is newer than itself, naming both versions.
- A platform MUST treat a pinned schema minor it doesn't know as too new.
- A platform MUST NOT refuse to *register* such a version: a catalog holds versions for many platform releases. It SHOULD mark versions the running platform can't install.
- Tooling SHOULD warn when the declared minimum is older than the derived one.

## Forward declarations

The schema deliberately admits some values the current runtime rejects (e.g. `PrivateKeyJwt` token auth, `NamedTenant` connection scope, the `UserInfo`/`RequiredAtInstall` tenant sources, the reserved `scopePrivilegePropagation` field). This lets authors declare intent ahead of runtime support. A conforming platform MUST reject such declarations **at install or first use with a clear "not yet supported" error**, never by failing silently or misbehaving later. This spec marks each such value where it is defined.

## Platform obligations

- A platform MUST reject a manifest whose `manifestSpecVersion` it does not support, naming the versions it does.
- A platform MUST reject removed vocabulary with a pointer to the replacement (e.g. `appType = "ConnectorApp"` → `"Connector"`), not a generic parse error.
- A platform SHOULD evaluate manifests against the exact schema package version the manifest pins, so author-side and platform-side validation agree.

## Application upgrades

Application `version` changes flow through the platform catalog. Authors SHOULD treat these as breaking for installed workspaces and document migration: removing a resource type or action other principals may hold roles on; renaming a component (its Service name changes); changing an OAuth `connectionScope` to exclude a mode with live connections; removing a declared setting or secret that deployment expressions read.

## Spec revisions

This prose specification is revised alongside the schema package. A spec revision that only clarifies prose does not change `manifestSpecVersion`; a revision that changes the vocabulary ships with a new schema major version, and — if platforms cannot accept old and new packages simultaneously — a new `manifestSpecVersion`.
