---
name: tangram-connector-builder
description: Build a Tangram CONNECTOR app that maps an external SaaS HTTP API (Gmail, Slack, QuickBooks, Notion style) into governed typed actions with OAuth handled by the platform. Use when asked to create or modify a connector, integrate a third-party API/service into Tangram, or wire vendor OAuth. For apps with their own backend/database/UI use tangram-app-builder instead.
---

# Build a Tangram connector

A connector is a **manifest-only** Tangram app (`appType = "Connector"`):
Pkl manifests + an OpenAPI file describing a subset of a VENDOR's HTTP API.
There is no backend to write — the Tangram OS gateway executes every action
against the vendor endpoint, injecting OAuth credentials the platform
manages. Your job is modeling: which vendor operations become which typed
actions, with what privilege/effect/confirmation posture, under which
OAuth scopes.

This skill is self-contained. Canonical real connectors to imitate when in
doubt: `github.com/tangram-data` — gmail/calendar/docs (Google), a
QuickBooks connector (tenant-path style).

## Prerequisites

- Pkl CLI on PATH (`pkl --version`).
- The `tangram` CLI for validation (Tangram Desktop bundles it — do not
  pip-install there): probe with
  `command -v tangram || command -v tangram-app`; only when NEITHER
  exists, `pip install tangram-app-sdk` (or `pip install ./python-sdk`
  from a tangram-app-manifest checkout). A legacy pip install exposing
  only `tangram-app` runs the same commands as `tangram-app <command>`.

## Package layout

```text
my-connector/
└── manifests/
    ├── PklProject              # schema package dep (same as tangram-app-builder)
    ├── PklProject.deps.json    # generated: `pkl project resolve`
    ├── app.pkl                 # appType = "Connector"
    ├── secrets.pkl             # workspace-entered secrets (optional)
    └── api/
        ├── spec.pkl            # endpoint + auth + oauth
        ├── resources.pkl       # typed actions over vendor operationIds
        └── open_api.yml        # the vendor-API subset you model
```

`manifests/PklProject` is identical to the app-builder one (dependency on
`package://pkg.pkl-lang.org/github.com/tangram-data/tangram-app-manifest/tangram-app-manifest@1.1.0`,
then `pkl project resolve` inside `manifests/`).

## app.pkl

```pkl
manifestSpecVersion = "v1"
group = "com.google"          // the VENDOR's reversed domain
name = "gmail"
version = "0.1.0"
appType = "Connector"
category = "communication"
description = "Gmail connector: search, read, draft, and send email via the Gmail API."
tags = List("google", "gmail", "email", "oauth")
```

## api/spec.pkl — endpoint, auth, OAuth

```pkl
import "@tangram-app-manifest/connector.pkl" as connector
import "@tangram-app-manifest/oauth.pkl" as oauthTypes

endpoint = "https://gmail.googleapis.com"
endpointOverridable = false
endpointRequired = false
endpointHostAllowlist = List("gmail.googleapis.com")

apiSpecFile = "open_api.yml"

auth = new connector.ConnectorAuth {
  httpHeaders = Map(
    "Authorization",
    new connector.HeaderTemplate { template = "Bearer {{oauth.accessToken}}" }
  )
}

oauth = new oauthTypes.OAuth2AuthCode {
  authorizationUrl = "https://accounts.google.com/o/oauth2/v2/auth"
  tokenUrl = "https://oauth2.googleapis.com/token"
  revocationUrl = "https://oauth2.googleapis.com/revoke"
  scopes = List("https://www.googleapis.com/auth/gmail.readonly")
  clientIdSecret = "googleClientId"        // NAMES of publisher secrets,
  clientSecretSecret = "googleClientSecret" // never the values
  callbackPath = "/api/core/v1/connector-oauth/callback/com.google/gmail"
  tokenAuthMethod = "ClientSecretPost"     // or ClientSecretBasic
  additionalAuthorizeParams = List(
    // Google-specific: refresh tokens need offline + forced consent.
    new oauthTypes.AuthorizeParam { name = "access_type"; value = "offline" },
    new oauthTypes.AuthorizeParam { name = "prompt"; value = "consent" }
  )
  pkce = true
  refreshWindowSeconds = 600
  connectionScope = new oauthTypes.SelectableScope {
    default = "PerUser"                    // each user connects their own account
    allowedAtInstall = List("PerUser", "WorkspaceShared")
  }
}
```

- `callbackPath` convention: `/api/core/v1/connector-oauth/callback/<group>/<name>`.
- Tenant-scoped vendors (QuickBooks-style `realmId`) capture the tenant at
  callback and reference `{{oauth.tenantId}}` in paths — see
  `spec/connector.md` "Tenant capture".

## api/resources.pkl — typed actions

Same typed classes as app authoring; what matters here is the safety
posture per action:

```pkl
import "@tangram-app-manifest/resources.pkl" as resources

types: List<resources.ResourceTypeDefinition> = List(
  new resources.ResourceTypeDefinition {
    name = "Message"
    activeVersion = "v1"
    doc = "An email message in the connected Gmail mailbox."
    versions = List(new resources.ResourceTypeVersion {
      version = "v1"
      served = true
      actions = List(
        new resources.Action {
          name = "Search"
          privilege = "Read"
          effect = "Stateless"
          idempotent = true
          doc = "List or search the mailbox; `q` takes a Gmail query string."
          openApiMapping = new resources.OpenApiMapping { operationId = "listMessages" }
        },
        new resources.Action {
          name = "Send"
          privilege = "Create"
          effect = "Irreversible"          // leaves the system: cannot undo
          idempotent = false
          requiresConfirmation = true      // user must approve each send
          doc = "Send an email as the connected account."
          openApiMapping = new resources.OpenApiMapping { operationId = "sendMessage" }
        }
      )
      presetRoles = List(
        new resources.Role { name = "user"; permissions = List("*"); description = "Full use of this type" }
      )
    })
  }
)
```

Posture rules: reads are `Stateless`; anything that leaves the system
(send, post, delete-at-vendor) is `Irreversible` + `requiresConfirmation =
true`. A binding can ADD a confirmation gate but never remove an
action-level one. Request the MINIMAL OAuth scopes the declared actions
need — scopes are consent-screen-visible and audited.

Make the connector searchable: name its main list/search action `Search`
(`effect = "Stateless"`) and give the operation a `q` or `query` string
parameter (query string, path, or request body). Agents' `tangram_search_apps`
runs every such action at once to find where a document or record lives.
Map one action per `operationId` — a second action on the same operation
silently replaces the first.

## api/open_api.yml — the vendor subset

Model only what your actions bind (OpenAPI 3.x; each `openApiMapping`
`operationId` must exist). Pin the connection identity into paths — e.g.
Gmail uses `/gmail/v1/users/me/...` so no caller can address another
mailbox. Input/output schemas here become the actions' tool schemas: keep
them small and typed. Vendor host quirks are real: some products serve the
API from a different host than the product domain (Google Drive/Calendar
use `www.googleapis.com`; `drive.googleapis.com` answers HTML 404s).

Optional per-operation hints on `openApiMapping` (schema 1.1.0+, see
`spec/operations.md`): `search` (route global search to a list/query
action), `agentView` (trim vendor JSON for agents), `responseTransform =
"mime-text-parts"` (decode MIME bodies, e.g. mail). Only
`x-tangram-upstream` stays an OpenAPI extension.

Optional `knowledgeSources: knowledge.Sources` in `app.pkl` (schema 1.2.0+,
needs Tangram OS 1.2.0; see `spec/knowledge.md`) lets admins sync vendor
documents (pages, files) into Knowledge Spaces: list (`full`), read one item
completely (`reader`), optional `containers` (spaces, drives, folders) and
`incremental` change feeds. Every action named must be Read + Stateless.

## Verify loop

```sh
cd manifests && pkl project resolve && cd ..
tangram validate .          # structured findings
tangram inspect . --tools   # actions as the agent will see them
```

Live-fire against the real vendor API with a developer connection — three
lanes:

```sh
# Lane 1 — run the manifest's REAL OAuth dance (tests the oauth block
# itself: consent, scopes, PKCE, tenant capture, refresh). Register your
# own native/desktop OAuth client with the vendor first — loopback
# redirect URIs are permitted for those.
tangram connect . --oauth --client-id YOUR_ID --client-secret -
# (--no-browser prints the authorize URL instead of opening it — headless agents)

# Lane 2 — quick token paste; tests API modeling only, not the oauth block.
gcloud auth print-access-token | tangram connect . --token -

# Lane 3 — API-key connectors: values for {{secrets.*}} / {{settings.*}}
# (NAME=- reads one value from stdin, keeping it out of shell history).
printf '%s' "$KEY" | tangram connect . --secret apiKey=- --setting projectId=42

printf '{}' | tangram call . \
  'com.google/gmail#Message.List@listMessages' --connected --input-json -
```

`--connected` renders the manifest's auth header templates with the stored
token and executes directly against `endpoint` — enforcing https, the
`endpointHostAllowlist` (overrides included), and the same read-only
default policy (mutating actions refuse without explicit grants; a wise
default when the target is a real account). OAuth-lane tokens refresh
automatically inside the manifest's `refreshWindowSeconds`;
`connect --tenant` supplies `{{oauth.tenantId}}` in the token lane, the
oauth lane captures it from the callback per the manifest's `tenant` rule.
`x-tangram-upstream.path` (path rewrite, `{param}` placeholders, pinned
`?name={{...}}` query) and form-only request bodies behave as in Tangram OS.
Templates support references, `~` joins, string literals and `| b64encode`
(e.g. Basic auth from two secrets); anything else is refused locally.

HONEST LIMITS: publisher credentials and multi-user connections are
platform-only, and the local dance runs under YOUR OAuth client — vendor
verification status and consent screens may differ from the published
connector's. Full e2e = install on a Tangram OS workspace, connect an
account, invoke through the gateway. The native `tangram` CLI
(`tangram app manifest validate .`) is the publishing conformance
authority when available.

## Gotchas

- **Always use the typed classes.** In untyped `Dynamic` blocks, `default`
  is a built-in Pkl property and SILENTLY DROPS from rendered JSON — the
  `connectionScope.default` field vanishes without error.
- `clientIdSecret`/`clientSecretSecret` are secret KEY NAMES resolved by
  the platform, never credential values in the manifest.
- Refresh-token issuance is vendor-quirky (Google needs
  `access_type=offline` + `prompt=consent`); check the vendor's docs.
- `secrets.pkl` (workspace-entered secrets) is
  `import "@tangram-app-manifest/manifest.pkl" as m` +
  `secrets: List<m.ConfigField> = List(...)`; omit the file when OAuth
  covers everything.
- Sandboxed UI components (`ui/`) are an advanced, optional layer (see the
  gmail connector); adding them pulls in UI deployment requirements —
  ship the manifest-only connector first.
- Components of one App Hub app can share code/CSS from `manifests/ui/shared/`
  (`import "../../shared/kit.css"` from `ui/components/<name>/`).
