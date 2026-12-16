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
| `actAsUser` | `ActAsUser` | MAY | What the app may do as the signed-in person when the platform forwards their requests to it: `scopes` (non-empty, distinct feature identifiers, excluding `all`) and a `reason` shown to the admin. Since `tangram-app-manifest@1.1.0`. See [Acting as the person](#acting-as-the-person). |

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
  reason = "The app looks up people, shares folders and runs SQL using each user's permissions."
}
```

The [replacement 1.1.0 package](versioning.md#replacing-the-original-110-package) changes authoring validation.
It does not update Core. Earlier Core builds may only recognize a fixed list and allow partial grants.
Check the target Core before deploying an app that needs a new feature. The schema checks identifier syntax
(`^[a-z][a-z0-9-]{0,62}$`) and reserves `all`. A valid identifier alone grants no permission.
On Core builds with named delegation, `GET /api/core/v1/token-scopes` lists supported features.
These builds reject unsupported names. Adding a feature does not require another schema release.
The following examples illustrate possible requests.

| Example | What a forwarded request may do |
|---|---|
| `app` | The application's own resources: register, rename and delete them, list its roles and role bindings, and share one of its resources with one of its roles. |
| `sql` | List workspace engines and run SQL as the person. Semantic models and semantic queries depend on Core support. |
| `people` | Look up people and service accounts. |

- Write the reason for the administrator reviewing the app. Name the action and whose permissions
  the app uses. For example, “Folio runs SQL queries using each user’s permissions.” Avoid
  “your permissions” because the administrator may never use the app.
- The reason must contain non-whitespace text and be at most 200 characters.
- On Core builds with named delegation, installation and upgrade require approval of every requested
  feature. Existing grants can cover a request. Missing approval prevents delegated use.
- Check the target platform’s workspace, revocation and expiry rules. An app must respect the caller’s
  permissions and the granted features. A storage credential or SQL session may have a different
  lifetime from the forwarded credential.
- Applications MUST NOT store the token or use it after the request it came with.
