# Tangram App Manifest Specification

**Spec revision:** 1.1 · **Manifest spec version:** `v1` · **Schema package:** `tangram-app-manifest@1.1.0`

The Tangram App Manifest is an open specification for describing applications that run on a Tangram OS platform — what an application *is* (identity and metadata), what it *exposes* (resources, actions, APIs, UI components, agent tools), what it *needs* (configuration, secrets, infrastructure), and how it is *deployed* (containers, source builds, Helm charts).

A manifest is a declarative package. It contains no imperative install logic: the platform reads the manifest and derives registration, authorization, deployment, and UI behavior from it. This is the same relationship the [Model Context Protocol](https://modelcontextprotocol.io) has to its TypeScript schema — the published schema package is the single source of truth, and this document is its normative prose companion.

## Specification pages

| Page | Contents |
|---|---|
| [Overview](overview.md) | Design principles, terminology, conformance, notation |
| [Package Layout](package.md) | The manifest package structure and evaluation model |
| [Application](application.md) | Identity and metadata (`app.pkl`), settings and secrets |
| [Resources & Actions](resources.md) | The resource model: types, actions, privileges, effects, roles |
| [App APIs](api.md) | API backend binding and the OpenAPI contract |
| [Operation hints](operations.md) | Units, reading current state, search, agent view, response transforms (since 1.1.0) |
| [Connectors](connector.md) | Upstream endpoints, request authentication, OAuth 2.0 |
| [Agents](agent.md) | Agent identity, tool declarations, bindings, skills |
| [UI](ui.md) | Published UI components, surfaces, and UI deployment modes |
| [Notifications](notifications.md) | Notification types an app declares; headlines; platform-sent types |
| [Knowledge sources](knowledge.md) | Collections an app offers for syncing into Knowledge Spaces (since 1.1.0) |
| [Deployment](deployment.md) | Components, source artifacts, Helm, infrastructure claims, observability, integrations |
| [Versioning](versioning.md) | Schema versioning and compatibility policy |

## Schema

The canonical, machine-readable schema is the published [Pkl](https://pkl-lang.org) package:

```
package://pkg.pkl-lang.org/github.com/tangram-data/tangram-app-manifest/tangram-app-manifest@1.1.0
```

Manifests are authored in Pkl and evaluated by the platform to a JSON projection. Where this prose and the published schema disagree, the schema wins.

## Tooling

The [Tangram CLI](../TANGRAM_CLI.md) is the reference authoring tool for this specification. It scaffolds a conforming package (`tangram app manifest init`), validates one locally with the same validator the platform runs at registration (`tangram app manifest validate`), and previews an app's UI and Python backend without a platform (`tangram app dev`). The [Package Layout](package.md#authoring-workflow-non-normative) page walks through the workflow. The CLI is a convenience, not a requirement — any package that satisfies this specification is a valid manifest however it was produced.
