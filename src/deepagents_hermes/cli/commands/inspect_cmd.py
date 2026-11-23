"""Inspection CLI subcommands for tools, skills, and archived sessions."""

from __future__ import annotations

from pathlib import Path

import click

from deepagents_hermes.agent import BUILTIN_SKILLS_DIR
from deepagents_hermes.cli.commands import get_cli_context
from deepagents_hermes.config import HermesConfig, HermesPaths, load_config
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import ArchivedMessage, ArchivedSession, SessionArchive
from deepagents_hermes.tools import build_default_registry


def _discover_skills(config: HermesConfig, paths: HermesPaths) -> list[dict[str, str]]:
    """Collect enabled skills across built-in, extra, and user profile directories."""
    disabled = set(config.skills.disabled)
    by_name: dict[str, dict[str, str]] = {}
    sources: list[tuple[str, Path]] = [("builtin", BUILTIN_SKILLS_DIR)]
    for raw_dir in config.skills.extra_dirs:
        sources.append(("extra", Path(raw_dir).expanduser()))
    sources.append(("user", paths.skills_dir))

    for source_label, directory in sources:
        if not directory.is_dir():
            continue
        for item in SkillManager(directory).list_skills():
            if item["name"] not in disabled:
                by_name[item["name"]] = {**item, "source": source_label}

    return [by_name[name] for name in sorted(by_name)]


def _read_skill_content(config: HermesConfig, paths: HermesPaths, name: str) -> str | None:
    """Read `SKILL.md` for `name` using user > extra > built-in precedence."""
    dirs: list[Path] = [paths.skills_dir]
    dirs.extend(Path(raw).expanduser() for raw in reversed(config.skills.extra_dirs))
    dirs.append(BUILTIN_SKILLS_DIR)
    for directory in dirs:
        if not directory.is_dir():
            continue
        content = SkillManager(directory).read_skill(name)
        if content is not None:
            return content
    return None


@click.group("tools")
def tools_group() -> None:
    """Inspect available Hermes tools and toolsets."""


@tools_group.command("list")
@click.pass_context
def tools_list(ctx: click.Context) -> None:
    """List registered tools with toolset and active status."""
    paths = get_cli_context(ctx).paths
    config = load_config(paths)
    catalog = build_default_registry().describe_catalog(config)
    for entry in catalog:
        if entry["enabled"]:
            status = "enabled"
        elif entry["available"]:
            status = "disabled"
        else:
            status = "unavailable"
        click.echo(f"{entry['name']} [{entry['toolset']}] ({status}) - {entry['description']}")


@click.group("skills")
def skills_group() -> None:
    """Inspect built-in and profile skills."""


@skills_group.command("list")
@click.pass_context
def skills_list(ctx: click.Context) -> None:
    """List all enabled skills from built-in defaults, extra dirs, and the profile."""
    paths = get_cli_context(ctx).paths
    config = load_config(paths)
    items = _discover_skills(config, paths)
    if not items:
        click.echo("No skills found.")
        return
    for item in items:
        click.echo(f"{item['name']} ({item['source']}) - {item['description']}")


@skills_group.command("show")
@click.argument("name")
@click.pass_context
def skills_show(ctx: click.Context, name: str) -> None:
    """Display the `SKILL.md` definition for a skill."""
    paths = get_cli_context(ctx).paths
    config = load_config(paths)
    content = _read_skill_content(config, paths, name)
    if content is None:
        raise click.ClickException(f"Skill {name!r} not found.")
    click.echo(content.rstrip())


@click.group("sessions")
def sessions_group() -> None:
    """Browse, search, and inspect archived conversation sessions."""


@sessions_group.command("list")
@click.option("--limit", default=20, show_default=True, type=int, help="Max sessions to display.")
@click.option("--no-cron", is_flag=True, default=False, help="Exclude cron sessions.")
@click.pass_context
def sessions_list(ctx: click.Context, limit: int, no_cron: bool) -> None:
    """List recent archived sessions."""
    paths = get_cli_context(ctx).paths
    archive = SessionArchive(paths.archive_db)
    try:
        sessions = archive.browse_sessions(limit=limit, include_cron=not no_cron)
    finally:
        archive.close()

    if not sessions:
        click.echo("No archived sessions found.")
        return
    for sess in sessions:
        title = f" | {sess.title}" if sess.title else ""
        click.echo(
            f"{sess.session_id} [{sess.source}] model={sess.model or '-'} "
            f"msgs={sess.message_count} started={sess.started_at}{title}"
        )


@sessions_group.command("search")
@click.argument("query")
@click.option("--limit", default=10, show_default=True, type=int, help="Max search hits.")
@click.pass_context
def sessions_search(ctx: click.Context, query: str, limit: int) -> None:
    """Full-text search across archived session transcripts."""
    paths = get_cli_context(ctx).paths
    archive = SessionArchive(paths.archive_db)
    try:
        hits = archive.search_discover(query, limit=limit)
    finally:
        archive.close()

    if not hits:
        click.echo("No matching sessions found.")
        return
    for hit in hits:
        snippet = ""
        if hit.anchor_messages:
            first_content = hit.anchor_messages[0].content.replace("\n", " ").strip()
            snippet = f" — {first_content[:80]}"
        click.echo(
            f"{hit.session_id} [{hit.source}] score={hit.score:.3f} "
            f"started={hit.started_at}{snippet}"
        )


@sessions_group.command("show")
@click.argument("session_id")
@click.pass_context
def sessions_show(ctx: click.Context, session_id: str) -> None:
    """Show metadata and transcript messages for an archived session."""
    paths = get_cli_context(ctx).paths
    archive = SessionArchive(paths.archive_db)
    try:
        session: ArchivedSession | None
        messages: list[ArchivedMessage]
        with archive._lock:
            session = archive._get_session_locked(session_id)
            if session is None:
                candidates = [
                    s
                    for s in archive.browse_sessions(limit=500, include_cron=True)
                    if s.session_id.startswith(session_id)
                ]
                if len(candidates) == 1:
                    session = candidates[0]
            if session is None:
                raise click.ClickException(f"Session {session_id!r} not found.")
            messages = archive._get_session_messages_locked(session.session_id)
    finally:
        archive.close()

    click.echo(
        f"Session: {session.session_id} (thread={session.thread_id}, "
        f"source={session.source}, model={session.model or '-'})"
    )
    click.echo(
        f"Started: {session.started_at}"
        + (f" | Ended: {session.ended_at} ({session.end_reason})" if session.ended_at else "")
    )
    if session.title:
        click.echo(f"Title: {session.title}")
    click.echo(
        f"Usage: in={session.input_tokens}, out={session.output_tokens}, "
        f"cache_read={session.cache_read_tokens}, tool_calls={session.tool_calls}"
    )
    if not messages:
        click.echo("(no messages)")
        return
    click.echo("---")
    for msg in messages:
        role_label = f"{msg.role}({msg.tool_name})" if msg.tool_name else msg.role
        click.echo(f"[{msg.id}] {role_label}: {msg.content}")


__all__ = ["sessions_group", "skills_group", "tools_group"]
