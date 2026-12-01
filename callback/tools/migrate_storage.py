"""MCP tool `migrate_storage`."""

from fastmcp import Context
from fastmcp.server.elicitation import AcceptedElicitation
from mcp.shared.exceptions import McpError
from mcp.types import ClientCapabilities, ElicitationCapability

from callback.config.logging import log
from callback.models.envelope import Notice, err, ok
from callback.repositories import migrate
from callback.repositories.ports import StorageError

_ACTIONS = ("legacy_to_db",)
_RELAY_NOTICE = Notice(
    code="migration_report_relay",
    message="Show the migration report in data.report to the user.",
    user_action="Relay data.report, including the backup path and the undo steps.",
)


def _error(code: str, message: str, host_action: str | None = None) -> dict:
    return err(stage="migrate", code=code, message=message, host_action=host_action)


def _plan_reply(plan: migrate.Plan) -> dict:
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


async def _ask_user(ctx: Context | None, plan: migrate.Plan) -> str:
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


async def migrate_storage(
    action: str = "legacy_to_db",
    dry_run: bool = True,
    confirm_token: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """Move callback's storage to the new schema. Only run this when the user agrees.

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
    migration_failed.
    """
    if action not in _ACTIONS:
        return _error("unsupported_action", f"action must be one of {list(_ACTIONS)}")
    try:
        plan = migrate.make_plan()
        if dry_run:
            return _plan_reply(plan)
        try:
            migrate.tokens.consume(confirm_token, plan.plan_hash)
        except migrate.MigrationConfirmError as exc:
            return _error(
                "migration_confirm_required",
                f"confirmation refused ({exc.reason}); the data or token changed since the dry run",
                host_action="Run a fresh dry run (dry_run=true), show the plan to the user, retry.",
            )
        match await _ask_user(ctx, plan):
            case "no":
                return _error(
                    "migration_declined", "the user declined the migration; nothing changed"
                )
            case "failed":
                # The token is spent; hand back a fresh one and the instructed confirm.
                return _plan_reply(plan)
        report = migrate.run_migration(plan)
        return ok("", data={"report": report.to_dict()}, notices=[_RELAY_NOTICE])
    except (StorageError, migrate.MigrationBackupError, OSError) as exc:
        log("WARNING", {"event": "migrate_failed", "error": str(exc)})
        return _error("migration_failed", f"{exc}; the backup, if written, is untouched")
