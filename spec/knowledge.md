# Knowledge sources

**Module:** `knowledge.pkl` · **Since:** `tangram-app-manifest@1.1.0` (needs Tangram OS 1.1.0) · **Declared in:** `app.pkl` (optional, any app type)

A knowledge source is a collection of documents an app can offer to Knowledge Spaces: Confluence pages,
Drive files, notes in a backend app. Workspace admins choose which sources are copied into which Spaces, and
Tangram keeps the copies in step. The copies follow the Space's permissions, not the app's.

A source says, using actions the app already declares:

- how to **list** every item, page by page (`full`);
- how to **read** one item's complete content (reader);
- optionally, which **containers** items live in (spaces, drives, folders), so admins can route each one to a Space;
- optionally, what **changed** since the last run (`incremental`), so Tangram doesn't relist everything.

Tangram only calls the app's own actions, through the same permission and audit path agents use.

## Declaring a source

```pkl
import "@tangram-app-manifest/knowledge.pkl" as k
import "@tangram-app-manifest/resources.pkl" as r

knowledgeSources: k.Sources = new {
  ["pages"] {
    doc = "Pages"
    full { action = "Page.List"; items = r.responseField("results"); id = "id"; title = "title"
           pages { readFrom = "next_cursor"; sendAs = "parameters.cursor" } }
    reader { action = "Page.Get"; id = "parameters.id"; format = "markdown"; content = "markdown" }
  }
}
```

Three kinds of value appear throughout:

- **Actions** are `Resource.Action`, e.g. `Page.List`. Each must be declared in `api/resources.pkl`, with
  effect `Stateless` and privilege `Read`.
- **Paths** point into an answer, dotted: `version.createdAt`, `parents[0]`. `items` uses `r.responseField(...)`;
  `r.responseField("")` means the whole answer.
- **Arguments** name an action's inputs the way callers send them: `parameters.cursor`,
  `requestBody.start_cursor`. `arguments` holds fixed inputs sent with every call.

## Classes

### `Source`

| Field | Type | Meaning |
|---|---|---|
| `doc` | `String` | Shown to the admin. |
| `full` | `Scan` | Required. Lists every item. |
| reader | `Reader` | Required. Reads one item completely. |
| `incremental` | `Changes?` | What changed since a stored checkpoint. |
| `containers` | `Mapping<String, ContainerList>` | Container listings, by container kind. Empty: one root, "everything this connection can see". |
| `complete` | `Boolean` = `true` | `false`: a finished full scan doesn't prove an item is gone, so nothing is deleted for being absent. |

### `Scan` (the `full` listing)

| Field | Type | Meaning |
|---|---|---|
| `action`, `arguments` | | The listing call. |
| `items` | `ResponseField` | The list of items in the answer. |
| `id` | path | Required. The item's id. |
| `title`, `url`, `modified` | path? | Shown in Knowledge; `modified` lets unchanged items be skipped. |
| `urlBase` | path? | A path in the listing answer (not in the item) whose value is put in front of relative `url`s, e.g. Confluence `_links.base` (`https://<site>.atlassian.net/wiki`). Absolute `url`s are kept as they are; a relative `url` with no base is left out (so in change events and lookups, which have no listing answer). Needs `url`. |
| `type` | path? | Picks a reader in `reader.byType`. |
| `containerOf` | `Listing<Ref>` | Which containers the item is in. This decides routing. |
| `scopes` | `Mapping<String, Scope>` | Container kind → how to list just that container. Scopes only narrow a listing. |
| `skipWhen` | `Mapping<String, Listing<String>>` | Item path → values that make it ineligible (trashed, shortcuts). Also applied to change events. Skipped items show as skipped, with the reason. |
| `incompleteWhen` | path? | Response path that, when true, marks this listing incomplete. |
| `pages` | `Pages?` | Continuation within one run. |

### `Ref`, `Scope`

`Ref { path; kinds }`: the id at `path` is looked up among containers of these kinds. Ids found under none
of them are unknown, and the item is held back until they are known.

`Scope { argument; arguments; coverage }`: to list one container, its id goes into `argument` (if set) and
replaces `{id}` in `arguments` values. `coverage` is `"subtree"` (everything under the container) or `"direct"`
(only its own children; Tangram then walks child containers itself).

### `ContainerList`

Like `Scan`, for containers: `action`, `arguments`, `items`, `id`, `title` (required), `url`, `urlBase`, `parentOf`
(its parent container, a `Listing<Ref>`), `incompleteWhen`, `scopes` (list the containers inside one container),
`pages`, `resource`. When `items` names a single object, the listing is one container (e.g. "My Drive").

`resource` (optional) names one of the app's own resource types, scoped to the workspace (`scopeType =
r.WORKSPACE_TYPE`), when each container's `id` is the id the app registers that resource under (a Notes folder is
the resource `Folder` `<workspace>/<id>`). Tangram can then give a sync's service account read access on just the
containers its rules copy from, instead of across the workspace. This applies only when:

- every rule that copies documents names a container of a kind with `resource` (no rule for the whole source, no
  default Space for unmapped documents);
- every action the source calls is `skipAuth`: the app checks each item itself and its listings answer only what
  the caller can read (Tangram checks other actions against the whole workspace before the app sees them);
- every privilege the source's actions need (including `additionalPrivileges`) is on that type or a type under it,
  and the app has a role on that type (or on a type under it) covering them, e.g. a `reader` preset role.

A role bound on a container covers what the app keeps under it: resources whose full name sits under the
container's, and anything the app's own access rules put inside it (Notes: subfolders and their notes). Otherwise
the grant is workspace-wide, as without `resource`; the admin's preview says which applied and why.

### `Changes` (the `incremental` feed)

| Field | Type | Meaning |
|---|---|---|
| `action`, `arguments` | | The change-feed call. |
| `baseline`, `baselineArguments`, `baselineField` | | An action returning a starting checkpoint, and where it is in the answer. Taken before the first full scan. |
| `items` | `ResponseField` | The list of change events. |
| `eventType` | path? | Tells event kinds apart (Drive: `changeType`). Absent: one kind, keyed `"default"` in `events`. |
| `events` | `Mapping<String, Event>` | At least one, by `eventType` value. |
| `lookup` | `Lookup?` | Fetches one item's current metadata, for tombstones and id-only events. |
| `containerLookup` | `Mapping<String, Lookup>` | The same for container events, by container kind. |
| `perContainer`, `perContainerArgument` | | Also one feed per container of this kind, whose id goes into this argument. Set both or neither. |
| `pages` | `Pages` | Continuation within one run. |
| `checkpoint` | `Pages` | The durable cursor kept between runs. |
| `expired` | `Int` = `410` | HTTP status meaning the checkpoint is no longer valid; Tangram then rescans. |

`Lookup { action; id; arguments; item }`: `id` is the argument receiving the id; `item` is the path of the
object in the answer (`""` = the whole answer), read with the `full` (or container) mappings.

`Event { id; deleted; item; container; containerWhen }`: `id` is the changed thing's id; `deleted` its tombstone
flag; `item` the changed object, read with the `full` mappings, or with a container listing's mappings when
`container` names its kind. `containerWhen` maps a container kind to item path/value pairs that make an item
that container (a Drive file that is a folder).

### `Pages`

`Pages { readFrom; sendAs; urlParam }`: `readFrom` is where the next cursor is in the answer, `sendAs` the
argument that receives it. When `readFrom` is a URL (Confluence `_links.next`), `urlParam` names the query
parameter of it to send.

### `Reader`

| Field | Type | Meaning |
|---|---|---|
| `action`, `id`, `arguments` | | The read call; `id` is the argument receiving the item id. |
| `format` | `"text" \| "markdown" \| "html" \| "file"` | How to treat the content. |
| `content` | path? | `text`/`markdown`/`html`: where the text is. Not used with `file`, which takes the raw answer and its content type. |
| `parts`, `partText` | | Content as a list of parts (blocks), and each part's text path. Set both or neither. |
| `pages` | `Pages?` | Content that spans several answers. |
| `children` | `Children?` | Parts that have parts of their own: `hasChildren` (part path that says so), `id` (the part's id, read again with this reader), `maxDepth` (1–10, default 8). |
| `byType` | `Mapping<String, Reader>` | Item type (from `full.type`) → a different reader. |

## Rules

Checked when the app is registered (and by `tangram app manifest validate`):

- Required fields are present, values have the declared types, and the constraints above hold (also for
  declarations that skip the Pkl types).
- Every action named (`full`, `containers`, `incremental` and its `baseline`, `lookup`, `containerLookup`,
  reader and every `byType` reader) exists, is `Read` + `Stateless`, and has an `openApiMapping`.
- Paths are dotted (`a.b[0].c`); only `items`/`parts` paths and `Lookup.item` may be `""`.
- Every argument name (`arguments` keys, `Scope.argument`, `Pages.sendAs`, `Lookup.id`, `Reader.id`,
  `perContainerArgument`) is an input of that action's operation: `parameters.<name>` (path, query, header or
  cookie) or `requestBody.<field>`.
- Every container kind named in `containerOf`, `scopes`, `parentOf`, `containerLookup`, `perContainer`,
  `Event.container` or `containerWhen` is declared in `containers`.
- A `text`, `markdown` or `html` reader sets `content` or `parts` (not both); a `file` reader sets neither.
  `parts` needs `partText`; `children` needs `parts`. `byType` readers follow the same rules, and need `full.type`.
- `incremental.events` is not empty; without `eventType` its only key is `"default"`.
- `perContainer` and `perContainerArgument` are set together.
- A container `resource` is a resource type the app declares, scoped to the workspace.

Tangram also promises, when it syncs:

- A read that fails, hits `maxDepth`, a page limit or a size limit fails that item. A partial document is never
  stored as complete.
- Nothing is deleted for being absent unless the full scan finished every page, no listing was incomplete, and
  the source is `complete`.
- A tombstone is a hint: with a `lookup`, Tangram checks the item first (gone or skipped → removed; still
  visible → updated). Without one, the tombstone removes the copy.
- Items whose container is unknown are held back, not sent to a default Space.
- Items in excluded areas are counted, not remembered: Tangram keeps only their id and containers, never their
  title or link.

## Example: Confluence

Spaces are containers; pages are listed per space.

```pkl
import "@tangram-app-manifest/knowledge.pkl" as k
import "@tangram-app-manifest/resources.pkl" as r

knowledgeSources: k.Sources = new { ["pages"] {
  doc = "Confluence pages"
  containers { ["space"] { action = "Space.List"; items = r.responseField("results"); id = "id"; title = "name"
                           url = "_links.webui"; urlBase = "_links.base"
                           pages { readFrom = "_links.next"; sendAs = "parameters.cursor"; urlParam = "cursor" } } }
  full { action = "Page.List"; items = r.responseField("results"); id = "id"; title = "title"
         url = "_links.webui"; urlBase = "_links.base"; modified = "version.createdAt"
         containerOf { new k.Ref { path = "spaceId"; kinds { "space" } } }
         scopes { ["space"] { argument = "parameters.space-id"; coverage = "subtree" } }
         pages { readFrom = "_links.next"; sendAs = "parameters.cursor"; urlParam = "cursor" } }
  reader { action = "Page.Get"; id = "parameters.id"; arguments { ["parameters.body-format"] = "storage" }
         format = "html"; content = "body.storage.value" }   // storage format is XHTML
} }
```

## Example: Google Drive

My Drive, shared drives and folders are containers. Google Docs are exported to Markdown, Sheets to xlsx, other
files downloaded. Shared drives get their own change feeds. Types without a complete export (Slides, Forms, …)
are skipped.

```pkl
import "@tangram-app-manifest/knowledge.pkl" as k
import "@tangram-app-manifest/resources.pkl" as r

local drives = new Mapping<String, String> {          // every Drive call: include shared drives
  ["parameters.includeItemsFromAllDrives"] = "true"; ["parameters.supportsAllDrives"] = "true"
}
local fileFields = "id,name,mimeType,parents,driveId,modifiedTime,webViewLink,trashed"
local parent = new k.Ref { path = "parents[0]"; kinds { "folder"; "drive"; "my-drive" } }

knowledgeSources: k.Sources = new { ["files"] {
  doc = "Drive files"
  containers {
    ["my-drive"] { action = "File.Get"; arguments { ["parameters.fileId"] = "root" }   // the account's My Drive root
                   items = r.responseField(""); id = "id"; title = "name" }
    ["drive"]    { action = "Drive.List"; items = r.responseField("drives"); id = "id"; title = "name"
                   pages { readFrom = "nextPageToken"; sendAs = "parameters.pageToken" } }
    ["folder"]   { action = "File.Search"
                   arguments { ...drives; ["parameters.corpora"] = "allDrives"
                               ["parameters.fields"] = "nextPageToken,incompleteSearch,files(\(fileFields))"
                               ["parameters.q"] = "mimeType = 'application/vnd.google-apps.folder' and trashed = false" }
                   items = r.responseField("files"); id = "id"; title = "name"
                   parentOf { parent }; incompleteWhen = "incompleteSearch"
                   scopes { ["drive"]    { argument = "parameters.driveId"; arguments { ["parameters.corpora"] = "drive" }; coverage = "subtree" }
                            ["my-drive"] { arguments { ["parameters.corpora"] = "user" }; coverage = "subtree" }
                            ["folder"]   { arguments { ["parameters.q"] = "'{id}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false" }
                                           coverage = "direct" } }
                   pages { readFrom = "nextPageToken"; sendAs = "parameters.pageToken" } }
  }
  full { action = "File.Search"
         arguments { ...drives; ["parameters.corpora"] = "allDrives"
                     ["parameters.fields"] = "nextPageToken,incompleteSearch,files(\(fileFields))"
                     ["parameters.q"] = "mimeType != 'application/vnd.google-apps.folder' and trashed = false" }
         items = r.responseField("files"); id = "id"; title = "name"; url = "webViewLink"
         modified = "modifiedTime"; type = "mimeType"
         containerOf { parent }
         skipWhen { ["trashed"] { "true" }
                    ["mimeType"] { "application/vnd.google-apps.shortcut"; "application/vnd.google-apps.presentation"
                                   "application/vnd.google-apps.form"; "application/vnd.google-apps.drawing"
                                   "application/vnd.google-apps.site"; "application/vnd.google-apps.map" } }
         incompleteWhen = "incompleteSearch"
         scopes {                                       // used when the allDrives listing is incomplete
           ["drive"]    { argument = "parameters.driveId"; arguments { ["parameters.corpora"] = "drive" }; coverage = "subtree" }
           ["my-drive"] { arguments { ["parameters.corpora"] = "user" }; coverage = "subtree" }
           ["folder"]   { arguments { ["parameters.q"] = "'{id}' in parents and mimeType != 'application/vnd.google-apps.folder' and trashed = false" }
                          coverage = "direct" }
         }
         pages { readFrom = "nextPageToken"; sendAs = "parameters.pageToken" } }
  incremental { action = "Change.List"
                lookup { action = "File.Get"; id = "parameters.fileId"
                         arguments { ["parameters.supportsAllDrives"] = "true"; ["parameters.fields"] = fileFields } }
                containerLookup {
                  ["drive"]  { action = "Drive.Get"; id = "parameters.driveId" }
                  ["folder"] { action = "File.Get"; id = "parameters.fileId"
                               arguments { ["parameters.supportsAllDrives"] = "true"; ["parameters.fields"] = fileFields } }
                }
                arguments { ...drives; ["parameters.includeRemoved"] = "true"; ["parameters.includeCorpusRemovals"] = "true"
                            ["parameters.fields"] = "nextPageToken,newStartPageToken,changes(changeType,removed,fileId,file(\(fileFields)),driveId,drive(id,name))" }
                baseline = "Change.StartPageToken"; baselineArguments { ["parameters.supportsAllDrives"] = "true" }
                baselineField = "startPageToken"
                perContainer = "drive"; perContainerArgument = "parameters.driveId"   // shared-drive feeds
                items = r.responseField("changes"); eventType = "changeType"
                events {
                  ["file"]  { id = "fileId";  deleted = "removed"; item = "file"
                              containerWhen { ["folder"] { ["mimeType"] = "application/vnd.google-apps.folder" } } }
                  ["drive"] { id = "driveId"; deleted = "removed"; item = "drive"; container = "drive" }
                }
                pages { readFrom = "nextPageToken"; sendAs = "parameters.pageToken" }
                checkpoint { readFrom = "newStartPageToken"; sendAs = "parameters.pageToken" } }
  reader { action = "File.Download"; id = "parameters.fileId"; format = "file"
         arguments { ["parameters.supportsAllDrives"] = "true"; ["parameters.alt"] = "media" }
         byType {
           ["application/vnd.google-apps.document"]    { action = "File.Export"; id = "parameters.fileId"; format = "file"
                                                         arguments { ["parameters.mimeType"] = "text/markdown" } }
           // xlsx, not csv: csv exports only the first sheet
           ["application/vnd.google-apps.spreadsheet"] { action = "File.Export"; id = "parameters.fileId"; format = "file"
                                                         arguments { ["parameters.mimeType"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" } }
         } }
} }
```
