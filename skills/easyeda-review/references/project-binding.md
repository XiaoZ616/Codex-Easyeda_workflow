# Per-project binding

1. Find one `.eprj3` under the user-provided folder. Do not use a path or UUID from an existing example configuration.
2. Copy `assets/project-config.toml.template` to a project-specific TOML. Set `allowed_root` to a suitable parent containing the project, `project_path` to the absolute `.eprj3`, and `data_directory` to the workflow data directory. Leave `expected_project_uuid = ''` until the project identity is returned.
3. Pass the absolute TOML path as `config_path` to `doctor`, `list_sessions`, and `open_project`. Only use a session whose reported path equals the requested project.
4. Call `get_project_info(session=...)`. Check the returned project UUID, project path, project name, and page catalog against the user's request. Ask the user to resolve an identity mismatch.
5. After identity confirmation, write the returned UUID into the project TOML. Re-run `get_project_info`, then `probe_project`, then `capture_schematic`.
6. Keep the TOML and data directory associated with this project. A later project gets a different TOML and data directory.

The existing MCP server requires `config_path` because project identity is part of every query and review validation. Do not assume an `open_project(project_path=...)` argument exists.
