"""Coordinator for the Barr Énergies integration in Home Assistant."""

import datetime
import logging
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import BarrEnergiesClient
from .const import (
    DOMAIN,
    SCAN_INTERVAL_MINUTES,
    CONF_SITE_ID,
    CONF_PERSON_ID,
    CONF_PASC_ID,
    CONF_PDL,
    CONF_CONTRAT_ID,
    CONF_PDS_ID,
    CONF_PRICE_KWH,
    CONF_MAX_INDEX,
    CONF_MAX_INDEX_KWH,
)

_LOGGER = logging.getLogger(__name__)


class BarrEnergiesCoordinator(DataUpdateCoordinator):
    """Coordinator to poll the Barr Énergies portal periodically."""

    def __init__(self, hass: HomeAssistant, client: BarrEnergiesClient, entry: ConfigEntry = None):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=datetime.timedelta(minutes=SCAN_INTERVAL_MINUTES),
        )
        self.client = client
        self.entry = entry

    async def _async_update_data(self) -> dict:
        """Fetch data from the Barr Énergies portal and persist refreshed tokens/ids."""
        try:
            data = await self.client.async_get_data()
            data["last_updated"] = datetime.datetime.now(datetime.timezone.utc)

            if self.entry is not None:
                new_data = {
                    **self.entry.data,
                    CONF_SITE_ID: self.client.site_id,
                    CONF_PASC_ID: self.client.pasc_id,
                    CONF_PERSON_ID: self.client.person_id,
                    CONF_PDL: self.client.pdl,
                    CONF_CONTRAT_ID: self.client.contrat_id,
                    CONF_PDS_ID: self.client.pds_id,
                    "access_token": self.client.access_token,
                    "refresh_token": self.client.refresh_token,
                    "expires_at": self.client.expires_at.isoformat() if self.client.expires_at else None,
                    "customer_name": self.client.customer_name,
                    CONF_PRICE_KWH: self.client.price_kwh,
                    CONF_MAX_INDEX: self.client.max_index_seen,
                    CONF_MAX_INDEX_KWH: self.client.max_index_kwh_seen,
                }
                if new_data != self.entry.data:
                    self.hass.config_entries.async_update_entry(self.entry, data=new_data)
            return data
        except Exception as err:
            _LOGGER.exception("Error communicating with Barr Énergies portal: %s", err)
            raise UpdateFailed(f"Error communicating with Barr Énergies portal: {err}") from err
