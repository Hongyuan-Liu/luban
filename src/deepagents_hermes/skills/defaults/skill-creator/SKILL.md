---
name: skill-creator
description: Author, structure, and maintain clean reusable Hermes skills with valid YAML frontmatter and supporting files.
---

# Skill Creator

Use this skill when turning a recurring multi-step workflow or domain procedure into a reusable Hermes skill under `$HERMES_HOME/skills/<name>/`.

## Authoring Rules

1. **Choose a clear kebab-case name** matching `^[a-z0-9][a-z0-9-]{0,63}$` (for example, `release-checklist` or `log-triage`).
2. **Start `SKILL.md` with valid YAML frontmatter**:
   - `name`: must match the directory name (max 64 characters).
   - `description`: concise one-line summary of when to use the skill (max 1024 characters).
3. **Write actionable, deterministic instructions**:
   - State prerequisites, exact verification commands, and failure-handling steps.
   - Keep `SKILL.md` focused and readable; move lengthy checklists, templates, or helper scripts into supporting subdirectories.
4. **Use only allowed supporting subdirectories**:
   - `references/` for reference guides and checklists
   - `templates/` for starter files and boilerplate
   - `scripts/` for deterministic helper scripts
   - `assets/` for static data files
5. **Respect security hygiene**:
   - Never embed API keys, tokens, private keys, or credentials.
   - Never include piped remote execution or covert instruction patterns.

## Lifecycle

- Create new skills with `skill_manage(action="create", ...)`.
- Refine an existing skill in place with `patch` or `edit`, and attach helper files with `write_file`.
- After creation, invoke the skill immediately in the current session with `/<skill-name>`, or start a `/new` session to load it into the system prompt index.
