"""Cron job management and execution CLI subcommands (`dhermes cron ...`)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click

from deepagents_hermes.cli.commands import apply_env_secrets, get_cli_context, with_model_override
from deepagents_hermes.config import load_config, setup_logging
from deepagents_hermes.cron import (
    CronRunResult,
    CronScheduler,
    CronStore,
    LocalCronDeliverer,
    build_cron_runner,
)
from deepagents_hermes.storage import SessionArchive, open_checkpointer


def _open_store(ctx: click.Context) -> CronStore:
    paths = get_cli_context(ctx).paths
    return CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)


@click.group("cron")
def cron_group() -> None:
    """Manage and execute scheduled cron jobs."""


@cron_group.command("list")
@click.pass_context
def cron_list(ctx: click.Context) -> None:
    """List configured cron jobs."""
    jobs = _open_store(ctx).list_jobs()
    if not jobs:
        click.echo("No cron jobs configured.")
        return
    for job in jobs:
        state = "enabled" if job.enabled else "disabled"
        status = job.last_status or "never"
        click.echo(
            f"{job.id} | {job.name} | {job.schedule} | {state} | "
            f"target={job.delivery_target} | last={status} | next={job.next_run_at or '-'}"
        )


@cron_group.command("add")
@click.option("--name", required=True, help="Human-readable job name.")
@click.option("--schedule", required=True, help="5-field cron expression (e.g. '0 9 * * *').")
@click.option("--prompt", required=True, help="Prompt executed when the job fires.")
@click.option(
    "--target",
    default=None,
    help="Delivery target (defaults to cron.default_delivery_target).",
)
@click.option("--model", "model_override", default=None, help="Optional model override.")
@click.option("--disabled", is_flag=True, default=False, help="Create the job disabled.")
@click.pass_context
def cron_add(
    ctx: click.Context,
    name: str,
    schedule: str,
    prompt: str,
    target: str | None,
    model_override: str | None,
    disabled: bool,
) -> None:
    """Create and persist a scheduled cron job."""
    paths = get_cli_context(ctx).paths
    resolved_target = (
        target.strip()
        if target is not None and target.strip()
        else load_config(paths).cron.default_delivery_target
    )
    store = _open_store(ctx)
    try:
        job = store.create_job(
            name=name,
            schedule=schedule,
            prompt=prompt,
            delivery_target=resolved_target,
            model_override=model_override,
            enabled=not disabled,
        )
    except (ValueError, TypeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Added cron job {job.id} ({job.name}), next run: {job.next_run_at}")


@cron_group.command("remove")
@click.argument("job_id")
@click.pass_context
def cron_remove(ctx: click.Context, job_id: str) -> None:
    """Remove a cron job by ID."""
    if not _open_store(ctx).remove_job(job_id):
        raise click.ClickException(f"Cron job {job_id!r} not found.")
    click.echo(f"Removed cron job {job_id}.")


async def _run_scheduler_action(
    ctx: click.Context,
    *,
    workspace: Path,
    model: str | None,
    job_id: str | None,
) -> list[CronRunResult]:
    paths = get_cli_context(ctx).paths
    apply_env_secrets(paths)
    config = with_model_override(load_config(paths), model)
    setup_logging(paths)
    store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)

    async with open_checkpointer(paths.checkpoints_db) as checkpointer:
        archive = SessionArchive(paths.archive_db)
        try:
            runner = build_cron_runner(
                config,
                paths,
                workspace,
                checkpointer,
                archive,
                cron_store=store,
            )
            scheduler = CronScheduler(
                store,
                paths.cron_lock_file,
                runner,
                deliverer=LocalCronDeliverer(),
                tick_seconds=config.cron.tick_seconds,
            )
            if job_id is not None:
                return [await scheduler.run_job_now(job_id)]
            return await scheduler.tick()
        finally:
            archive.close()


@cron_group.command("tick")
@click.option(
    "--workspace",
    "-w",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Workspace directory for job execution.",
)
@click.option("--model", "-m", default=None, help="Override chat model for this tick.")
@click.pass_context
def cron_tick(ctx: click.Context, workspace: Path | None, model: str | None) -> None:
    """Run one non-blocking scheduler tick across all due jobs."""
    ws = workspace or Path.cwd()
    results = asyncio.run(_run_scheduler_action(ctx, workspace=ws, model=model, job_id=None))
    if not results:
        click.echo("No due cron jobs ran.")
        return
    failures = 0
    for res in results:
        if res.success:
            click.echo(f"[ok] {res.job_id} ({res.job_name}) -> {res.output_path}")
        else:
            failures += 1
            click.echo(f"[error] {res.job_id} ({res.job_name}): {res.error}")
    if failures:
        raise click.ClickException(f"{failures} cron job(s) failed.")


@cron_group.command("run")
@click.argument("job_id")
@click.option(
    "--workspace",
    "-w",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Workspace directory for job execution.",
)
@click.option("--model", "-m", default=None, help="Override chat model for this run.")
@click.pass_context
def cron_run(ctx: click.Context, job_id: str, workspace: Path | None, model: str | None) -> None:
    """Immediately execute a cron job by ID."""
    ws = workspace or Path.cwd()
    try:
        results = asyncio.run(_run_scheduler_action(ctx, workspace=ws, model=model, job_id=job_id))
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    res = results[0]
    if not res.success:
        raise click.ClickException(res.summary or res.error or f"Cron job {job_id!r} failed.")
    if res.output:
        click.echo(res.output)
    click.echo(f"Completed {res.job_id} ({res.job_name}) -> {res.output_path}")


__all__ = ["cron_group"]
