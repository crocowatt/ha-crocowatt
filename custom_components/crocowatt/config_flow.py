"""Configure the local Crocowatt stream."""

from collections.abc import Mapping
from typing import Any

import aiohttp
import probatio
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_TOKEN, CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DOMAIN, EMS
from .stream import InvalidAuth, InvalidStream, SetupRequired, connect, normalize_url


class CrocowattConfigFlow(ConfigFlow, domain=DOMAIN):
    """Validate credentials and pin each entry to one EMS installation."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        return await self._form("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        return await self._form(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        return await self._form("reauth_confirm", user_input, self._get_reauth_entry())

    async def _form(
        self,
        step: str,
        user_input: dict[str, str] | None,
        entry: ConfigEntry | None = None,
    ) -> ConfigFlowResult:
        errors = {}
        address = entry.data[CONF_URL] if entry else ""
        if user_input is not None:
            address = user_input.get(CONF_URL, address)
            token = user_input[CONF_TOKEN].strip()
            try:
                address = normalize_url(address)
                ws, snapshot = await connect(
                    async_get_clientsession(self.hass), address, token
                )
            except ValueError:
                errors["base"] = "invalid_url"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except SetupRequired:
                errors["base"] = "setup_required"
            except InvalidStream:
                errors["base"] = "invalid_stream"
            except aiohttp.ClientError, OSError:
                errors["base"] = "cannot_connect"
            else:
                await ws.close()
                self._async_abort_entries_match({CONF_URL: address})
                await self.async_set_unique_id(snapshot.ems_id)
                data = {CONF_URL: address, CONF_TOKEN: token}
                if entry:
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_reload_and_abort(entry, data=data)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=snapshot.devices[EMS].name, data=data
                )

        schema = {}
        if step != "reauth_confirm":
            schema[probatio.Required(CONF_URL, default=address)] = str
        schema[probatio.Required(CONF_TOKEN)] = TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
        return self.async_show_form(
            step_id=step, data_schema=probatio.Schema(schema), errors=errors
        )
