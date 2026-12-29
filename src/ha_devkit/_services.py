"""Opt-in developer actions. No caller-supplied paths, modules or Python strings."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.core import ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.service import async_register_admin_service

from ._kit import ReloadError

if TYPE_CHECKING:
    from ._kit import DevKit

_LOGGER = logging.getLogger(__name__)


def register(kit: DevKit) -> None:
    """Register the actions once from the integration's async_setup."""
    actions = ("reload_code", "rollback_code", "code_status")
    if kit._llm_api is not None:
        actions += ("tool_catalog",)
    hass = kit.hass
    for action in actions:
        if hass.services.has_service(kit.domain, action):
            raise ReloadError(f"Service already exists: {kit.domain}.{action}")

    async def handle(call: ServiceCall) -> dict | None:
        # HA's admin helper allows system contexts. These actions require a user.
        if not call.context.user_id:
            raise Unauthorized(context=call.context)
        if call.service == "code_status":
            return kit.status()
        try:
            if call.service == "tool_catalog":
                return kit.tool_catalog(call.data.get("entry_id"))
            if call.service == "reload_code":
                result = await kit.async_reload(
                    expected_revision=call.data.get("expected_revision")
                )
            else:
                result = await kit.async_rollback()
        except ReloadError as exc:
            _LOGGER.exception("Failed %s.%s", kit.domain, call.service)
            raise HomeAssistantError(str(exc)) from exc
        if call.return_response:
            return {
                "revision": result.revision,
                "previous_revision": result.previous_revision,
                "entry_ids": list(result.entry_ids),
                "changed": result.changed,
            }
        return None

    for action in actions:
        fields = {}
        if action == "reload_code":
            fields[vol.Optional("expected_revision")] = str
        elif action == "tool_catalog":
            fields[vol.Optional("entry_id")] = str
        async_register_admin_service(
            hass,
            kit.domain,
            action,
            handle,
            schema=vol.Schema(fields, extra=vol.PREVENT_EXTRA),
            supports_response=(
                SupportsResponse.ONLY
                if action in ("code_status", "tool_catalog")
                else SupportsResponse.OPTIONAL
            ),
        )
