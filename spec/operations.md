# Operation hints

**Module:** `operations.pkl` · **Since:** `tangram-app-manifest@1.1.0` · **Declared on:** `resources.OpenApiMapping`

Operation hints are optional, typed facts about one API operation that its OpenAPI document cannot say:
the unit of a number, how to read the current state before changing it, how app search queries it, what
an agent needs from its answer. They sit on the operation's `OpenApiMapping`, because one action can bind
several operations with different contracts.

```pkl
import "@tangram-app-manifest/resources.pkl" as r

new r.Action {
  name = "Configure"; effect = "Reversible"; idempotent = true; doc = "Resize a cluster"
  openApiMapping {
    operationId = "configureCluster"
    inputUnits { new { input = r.bodyField("compute.memoryMi"); unit = "MiB" } }
    readCurrent {
      operationId = "getCluster"
      values = r.responseField("spec")
      revision { readFrom = r.responseField("revision"); sendAs = r.bodyField("expectedRevision") }
    }
  }
}
```

| Field | Type | Says |
|---|---|---|
| `inputUnits` | `Listing<InputUnit>?` | The unit of each numeric input |
| `readCurrent` | `ReadCurrent?` | How to read the current state of what this operation changes |
| `search` | `Search?` | How app search queries this operation and finds hits in its answer |
| `agentView` | `AgentView?` | What the agent sees of the answer |
| `responseTransform` | `ResponseTransform?` | A built-in rewrite of the answer, for every caller |

## Pointing at a request or response

Every hint that points into an operation's request or answer uses the typed locations from
[Resources & Actions](resources.md#name-extractors), built with short helpers:

| Helper | Location |
|---|---|
| `r.pathParam("id")` | URL path parameter |
| `r.queryParam("q")` | query-string parameter |
| `r.headerParam("If-Match")` | request header (MUST be declared `in: header` on the operation) |
| `r.bodyField("compute.memoryMi")` | request body field |
| `r.responseField("spec")` | field of the answer |
| `r.responseHeader("ETag")` | header of the answer |

Paths are dotted, with inline array indices (`items[0].name`). The schema only accepts locations that make
sense where they're used: an input unit can't point into the answer, a revision can't be read from the request.

## `inputUnits`

```pkl
inputUnits {
  new { input = r.bodyField("compute.memoryMi"); unit = "MiB" }
  new { input = r.headerParam("X-Request-Timeout"); unit = "seconds" }
}
```

`unit` is one of `bytes`, `KiB`, `MiB`, `GiB`, `millicores`, `cores`, `seconds`, `minutes`, `percent`.
The input MUST be numeric (`integer` or `number`). People and agents can then write quantities such as
`32Gi` against a MiB input (sent as `32768`), and values show in their unit.

## `readCurrent`

How to read the current state of what this operation changes. Not allowed on a Stateless action.

| Field | Type | Meaning |
|---|---|---|
| `operationId` | `String` | The read to call. MUST be a Stateless operation of the same resource type that takes this operation's path parameters. |
| `values` | `ResponseField` | Where the current values of this operation's body inputs sit in the read's answer: body field `a.b` is read at `<values>.a.b`; `r.responseField("")` means the whole answer. |
| `revision` | `Revision?` | Optional version stamp, see below. |

### Revision

A version stamp read with the current state and sent back with the change, so the app can refuse the change
when someone else changed the resource in between (it answers `409` or `412`).

```pkl
revision { readFrom = r.responseField("revision"); sendAs = r.bodyField("expectedRevision") }  // in the body
revision { readFrom = r.responseHeader("ETag");    sendAs = r.headerParam("If-Match") }       // standard HTTP
revision { readFrom = r.responseField("etag");     sendAs = r.headerParam("If-Match") }       // etag in the body, sent as a header
```

`readFrom` is a `ResponseField` or `ResponseHeader`; `sendAs` is a `BodyField`, `HeaderParam` or `QueryParam`
and MUST be a string input. The value is sent back exactly as read.

### What each level unlocks

| Declared | The platform can |
|---|---|
| nothing | run the operation with fixed values only |
| `readCurrent` | show current → new; test the current state in conditions (`current.<path>`, the read's whole answer, typed from its response schema); apply absolute limits |
| + `revision` | change values relative to what was read ("+50%"); fill required inputs from current values safely |

The read's `200` response MUST have a typed schema; its fields are what conditions can test.

## `search`

How app search uses this operation. Only on Stateless actions; declaring it makes the operation searchable.

| Field | Type | Meaning |
|---|---|---|
| `query` | `QueryParam \| BodyField` (optional) | The string input that takes the query. Default: the `query` or `q` input. |
| `template` | `String?` | The query in the app's own syntax. `{query}` is replaced by the words, escaped; every other character, braces included, is kept. |
| `escape` | `"quotes"` (default) \| `"sosl"` | `quotes` backslashes `'` and `\`; `sosl` backslashes every SOSL reserved character. |
| `minQueryChars` | `Int?` | Shorter searches skip this app. |
| `hits` | `SearchHits?` | Where hits are in the answer. Absent: generic rules. |
| `openWith` | `Mapping<String, String>` | A hit's kind → the `Resource.Action` that reads its content, e.g. `["page"] = "Block.List"`. |

`SearchHits`: `items` (a `ResponseField`; absent = the answer is the list), then `id`, `title`, `url`,
`modified` and `type`, each a list of dotted paths inside one hit, tried in order (first present wins).
An empty list falls back to the generic rules.

```pkl
search {
  template = "FIND {{query}} IN ALL FIELDS RETURNING Account(Id, Name) LIMIT 25"
  escape = "sosl"
  hits { items = r.responseField("searchRecords"); id { "Id" }; title { "Name"; "Subject" } }
}
```

## `agentView`

What the agent sees of the answer; the UI and other callers get the full answer. It belongs in the manifest
because only the app's author knows which parts of the answer are noise, and connectors have no backend to
trim it.

| Field | Meaning |
|---|---|
| `dropKeys` | Keys removed at any depth |
| `textKeys` + `textField` | Arrays under these keys whose items all carry `textField` become one string (rich text → plain text) |
| `dropEmpty` | Remove nulls and empty arrays/objects |
| `keepNamesUnder` | Objects under these keys are keyed by user-chosen names, which are never dropped |
| `document` | How the answer reads as a document (e.g. for knowledge): `items` (a `ResponseField`), `text` (dotted path; `{type}` = the part's `type`), `prefix` by part type, `modified` |

Share one view across operations with a `local` value and amend it where needed:

```pkl
local view = new ops.AgentView { dropKeys { "annotations"; "icon" }; dropEmpty = true }
agentView = (view) { dropKeys { "parent" } }
```

## `responseTransform`

A built-in rewrite of the answer, applied for **every** caller (UI, knowledge, agents). Connector apps only
(the platform rejects it elsewhere): an app with its own backend returns readable data itself.

| Value | Does |
|---|---|
| `mime-text-parts` | Adds `decoded.text` and `decoded.html` to an email in MIME form (e.g. Gmail), decoded from base64url (up to 64K characters each), keeping the original |

## Checks at registration

A hint that does not match its operation fails the install with a clear error; it is never silently ignored.

- Every location exists on its operation; header parameters are declared `in: header`; unit inputs are numeric.
- `readCurrent.operationId` names a Stateless operation of the same resource type taking this operation's path parameters; `values` exists in its typed `200` schema; `revision.sendAs` is a string input.
- `search.query` is a string input; every `openWith` target is a declared action.
- `search.hits.items` and `agentView.document.items` exist in the operation's `200` response schema. When that response has no typed schema they can't be checked, and the platform warns instead.
- `responseTransform` appears only in Connector apps.

## Replaces

These hints replace undocumented OpenAPI extensions. Platforms SHOULD keep reading the extensions for one
release, the typed hint winning when both are present.

| Extension | Hint |
|---|---|
| `x-tangram-unit` | `inputUnits` |
| `x-tangram-current`, `x-tangram-expected-revision` | `readCurrent` |
| `x-tangram-facts` | none: conditions read `current.<path>` from the read's typed answer |
| `x-tangram-search` | `search` |
| `x-tangram-agent-view` | `agentView` |
| `x-tangram-response-adapter` | `responseTransform` |
