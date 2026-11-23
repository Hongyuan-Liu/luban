"""Profile management CLI subcommands (`dhermes profile ...`)."""

from __future__ import annotations

import click

from deepagents_hermes.cli.commands import get_cli_context
from deepagents_hermes.config import create_profile, delete_profile, list_profiles


@click.group("profile")
def profile_group() -> None:
    """Manage isolated Hermes configuration and state profiles."""


@profile_group.command("list")
@click.pass_context
def profile_list(ctx: click.Context) -> None:
    """List available profiles."""
    cli_ctx = get_cli_context(ctx)
    active = cli_ctx.profile or "default"
    for name in list_profiles():
        marker = "*" if name == active else " "
        click.echo(f"{marker} {name}")


@profile_group.command("create")
@click.argument("name")
@click.option("--clone", "clone_from", default=None, help="Existing profile name to clone from.")
def profile_create(name: str, clone_from: str | None) -> None:
    """Create a new isolated profile."""
    try:
        created = create_profile(name, clone_from=clone_from)
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Created profile '{name}' at {created.home}")


@profile_group.command("delete")
@click.argument("name")
def profile_delete(name: str) -> None:
    """Delete a named profile directory tree."""
    try:
        delete_profile(name)
    except (ValueError, FileNotFoundError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Deleted profile '{name}'.")


__all__ = ["profile_group"]
