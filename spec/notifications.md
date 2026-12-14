# Notifications

**Module:** `notifications.pkl` · **Since:** `tangram-app-manifest@1.1.0` · **File:** `notifications/notifications.pkl` (optional)

An app declares the kinds of notification it sends, its **notification types**. The platform delivers them, and
people decide how they get each type, much like per-app notification settings on a phone.

- Every notification lands in the person's Tangram **inbox**.
- The platform may also send it to the person's **direct channels** (email, Slack, and others the platform adds
  later). Apps never pick channels; they declare how interruptive a type is.
- Workspace admins set defaults per type. Each person can turn a type off or change where it goes.

## Declaring types

```pkl
amends "@tangram-app-manifest/notifications.pkl"

types {
  new NotificationType {
    id = "session-stopped"
    title = "Notebook session stopped"
    description = "Your session stopped after being idle"
    group { id = "sessions"; label = "Sessions" }
    interruptionLevel = "passive"
    headline {
      text = "Your session for {resource} stopped after {minutes} minutes idle"
      params { ["minutes"] { description = "Idle minutes before the stop"; example = "15" } }
    }
  }
}
```

| Field | Meaning |
| --- | --- |
| `id` | Stable id (`[a-z][a-z0-9-]{1,62}`). Never reuse an id for a different purpose: people's choices follow the id. |
| `title` | Shown in settings and on each notification as the reason it was sent. |
| `description` | One line under the title in settings. |
| `group` | Settings section. `id` stays stable when `label` is renamed or translated. |
| `kind` | `info` (tells someone something) or `decision` (asks someone to decide; stays open until the app resolves it). |
| `interruptionLevel` | `passive`: inbox only by default. `active` (default): inbox plus the person's default direct channel. Email waits 10 minutes and is sent only if the inbox item is still unread; reading it first cancels the email. `urgent`: inbox plus direct channel right away, once a workspace admin approves it. |
| `defaultOn` | The preference people start with. Decisions still reach the inbox when turned off. |
| `headline` | The notification's headline (see below). |
| `trigger` | Who sends it. Leave unset when the app's backend sends it. |

## Headlines

The headline is a template, not free text, so wording stays consistent and admins can preview it.

- `{actor}` is the person who caused the event, or the app's name when there is none.
- `{resource}` is the title of the resource the notification is about.
- Any other `{name}` must be declared in `params`, each with a description and an example value (used for previews
  and test notifications). `actor` and `resource` can't be declared as params.
- Substitution is literal: there is no other syntax.
- `fallback` is used when a notification has no resource. It can't contain `{resource}`.

Each send also carries an optional short plain-text preview.

## Platform-sent types

Some events are observed by the platform itself and sent for every app. Their types carry a `trigger`:

```pkl
new NotificationType {
  id = "access-notebook"
  title = "Notebook shared with you"
  group { id = "sharing"; label = "Sharing" }
  headline { text = "{actor} shared {resource} with you" }
  trigger = new AccessGranted { resourceType = "Notebook" }
}

new NotificationType {
  id = "access-removed-notebook"
  title = "Removed from a notebook"
  group { id = "sharing"; label = "Sharing" }
  interruptionLevel = "passive"
  headline { text = "{actor} removed your access to {resource}" }
  trigger = new AccessRevoked { resourceType = "Notebook" }
}
```

| Trigger | Sent when | Rules |
| --- | --- | --- |
| `AccessGranted` | Someone is given a role on a resource of `resourceType`. | `id` must be `access-<resourceType in lowercase>`. `kind` must be `info`. No params. Links open the resource through the UI spec's `resourceTypeUri`. |
| `AccessRevoked` | Someone's role on a resource of `resourceType` is removed and they have no other access to it. Not sent for a role change, or when the resource itself is deleted. | `id` must be `access-removed-<resourceType in lowercase>`. `kind` must be `info`. No params. `{resource}` is the resource's name; there is no link, because the person can't open it any more. |

The platform provides an `access-<type>` and an `access-removed-<type>` type for every resource type with preset
roles even when the app declares nothing (`access-removed-<type>` is inbox only by default); declaring one only
changes the wording, group, interruption level and default. Apps can't send these types
themselves. New trigger kinds may be added in later versions; a platform that doesn't know a trigger kind skips that
type rather than rejecting the app.

## Limits and rules

| Item | Rule |
| --- | --- |
| Types per app | At most 50, ids unique |
| `id` | `[a-z][a-z0-9-]{1,62}` (2–63 characters). `access-` ids are reserved for types with an `AccessGranted` or `AccessRevoked` trigger |
| `title` | 1–80 characters |
| `description` | Up to 200 characters |
| `group.id` / `group.label` | id like a type id; label 1–40 characters |
| `headline.text` / `headline.fallback` | 1–160 characters each; `fallback` can't use `{resource}` |
| Params per headline | At most 10. Names `[a-z][a-zA-Z0-9]{0,31}`, not `actor` or `resource` |
| Param `description` / `example` | 1–120 / 1–80 characters |
| Placeholders | `text`: `{actor}`, `{resource}` and declared params. `fallback`: `{actor}` and declared params |

## Compatibility

`notifications/notifications.pkl` is a separate optional file, so platforms that predate it ignore it. Apps that
declare it must depend on `tangram-app-manifest` 1.1.0 or later; `AccessRevoked` needs 1.2.0 or later. A platform
that predates `AccessRevoked` skips those types and sends no removal notices.
