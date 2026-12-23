# Review evidence and findings

Semantic query results are deterministic data derived from the fixed snapshot. `connected` requires network evidence. `unconnected` requires explicit empty-network evidence. `explicit_nc` requires the official no-connect marker. Mapping conflicts, missing collections, and unavailable API responses remain `unknown` or produce a partial status.

Use `source_refs` in query output to tie a component, pin, net, geometry item, or rule entry to the evidence collection and primitive identity. Keep the snapshot status and page status alongside any conclusion.

A finding must contain observations copied from the selected snapshot, an analysis written by the agent, a status, and pending questions when the conclusion is unresolved. The snapshot and source references are validated before the finding is saved. Design intent, specifications, and acceptance criteria require later human-provided requirements.

`data/reviews/<snapshot_id>/` stores validated finding source records. `data/reports/<snapshot_id>/review.md` and `review.xlsx` are generated from those records.
