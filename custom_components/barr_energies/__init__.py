"""The Barr Énergies integration setup."""

import datetime
import logging
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import BarrEnergiesClient
from .coordinator import BarrEnergiesCoordinator
from .const import (
    DOMAIN,
    PLATFORMS,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SITE_ID,
    CONF_PERSON_ID,
    CONF_PASC_ID,
    CONF_PDL,
    CONF_CONTRAT_ID,
    CONF_PDS_ID,
    CONF_PRICE_KWH,
    CONF_MAX_INDEX,
    CONF_MAX_INDEX_KWH,
    DEFAULT_PRICE_KWH,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Barr Énergies from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    session = async_get_clientsession(hass)
    expires_at = None
    if entry.data.get("expires_at"):
        try:
            expires_at = datetime.datetime.fromisoformat(entry.data["expires_at"])
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            expires_at = None

    client = BarrEnergiesClient(
        session,
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        access_token=entry.data.get("access_token"),
        refresh_token=entry.data.get("refresh_token"),
        expires_at=expires_at,
        client_id=entry.data.get("client_id"),
        contrat_id=entry.data.get(CONF_CONTRAT_ID),
        pasc_id=entry.data.get(CONF_PASC_ID) or entry.data.get(CONF_SITE_ID),
        pds_id=entry.data.get(CONF_PDS_ID),
        pdl=entry.data.get(CONF_PDL),
        person_id=entry.data.get(CONF_PERSON_ID),
        customer_name=entry.data.get("customer_name"),
        price_kwh=float(entry.data.get(CONF_PRICE_KWH, DEFAULT_PRICE_KWH)),
        max_index_seen=entry.data.get(CONF_MAX_INDEX),
        max_index_kwh_seen=entry.data.get(CONF_MAX_INDEX_KWH),
    )

    coordinator = BarrEnergiesCoordinator(hass, client, entry)
    await coordinator.async_config_entry_first_refresh()

    # Persiste le token et les identifiants découverts, et enrichit le titre de l'entrée
    new_title = client.get_entry_title()
    new_data = {
        **entry.data,
        CONF_SITE_ID: client.site_id,
        CONF_PASC_ID: client.pasc_id,
        CONF_PERSON_ID: client.person_id,
        CONF_PDL: client.pdl,
        CONF_CONTRAT_ID: client.contrat_id,
        CONF_PDS_ID: client.pds_id,
        "access_token": client.access_token,
        "refresh_token": client.refresh_token,
        "expires_at": client.expires_at.isoformat() if client.expires_at else None,
        "customer_name": client.customer_name,
        "client_id": client.client_id,
        CONF_PRICE_KWH: client.price_kwh,
        CONF_MAX_INDEX: client.max_index_seen,
        CONF_MAX_INDEX_KWH: client.max_index_kwh_seen,
    }
    if new_data != entry.data or entry.title != new_title:
        hass.config_entries.async_update_entry(entry, title=new_title, data=new_data)

    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: "dr.DeviceEntry"
) -> bool:
    """Allow removing obsolete or deleted devices."""
    return True
