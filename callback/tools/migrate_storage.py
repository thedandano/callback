"""MCP tool `migrate_storage`."""

from dataclasses import dataclass

from fastmcp import Context
from fastmcp.server.elicitation import AcceptedElicitation
from mcp.shared.exceptions import McpError
from mcp.types import ClientCapabilities, ElicitationCapability

from callback.config.logging import log
from callback.models.envelope import Notice, err, ok
from callback.repositories import migrate, move, remote_config
from callback.repositories import storage as storage_factory
from callback.repositories.ports import StorageError, StorageNotConfigured
from callback.services.profile_rebuild import rebuild_derived

_LEGACY = "legacy_to_db"
_ACTIONS = (_LEGACY, *move.DIRECTIONS)
_CONFIG_COMMAND = "callback config storage remote"
_RELAY_NOTICE = Notice(
    code="migration_report_relay",
    message="Show the migration report in data.report to the user.",
    user_action="Relay data.report, including the backup path and the undo steps.",
)


@dataclass
class RemoteStorageForm:
    """The form the host shows the user. The answers go to this server, never to the agent."""

    database_url: str  # without the password, e.g. postgresql://user@host:5432/callback
    database_password: str
    bucket: str
    access_key_id: str
    secret_access_key: str
    endpoint: str = ""  # empty for AWS S3; the URL for R2 or MinIO
    prefix: str = "callback"


def _error(code: str, message: str, host_action: str | None = None) -> dict:
    return err(stage="migrate", code=code, message=message, host_action=host_action)


def _not_configured(message: str) -> dict:
    return err(
        stage="storage",
        code="storage_not_configured",
        message=message,
        retriable=False,
        host_action=f"Tell the user to run `{_CONFIG_COMMAND}` in a terminal, then retry.",
    )


def _plan_reply(plan: migrate.Plan | move.MovePlan) -> dict:
    token = migrate.tokens.issue(plan.plan_hash)
    return ok(
        "",
        next_action=(
            "Show this plan to the user and get an explicit yes first. Then call "
            "migrate_storage again with dry_run=false and this confirm_token."
        ),
        data={
            "plan": plan.to_dict(),
            "confirm_token": token,
            "confirm_token_expires_in_s": migrate.CONFIRM_TOKEN_TTL_S,
        },
    )


def _supports_elicitation(ctx: Context) -> bool:
    capability = ClientCapabilities(elicitation=ElicitationCapability())
    return ctx.session.check_client_capability(capability)


async def _ask_user(ctx: Context | None, plan: migrate.Plan | move.MovePlan) -> str:
    """Return "yes", "no", "instructed" (host cannot ask) or "failed" (the host's ask broke)."""
    if ctx is None or not _supports_elicitation(ctx):
        log("INFO", {"event": "migrate_confirm", "path": "instructed_confirm"})
        return "instructed"
    log("INFO", {"event": "migrate_confirm", "path": "elicitation"})
    try:
        answer = await ctx.elicit(
            f"Run this storage migration? {'; '.join(plan.actions)}. A backup is written first.",
            response_type=["yes", "no"],
        )
    except (McpError, RuntimeError) as exc:
        log("WARNING", {"event": "migrate_elicit_failed", "error": str(exc)})
        return "failed"
    return "yes" if isinstance(answer, AcceptedElicitation) and answer.data == "yes" else "no"


async def _ask_remote_settings(ctx: Context) -> dict | None:
    """Ask the user (not the agent) for the remote settings and save them. None means saved."""
    log("INFO", {"event": "migrate_remote_settings", "path": "elicitation"})
    try:
        answer = await ctx.elicit(
            "callback needs your remote storage settings to move data. They are saved to your "
            "private settings file and are never shown to the assistant.",
            response_type=RemoteStorageForm,
        )
    except (McpError, RuntimeError) as exc:
        log("WARNING", {"event": "migrate_elicit_failed", "error": str(exc)})
        return _not_configured(f"the host could not ask for the remote settings: {exc}")
    if not isinstance(answer, AcceptedElicitation):
        return _not_configured("the remote settings were not provided")
    form = answer.data
    try:
        values = remote_config.remote_env_values(
            database_url=form.database_url,
            password=form.database_password,
            bucket=form.bucket,
            prefix=form.prefix,
            endpoint=form.endpoint,
            access_key_id=form.access_key_id,
            secret_access_key=form.secret_access_key,
        )
    except remote_config.RemoteConfigError as exc:
        return _not_configured(str(exc))
    remote_config.save_remote_settings(values)
    return None


async def _ensure_remote_settings(ctx: Context | None) -> dict | None:
    """None when the remote settings are in place; else the reply to return."""
    try:
        storage_factory.remote_settings()
    except StorageNotConfigured as exc:
        if ctx is None or not _supports_elicitation(ctx):
            log("INFO", {"event": "migrate_remote_settings", "path": "instructed_cli"})
            return _not_configured(f"{exc}; the tool takes no secrets, so use the CLI")
        return await _ask_remote_settings(ctx)
    return None


def _make_plan(action: str) -> migrate.Plan | move.MovePlan:
    return migrate.make_plan() if action == _LEGACY else move.make_plan(action)


def _run_plan(plan: migrate.Plan | move.MovePlan) -> dict:
    if isinstance(plan, move.MovePlan):
        return move.run(plan, rebuild=rebuild_derived).to_dict()
    return migrate.run_migration(plan).to_dict()


def _confirm_required(exc: migrate.MigrationConfirmError) -> dict:
    return _error(
        "migration_confirm_required",
        f"confirmation refused ({exc.reason}); the data or token changed since the dry run",
        host_action="Run a fresh dry run (dry_run=true), show the plan to the user, retry.",
    )


async def _settings_gate(action: str, ctx: Context | None) -> dict | None:
    """Moves to or from the remote need its settings; the old-profile copy and a no-op do not."""
    if action == _LEGACY or move.already_local(action):
        return None
    return await _ensure_remote_settings(ctx)


async def _run_confirmed(
    plan: migrate.Plan | move.MovePlan, confirm_token: str | None, ctx: Context | None
) -> dict:
    """The run step: spend the token, ask the user when the host can, then run."""
    migrate.tokens.consume(confirm_token, plan.plan_hash)
    match await _ask_user(ctx, plan):
        case "no":
            return _error("migration_declined", "the user declined the migration; nothing changed")
        case "failed":
            # The token is spent; hand back a fresh one and the instructed confirm.
            return _plan_reply(plan)
    return ok("", data={"report": _run_plan(plan)}, notices=[_RELAY_NOTICE])


async def migrate_storage(
    action: str = _LEGACY,
    dry_run: bool = True,
    confirm_token: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Move callback's storage. Only run this when the user agrees.

    Actions: legacy_to_db (the default: move the old profile files into the database),
    to_remote (copy everything local to the user's Postgres database and bucket, then switch
    to remote), to_local (copy the remote back and switch to local), and merge_into_remote
    (add this machine's local data to a remote another machine already uses; clashing stories
    are renumbered). Nothing is ever deleted from the source. If the remote settings are
    missing the user is asked for them in the host's own form; the answers never reach you.

    Two steps. First call with dry_run=true (the default): it writes nothing and returns the
    plan plus a one-time confirm_token (valid 10 minutes, tied to that plan). Show the plan to
    the user and get an explicit yes before the second step. Then call with dry_run=false and
    the confirm_token. If the host can ask the user directly, the user is asked again and a
    no cancels. A backup tarball is written first. The run then upgrades the database schema,
    copies the profile (wiki pages, stories, documents, resume list) into the database,
    checks the copy (count and SHA-256), and renames the old profile files to
    <name>.migrated-<time>. Restart callback afterwards (restart the MCP host). The tool
    takes no secrets.
    Error codes: unsupported_action, migration_confirm_required, migration_declined,
    migration_failed, storage_not_configured.
    """
    if action not in _ACTIONS:
        return _error("unsupported_action", f"action must be one of {list(_ACTIONS)}")
    try:
        if (refusal := await _settings_gate(action, ctx)) is not None:
            return refusal
        plan = _make_plan(action)
        if dry_run:
            return _plan_reply(plan)
        return await _run_confirmed(plan, confirm_token, ctx)
    except migrate.MigrationConfirmError as exc:  # no token, or the data changed since the plan
        return _confirm_required(exc)
    except (StorageError, migrate.MigrationBackupError, OSError) as exc:
        log("WARNING", {"event": "migrate_failed", "error": str(exc)})
        return _error("migration_failed", f"{exc}; the backup, if written, is untouched")
