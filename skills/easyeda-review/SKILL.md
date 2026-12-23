---
name: easyeda-review
description: Run an EasyEDA project review from a user-supplied project path using the eda_workflow MCP tools, per-project binding, snapshot evidence, semantic queries, findings, and user-directed report delivery.
---

# EasyEDA project review

Use this skill when the user asks to inspect a 嘉立创/EasyEDA project, collect a snapshot, analyze connections, record findings, or deliver review reports. Read only the reference needed for the current phase.

## Project selection

Extract the project folder or `.eprj3` path from the user's natural-language request. Resolve a folder to its unique `.eprj3` file. If there is no unique project file, ask for a more specific path. Never reuse another project's session, UUID, data directory, or configuration.

Create a project-specific TOML from `assets/project-config.toml.template` outside the repository's shared `settings.toml`, replacing every placeholder with absolute paths. Keep workflow data under the project workflow directory. Read [references/project-binding.md](references/project-binding.md) for the binding sequence.

## MCP workflow

Pass the same absolute `config_path` on every MCP call. Run `doctor`, then `list_sessions`. Reuse a session only when `matches_project=true`, otherwise call `open_project` and retain its returned `sessionId`. Call `get_project_info` and verify the returned project path, name, UUID, and page catalog. Write the verified UUID into the project-specific TOML, then call `get_project_info` again.

Call `probe_project` before `capture_schematic`. A `partial` probe or capture requires reviewing its errors and missing pages. Do not treat partial data as complete. Use the resulting `snapshot_id` with semantic query tools. Read [references/review-workflow.md](references/review-workflow.md) for connection evidence and finding rules.

## Findings and delivery

Use `query_component`, `query_pin`, `query_net`, `query_geometry`, and `query_rules` to gather evidence. The semantic layer supplies deterministic connection states, mapping issues, and `source_refs`; preserve `unknown` and conflict states. Do not invent observations or submit a test finding as an engineering conclusion. Use `record_finding` only for an actual agent analysis grounded in the selected snapshot.

Use `list_snapshots`, `get_snapshot_info`, and `list_findings` to inspect existing work. Use `export_review_report` and `export_excel_report` for the selected snapshot. The final delivery folder must be supplied by the user. Copy and verify the selected report files there only after the user chooses the folder.

The two-layer snapshot contract is:

- `data/evidence/<snapshot_id>.json` stores official raw API responses and collection metadata.
- `data/analysis/<snapshot_id>.json` stores deterministic semantic records and source references used by MCP queries.

Do not read or expose raw evidence as an alternative to the semantic query workflow unless the user explicitly requests an evidence audit.
