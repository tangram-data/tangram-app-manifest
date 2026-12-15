# Application

**Spec revision:** 1.0

## Identity and metadata — `app.pkl`

`manifests/app.pkl` is the entry point of every manifest package. It declares the application's identity and catalog metadata as top-level fields.

```pkl
manifestSpecVersion = "v1"
group       = "com.intuit"
name        = "quickbooks"
version     = "0.1.0"
appType     = "Connector"
category    = "finance"
tags        = List("quickbooks", "accounting", "oauth")
description = "QuickBooks Online connector: query company data, record expenses, attach receipt notes."
providerWebsite = "https://developer.intuit.com"
readme      = read("README.md").text
```

### Fields

| Field | Type | Req. | Meaning |
|---|---|---|---|
| `manifestSpecVersion` | `String` | MUST | The manifest spec version this package targets. This revision defines `"v1"`. |
| `group` | `String` | MUST | Publisher namespace; reverse-DNS form is the RECOMMENDED convention (e.g. `com.intuit`, `ai.tangram`). Together with `name`, globally identifies the application. |
| `name` | `String` | MUST | Application name, unique within the group. |
| `version` | `String` | MUST | Application package version (semantic versioning RECOMMENDED). |
| `appType` | `"App" \| "Connector" \| "Agent"` | MUST | Application type. Platforms MUST reject a missing or unknown value, and MUST reject the removed pre-1.0 values (`NativeApp`, `PlatformApp`, `ConnectorApp`) with a pointer to the replacement type. |
| `description` | `String` | SHOULD | One-paragraph catalog description. |
| `readme` | `String` | SHOULD | Long-form description; conventionally `read("README.md").text`. |
| `category` | `String` | MAY | Catalog category (free-form). |
| `tags` | `List<String>` | MAY | Catalog search tags. |
| `license` | `String` | MAY | SPDX license identifier (e.g. `Apache-2.0`). |
| `providerWebsite` | `String` | MAY | The upstream provider's site (Connectors). |
| `website` | `String` | MAY | The application's own site. |
| `supportedCloudProviders` | `List<CloudProvider>` | MAY | Restricts installation to the listed providers (`Local`, `AWS`, `Azure`, `GCP`, `Scaleway`, `Ovh`). Omitted means all. |
| `minimumTangramOSVersion` | `String` | MAY | The oldest Tangram OS release this app version runs on (`MAJOR.MINOR.PATCH`, e.g. `"1.1.0"`). Since `tangram-app-manifest@1.1.0`. The platform also derives a floor from the schema version the package pins; see [Platform compatibility](versioning.md#platform-compatibility). |
| `knowledgeSources` | `Mapping<String, knowledge.Source>` | MAY | Collections the app offers for syncing into Knowledge Spaces, by source name. Any app type. Since `tangram-app-manifest@1.1.0` (needs Tangram OS 1.1.0); see [Knowledge sources](knowledge.md). Type it as `knowledge.Sources`. |
| `actAsUser` | `ActAsUser` | MAY | What the app may do as the signed-in person when the platform forwards their requests to it: `scopes` (non-empty, from `app`, `sql`, `people`, `all`) and a `reason` shown to the admin. Since `tangram-app-manifest@1.1.0`. See [Acting as the person](#acting-as-the-person). |

The pair `group/name` is the application's canonical reference everywhere else in the platform: agent tool bindings (`com.acme/salesforce`), UI component catalog names (`{group}/{app}/{component}`), resource-type identities, and OAuth callback paths.

The reserved group `ai.tangram-os` identifies the platform itself; the well-known application `ai.tangram-os/core` owns the platform super types (see [Resources & Actions](resources.md#platform-super-types)). Third-party manifests MUST NOT claim the reserved group; this is registration policy, enforced by the platform rather than the schema.

## Configuration — settings and secrets

Applications declare install-time configuration as typed field lists. Values are supplied by the workspace administrator at install and reach the application through deployment expressions (`getConfig`/`getSecret`) or connector header templates (`{{settings.*}}`/`{{secrets.*}}`) — never hard-coded in the manifest.

- `manifests/settings.pkl` MUST expose a top-level `settings: List<ConfigField>` expression for non-sensitive configuration.
- `manifests/secrets.pkl` MUST expose a top-level `secrets: List<ConfigField>` expression for sensitive values. Platforms MUST store these in their secret store and MUST NOT echo them back in APIs or logs.

```pkl
import "@tangram-app-manifest/manifest.pkl" as manifest

secrets = List(
  new manifest.ConfigField {
    name = "token"
    required = true
    description = "Databricks PAT token of a workspace admin"
  }
)
```

### `ConfigField`

| Field | Type | Req. | Meaning |
|---|---|---|---|
| `name` | `String` | MUST | Key the value is supplied and referenced under. |
| `description` | `String` | MUST | Shown on the install form. |
| `required` | `Boolean` | MUST | Whether install may proceed without a value. |
| `default` | `String?` | MAY | Pre-filled default. |
| `example` | `String?` | MAY | Placeholder/example shown to the administrator. |

Note that connector *OAuth client credentials* are not workspace secrets — they are global publisher-scoped system secrets named by the OAuth declaration (see [Connectors](connector.md#client-credentials)).


## Acting as the person

By default an application backend never receives a person's credential: the gateway sends only the platform identity
header. An application that must call the platform *as* the person (share its resources with their rights, run SQL
as them) declares `actAsUser` in `app.pkl`:

```pkl
import "@tangram-app-manifest/manifest.pkl"

actAsUser: manifest.ActAsUser = new {
  scopes { "app"; "sql"; "people" }
  reason = "So people can share folders and run data tabs with their own access."
}
```

| Scope | What a forwarded request may do |
|---|---|
| `app` | The application's own resources: register, rename and delete them, list its roles and role bindings, and share one of its resources with one of its roles. |
| `sql` | List the workspace's SQL engines and semantic models, compile semantic queries to SQL, and log in to the SQL gateway as the person. Semantic models and engines stay in the application's workspace. |
| `people` | Look up people and service accounts. |
| `all` | Anything the person can do, in any workspace, except minting credentials (no access tokens, no calls to other apps as the person). |

`reason` is the one sentence the admin reads before approving. Write it from the admin's side: start with "So" and
say what people get, not what the app does internally. Avoid "as you" (the admin approves for everyone) and
implementation words (register, datasets, clusters). For example "So people see and change only the tables they're
allowed to, and tables they create are theirs.", not "Create and manage Iceberg tables and catalogs as you". The
scopes say what the app may do; the reason says why that is good for the people using it.

- The admin installing the application sees the scopes and the reason and approves them, or fewer; installing
  without choosing grants what the version requests (unless the admin already chose). Upgrades never change the
  grant: scopes a new version adds stay ungranted until the admin approves them. The admin can change or revoke the
  grant at any time; uninstalling deletes it.
- The platform forwards only the scopes both granted and requested by the installed version, as a short-lived token
  (at most 15 minutes, never longer than the caller's own). Every scope but `all` works only in the installation's
  workspace. It keeps the caller's own limits (personal access token restrictions, agent approvals).
- Revocation applies to new requests within seconds. An open WebSocket is closed within 30 seconds; an open SQL
  session ends when its token expires (at most 15 minutes).
- Applications MUST NOT store the token or use it after the request it came with.
