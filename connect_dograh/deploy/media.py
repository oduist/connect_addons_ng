"""Dograh run identity helpers shared by the overlay and contract tests."""

import asyncio


def outbound_media_url(endpoint, workflow_run_id, kwargs):
    # Dograh 1.41 scopes the WebSocket by user, newer releases by organization.
    scope_id = kwargs.get("organization_id") or kwargs.get("user_id")
    workflow_id = kwargs.get("workflow_id")
    if not (workflow_id and scope_id and workflow_run_id):
        raise ValueError("Missing FreeSWITCH workflow, scope or run ID")
    return (
        f"{endpoint.rstrip('/')}/api/v1/telephony/ws/"
        f"{workflow_id}/{scope_id}/{workflow_run_id}"
    )


async def resolve_call_uuid(get_run, run_id, scope):
    # FreeSWITCH may connect before initiate_call returns and Dograh commits
    # provider_metadata. Never start a pipeline that cannot hang up its call.
    for delay in (0, 0.05, 0.1, 0.2, 0.4, 0.8, 1.6):
        if delay:
            await asyncio.sleep(delay)
        run = await get_run(run_id, **scope)
        if not run:
            break
        call_id = (run.gathered_context or {}).get("call_id")
        if call_id:
            return call_id
    raise ValueError(f"No FreeSWITCH channel for Dograh run {run_id}")
