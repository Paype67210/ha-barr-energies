"""Config flow for the Barr Énergies integration (portail ael.barr-energies.fr)."""

import logging
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import BarrEnergiesClient, AuthenticationFailedException
from .const import (
    DOMAIN,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SITE_ID,
    CONF_PERSON_ID,
    CONF_PASC_ID,
    CONF_PDL,
    CONF_CONTRAT_ID,
    CONF_PDS_ID,
    CONF_PRICE_KWH,
    DEFAULT_PRICE_KWH,
)

_LOGGER = logging.getLogger(__name__)


class BarrEnergiesConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Barr Énergies."""

    VERSION = 1

    def __init__(self):
        self._email = None
        self._password = None
        self._price_kwh = DEFAULT_PRICE_KWH
        self._client: BarrEnergiesClient = None

    async def async_step_user(self, user_input=None):
        """Step 1: email + mot de passe du portail Barr Énergies + tarif manuel."""
        errors = {}

        if user_input is not None:
            self._email = user_input[CONF_EMAIL]
            self._password = user_input[CONF_PASSWORD]
            self._price_kwh = float(user_input.get(CONF_PRICE_KWH, DEFAULT_PRICE_KWH))

            await self.async_set_unique_id(self._email.lower())
            self._abort_if_unique_id_configured()

            session = async_get_clientsession(self.hass)
            self._client = BarrEnergiesClient(
                session, self._email, self._password, price_kwh=self._price_kwh
            )

            try:
                await self._client.authenticate()
                info = self._client.get_account_summary()
                if str(info.get("activite") or "").lower() != "gaz":
                    # cette intégration ne gère que les compteurs gaz communicants
                    return self.async_abort(reason="not_gas_meter")
                return await self.async_step_account_info()
            except AuthenticationFailedException as err:
                _LOGGER.warning("Authentication failed: %s", err)
                errors["base"] = "invalid_auth"
            except Exception as err:
                _LOGGER.exception("Unexpected exception during login: %s", err)
                errors["base"] = "cannot_connect"

        schema = vol.Schema(
            {
                vol.Required(CONF_EMAIL): str,
                vol.Required(CONF_PASSWORD): str,
                vol.Optional(CONF_PRICE_KWH, default=DEFAULT_PRICE_KWH): vol.Coerce(float),
            }
        )

        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_account_info(self, user_input=None):
        """Dernière étape: récapitulatif avant création de l'entrée."""
        if user_input is not None:
            data = {
                CONF_EMAIL: self._email,
                CONF_PASSWORD: self._password,
                CONF_PRICE_KWH: self._price_kwh,
                CONF_SITE_ID: self._client.site_id,
                CONF_PASC_ID: self._client.pasc_id,
                CONF_PERSON_ID: self._client.person_id,
                CONF_PDL: self._client.pdl,
                CONF_CONTRAT_ID: self._client.contrat_id,
                CONF_PDS_ID: self._client.pds_id,
                "access_token": self._client.access_token,
                "refresh_token": self._client.refresh_token,
                "expires_at": self._client.expires_at.isoformat() if self._client.expires_at else None,
                "customer_name": self._client.customer_name,
                "client_id": self._client.client_id,
            }
            return self.async_create_entry(title=self._client.get_entry_title(), data=data)

        info = self._client.get_account_summary()
        placeholders = {
            "customer_name": str(info["customer_name"]),
            "email": str(info["email"]),
            "person_id": str(info["person_id"]),
            "site_id": str(info["site_id"]),
            "pdl": str(info["pdl"]),
            "address": str(info["address"]),
            "tariff": str(info["tariff"]),
            "price_kwh": str(self._price_kwh),
        }
        return self.async_show_form(
            step_id="account_info",
            data_schema=vol.Schema({}),
            description_placeholders=placeholders,
        )
