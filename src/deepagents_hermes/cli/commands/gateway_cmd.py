"""Gateway server CLI subcommands (`dhermes gateway ...`)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import click

from deepagents_hermes.cli.commands import apply_env_secrets, get_cli_context, open_mcp_tools
from deepagents_hermes.config import HermesConfig, HermesPaths, load_config, setup_logging
from deepagents_hermes.cron import CronScheduler, CronStore, build_cron_runner
from deepagents_hermes.gateway import (
    ChannelAdapter,
    GatewayHost,
    GatewayRuntimes,
    HttpWebhookAdapter,
    SessionRouter,
    TelegramAdapter,
    build_gateway_runtimes,
)
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from deepagents_hermes.tools import MCPLoader


async def start_gateway_host(
    config: HermesConfig,
    paths: HermesPaths,
    workspace_dir: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    enable_cron: bool = True,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Build runtimes, adapters, and cron scheduler, then run `GatewayHost.serve_forever`."""
    bind_host = host if host is not None else config.gateway.host
    bind_port = port if port is not None else config.gateway.port
    bearer_token = (
        os.environ.get(config.gateway.bearer_token_env, "").strip() or None
        if config.gateway.bearer_token_env
        else None
    )

    telegram_adapter: TelegramAdapter | None = None
    if config.gateway.telegram_enabled:
        telegram_token = os.environ.get(config.gateway.telegram_token_env, "").strip()
        if not telegram_token:
            raise click.ClickException(
                f"Telegram adapter enabled but env var {config.gateway.telegram_token_env!r} is unset."
            )
        telegram_adapter = TelegramAdapter(telegram_token)

    async with (
        open_checkpointer(paths.checkpoints_db) as checkpointer,
        open_mcp_tools(config, loader_cls=MCPLoader) as mcp_tools,
    ):
        archive = SessionArchive(paths.archive_db)
        cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
        runtimes: GatewayRuntimes | None = None
        try:
            runtimes = build_gateway_runtimes(
                config,
                paths,
                workspace_dir,
                checkpointer,
                session_archive=archive,
                cron_store=cron_store,
                extra_tools=mcp_tools,
            )
            router = SessionRouter(
                paths.gateway_routes_file,
                runtimes.runtime,
                webhook_runtime=runtimes.webhook_runtime,
            )
            adapters: list[ChannelAdapter] = [
                HttpWebhookAdapter(
                    router,
                    archive,
                    host=bind_host,
                    port=bind_port,
                    bearer_token=bearer_token,
                    cron_store=cron_store,
                )
            ]
            if telegram_adapter is not None:
                adapters.append(telegram_adapter)

            cron_scheduler: CronScheduler | None = None
            if enable_cron and config.cron.enabled:
                runner = build_cron_runner(
                    config,
                    paths,
                    workspace_dir,
                    checkpointer,
                    archive,
                    cron_store=cron_store,
                )
                cron_scheduler = CronScheduler(
                    cron_store,
                    paths.cron_lock_file,
                    runner,
                    tick_seconds=config.cron.tick_seconds,
                )

            gateway_host = GatewayHost(router, adapters, cron_scheduler=cron_scheduler)
            await gateway_host.serve_forever(stop_event=stop_event)
        finally:
            if runtimes is not None:
                runtimes.close()
            archive.close()


@click.group("gateway")
def gateway_group() -> None:
    """Run and manage the multi-channel gateway host."""


@gateway_group.command("start")
@click.option("--host", default=None, help="Bind host (defaults to gateway.host).")
@click.option("--port", type=int, default=None, help="Bind port (defaults to gateway.port).")
@click.option(
    "--workspace",
    "-w",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Workspace directory for gateway sessions.",
)
@click.option("--no-cron", is_flag=True, default=False, help="Disable embedded cron scheduler.")
@click.pass_context
def gateway_start(
    ctx: click.Context,
    host: str | None,
    port: int | None,
    workspace: Path | None,
    no_cron: bool,
) -> None:
    """Start the HTTP/webhook (and optional Telegram) gateway server."""
    paths = get_cli_context(ctx).paths
    apply_env_secrets(paths)
    config = load_config(paths)
    setup_logging(paths, include_gateway=True)
    ws = workspace or Path.cwd()
    bind_host = host if host is not None else config.gateway.host
    bind_port = port if port is not None else config.gateway.port
    click.echo(f"Starting DeepAgents-Hermes gateway on {bind_host}:{bind_port} ...")
    click.echo(f"Web Inspector UI: http://{bind_host}:{bind_port}/")
    asyncio.run(
        start_gateway_host(
            config,
            paths,
            ws,
            host=host,
            port=port,
            enable_cron=not no_cron,
        )
    )


__all__ = ["gateway_group", "start_gateway_host"]
