"""Config flow: there is nothing to configure, only hardware to confirm."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv

from .const import (
    CONF_SAMPLE_INTERVAL,
    CONF_SCAN_INTERVAL,
    DEFAULT_SAMPLE_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import Rpi5PowerConfigEntry
from .mailbox import MailboxError, read_rails

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_SAMPLE_INTERVAL, default=DEFAULT_SAMPLE_INTERVAL): vol.All(
            cv.positive_int, vol.Range(min=1, max=60)
        ),
        vol.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): vol.All(
            cv.positive_int, vol.Range(min=5, max=600)
        ),
    }
)


class Rpi5PowerConfigFlow(ConfigFlow, domain=DOMAIN):
    """One board, one entry."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        try:
            await self.hass.async_add_executor_job(read_rails)
        except MailboxError as err:
            # Two very different failures, and the user can act on both: a
            # missing or unreadable /dev/vcio is a deployment problem, while a
            # working mailbox that has no PMIC is simply an older board.
            reason = "cannot_open" if "cannot open" in str(err) else "no_pmic"
            return self.async_abort(
                reason=reason, description_placeholders={"error": str(err)}
            )

        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="Raspberry Pi 5 power", data={})

    @staticmethod
    @callback
    def async_get_options_flow(entry: Rpi5PowerConfigEntry) -> OptionsFlow:
        return Rpi5PowerOptionsFlow()


class Rpi5PowerOptionsFlow(OptionsFlow):
    """How often to sample, and how often to publish."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
