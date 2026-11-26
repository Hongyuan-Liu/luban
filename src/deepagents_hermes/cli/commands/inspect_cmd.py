"""Inspection CLI subcommands for tools, skills, and archived sessions."""

from __future__ import annotations

from pathlib import Path

import click

from deepagents_hermes.agent import BUILTIN_SKILLS_DIR
from deepagents_hermes.cli.commands import get_cli_context
from deepagents_hermes.config import HermesConfig, HermesPaths, load_config
from deepagents_hermes.skills import (
    SkillManager,
    install_skills_from_source,
    list_installed_packs,
    remove_skill_or_pack,
)
from deepagents_hermes.storage import SessionArchive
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


@skills_group.command("install")
@click.argument("source")
@click.option("--name", "pack_name", default=None, help="Custom pack name for batch uninstall.")
@click.option("--ref", default=None, help="Git branch or tag to checkout when installing from Git.")
@click.option("--force", is_flag=True, default=False, help="Overwrite existing user skills.")
@click.option(
    "--no-guard",
    is_flag=True,
    default=False,
    help="Disable strict ThreatScanner guard during import (for trusted local packs).",
)
@click.pass_context
def skills_install(
    ctx: click.Context,
    source: str,
    pack_name: str | None,
    ref: str | None,
    force: bool,
    no_guard: bool,
) -> None:
    """Install skill pack(s) from GitHub `owner/repo`, a Git URL, or a local directory."""
    paths = get_cli_context(ctx).paths
    paths.ensure_dirs()
    try:
        report = install_skills_from_source(
            source,
            paths.skills_dir,
            pack_name=pack_name,
            ref=ref,
            force=force,
            guard=not no_guard,
        )
    except (ValueError, RuntimeError) as exc:
        raise click.ClickException(str(exc)) from exc

    click.echo(f"技能包：{report.pack_name}（卸载整包：dhermes skills remove {report.pack_name}）")
    if report.installed:
        click.echo(f"已安装 ({len(report.installed)}): {', '.join(report.installed)}")
    if report.updated:
        click.echo(f"已更新 ({len(report.updated)}): {', '.join(report.updated)}")
    if report.skipped:
        click.echo(
            f"已跳过（已存在，使用 --force 覆盖）({len(report.skipped)}): {', '.join(report.skipped)}"
        )
    if report.failed:
        for name, err in report.failed:
            click.echo(f"导入失败 {name}: {err}", err=True)
    click.echo(f"技能目录：{paths.skills_dir}")


@skills_group.command("packs")
@click.pass_context
def skills_packs(ctx: click.Context) -> None:
    """List installed skill packs (which can be uninstalled in one command)."""
    paths = get_cli_context(ctx).paths
    packs = list_installed_packs(paths.skills_dir)
    if not packs:
        click.echo("暂无通过 `dhermes skills install` 安装的技能包。")
        return
    for pack in packs:
        skills = pack.get("skills") or []
        click.echo(f"{pack['name']} ({pack.get('source', '-')}) — {len(skills)} 个技能")


@skills_group.command("remove")
@click.argument("name_or_pack")
@click.pass_context
def skills_remove(ctx: click.Context, name_or_pack: str) -> None:
    """Remove an entire installed skill pack (e.g. `superpowers`) or a single user skill."""
    paths = get_cli_context(ctx).paths
    try:
        kind, removed = remove_skill_or_pack(paths.skills_dir, name_or_pack)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if kind == "pack":
        click.echo(
            f"已整包卸载技能包 {name_or_pack}（共删除 {len(removed)} 个技能）：{', '.join(removed)}"
        )
    else:
        click.echo(f"已删除用户技能：{removed[0]}")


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
        transcript = archive.get_session_transcript(session_id)
    finally:
        archive.close()

    if transcript is None:
        raise click.ClickException(f"Session {session_id!r} not found.")
    session, messages = transcript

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
