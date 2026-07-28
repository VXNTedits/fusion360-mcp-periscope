# PERISCOPE — Features

Twelve read-only MCP tools over a live Autodesk Fusion session. All are annotated
`readOnlyHint: true, destructiveHint: false, idempotentHint: true`, so compatible
clients can auto-approve the whole surface.

The six design-data tools (tree, joints, rigid groups, constraints, timeline,
parameters) accept an optional `document` name to target any **open** Design —
including a referenced sub-design open in another tab. Session, selection, and
viewport always describe Fusion's active UI.

## Inspection tools

| Tool | Returns |
|---|---|
| `fusion_health` | Bridge reachability, Fusion/embedded-Python/add-in versions, active document, whether Fusion's main thread is responsive right now, the command blocking it if not, round-trip latency, and configuration diagnostics. **Never raises** — it is the diagnostic of last resort, and it answers even when everything else can't. |
| `get_session_info` | Open documents (name, modified/saved, is-a-Design), active workspace, design type (parametric/direct), unit settings, timeline size and marker. |
| `get_assembly_tree` | Occurrence hierarchy as the Browser shows it: names, paths, component references, **both** grounded flags (`is_grounded` = the padlock, `is_ground_to_parent` = fixed relative to parent), visibility, entity tokens. `detail="identity"` (default) is cheap; `detail="counts"` adds per-occurrence joint/group/body counts. Depth-limitable; large trees return bounded partials with explicit warnings. |
| `get_joints` | Joints, as-built joints, joint origins: motion type, connected occurrences, geometry summary, offsets/angles with expressions and units, limits, suppression, health with Fusion's own error text. Pre-filtered `unhealthy` list. |
| `get_rigid_groups` | Members per group, plus two computed over-constraint tells: `shared_members` (occurrences in more than one group) and `contains_grounded` (a grounded member pins the whole group). |
| `get_constraints` | Assembly constraints: browser name, health + Fusion's error text, suppression, timeline position, per-relationship offsets with expressions. An honest `coverage` block states what the API can and cannot expose (see below). |
| `get_timeline` | Ordered items with health, error/warning text, suppressed and rolled-back state, groups, and the created entity with its token. Pre-filtered `unhealthy`, `suppressed`, `rolled_back`. |
| `get_parameters` | User and model parameters: name, expression, value, unit, display string, the creating feature **with its token**, and `dimension_attachment` — the sketch dimension driving the parameter and the entities it constrains. Explicitly labeled as *nominal inputs*, not evaluated geometry. |
| `get_selection` | What the user has selected right now: entity types, names, tokens, owning occurrence and body, geometry type, picked point. Turns "this face" into something addressable. |
| `capture_viewport` | PNG of the active viewport as MCP image content. Camera untouched — it photographs what the user sees. Native size capped at 1600 px on the long edge. |

## Measurement tools

| Tool | Returns |
|---|---|
| `measure` | Token-addressed measurement via Fusion's own `MeasureManager`: `minimum_distance` between two entities, `angle` (two entities or three points), `center_distance` between circular/arc edges. Results carry raw internal units (cm/rad), formatted display units, closest points, and a classification. |
| `get_geometry_context` | Evaluated geometry: root-design precise B-Rep bounds (post-feature truth, not nominal), and for up to 32 entity tokens — occurrence transforms with decomposed axes, component/body bounds, construction-plane definitions (offset value + reference entity). |

Every numeric answer is classified:

- **`fusion_measured`** — returned by `MeasureManager`.
- **`fusion_reported`** — a direct property (bounds, transform, plane definition).
- **`derived_from_fusion_geometry`** — arithmetic over reported geometry, with the formula stated.

Entity tokens compose across tools: rigid-group members, timeline entities,
selection, and parameter dimension attachments all yield tokens `measure` and
`get_geometry_context` accept.

## Honesty machinery

The consumer is an AI, so error text and coverage metadata are part of the product:

- **Empty ≠ blind.** `get_constraints` returns `coverage.supported: true` with an empty list when a design genuinely has none, and `supported: false` with a reason when the API could not be read. These are never conflated.
- **Read ≠ inferred.** Where Fusion doesn't expose a fact (e.g. the UI's Align/Center/Tangent labels), any guess is a separate field marked `"inferred": true` with its basis.
- **Broken entities stay visible.** An entity that fails to serialize becomes an inline error node carrying the failure — never a silently dropped item, never an empty-looking node impersonating a real one.
- **Bounded, labeled truncation.** Caps on occurrences, timeline items, and parameters always emit an explicit `truncated` message.
- **Typed errors with fixes.** `bridge_unreachable`, `fusion_busy`, `no_document`, `auth_failed`, `not_found`, `unsupported` — each with a human-actionable fix string (e.g. the exact Shift+S steps).

## Security posture

- Binds `127.0.0.1` only; refuses to start on any other host.
- Per-install bearer token (`secrets.token_urlsafe(32)`), required on every endpoint including health, compared with `hmac.compare_digest`, failing closed.
- Rejects any request carrying a browser `Origin` and any non-loopback `Host` (DNS-rebinding defence).
- No write surface exists to gate: non-GET methods return 405.
- Design data and screenshots leave the machine only as tool results into your own AI conversation.
