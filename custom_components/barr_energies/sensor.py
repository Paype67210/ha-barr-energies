"""Sensor platform for the Barr Énergies integration."""

import logging
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import _parse_iso_date
from .const import DOMAIN
from .coordinator import BarrEnergiesCoordinator

_LOGGER = logging.getLogger(__name__)

PORTAL_URL = "https://ael.barr-energies.fr/"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Barr Énergies sensors from a config entry."""
    coordinator: BarrEnergiesCoordinator = hass.data[DOMAIN][entry.entry_id]

    site_id = coordinator.client.site_id or coordinator.client.pasc_id or entry.entry_id
    summary = coordinator.data.get("account_summary") or coordinator.client.get_account_summary()
    pdl = summary.get("pdl", site_id)

    device_info = DeviceInfo(
        identifiers={(DOMAIN, site_id)},
        name=f"Compteur gaz communicant ({pdl})",
        manufacturer="Barr Énergies (GDB)",
        model="Compteur gaz communicant",
        configuration_url=PORTAL_URL,
    )

    entities = [
        BarrAccountHolderSensor(coordinator, entry, device_info),
        BarrPDLSensor(coordinator, entry, device_info),
        BarrAddressSensor(coordinator, entry, device_info),
        BarrLastUpdateSensor(coordinator, entry, device_info),
        BarrGasIndexSensor(coordinator, entry, device_info),
        BarrGasIndexKwhSensor(coordinator, entry, device_info),
        BarrDailySensor(coordinator, entry, device_info),
        BarrDailyCostSensor(coordinator, entry, device_info),
        BarrMonthlySensor(coordinator, entry, device_info),
        BarrMonthlyCostSensor(coordinator, entry, device_info),
        BarrForecastSensor(coordinator, entry, device_info),
        BarrForecastCostSensor(coordinator, entry, device_info),
        BarrLastReleveSensor(coordinator, entry, device_info),
        BarrPriceSensor(coordinator, entry, device_info, hass.config.currency),
    ]

    async_add_entities(entities)


class BarrBaseSensor(CoordinatorEntity, SensorEntity):
    """Base class for Barr Énergies sensors."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: BarrEnergiesCoordinator, entry: ConfigEntry, device_info: DeviceInfo):
        super().__init__(coordinator)
        self._entry = entry
        self._site_id = coordinator.client.site_id or coordinator.client.pasc_id or entry.entry_id
        self._attr_device_info = device_info

    def _summary(self) -> dict:
        return self.coordinator.data.get("account_summary") or self.coordinator.client.get_account_summary()

    def _get_latest_valid_daily(self) -> dict:
        """Return the most recent daily consumption item with a value."""
        consumptions = self.coordinator.data.get("daily", {}).get("consumptions", [])
        if not consumptions:
            return {}
        for item in reversed(consumptions):
            total = item.get("energyMeter", {}).get("total")
            if total is not None:
                return item
        return consumptions[-1]


# =========================================================================
# Diagnostic sensors
# =========================================================================

class BarrAccountHolderSensor(BarrBaseSensor):
    """Account holder name and contract metadata."""

    _attr_name = "Titulaire du compte"
    _attr_icon = "mdi:account-badge-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_titulaire"

    @property
    def native_value(self):
        return self._summary().get("customer_name")

    @property
    def extra_state_attributes(self):
        s = self._summary()
        return {
            "titulaire": s.get("customer_name"),
            "email": s.get("email"),
            "numero_client": s.get("person_id"),
            "identifiant_pasc": s.get("site_id"),
            "point_de_livraison": s.get("pdl"),
            "adresse": s.get("address"),
            "type_compteur": s.get("meter_type"),
            "activite": s.get("activite"),
            "offre": s.get("tariff"),
        }


class BarrPDLSensor(BarrBaseSensor):
    """Point de livraison gaz (PDG)."""

    _attr_name = "Point de livraison"
    _attr_icon = "mdi:identifier"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_pdl_id"

    @property
    def native_value(self):
        return self._summary().get("pdl")


class BarrAddressSensor(BarrBaseSensor):
    """Physical address of the meter."""

    _attr_name = "Adresse de raccordement"
    _attr_icon = "mdi:map-marker-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_meter_address"

    @property
    def native_value(self):
        return self._summary().get("address")


class BarrLastUpdateSensor(BarrBaseSensor):
    """Last successful synchronization with the Barr Énergies portal."""

    _attr_name = "Dernière synchronisation"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:clock-check-outline"

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_last_sync"

    @property
    def native_value(self):
        return self.coordinator.data.get("last_updated")


class BarrLastReleveSensor(BarrBaseSensor):
    """Timestamp of the latest meter reading."""

    _attr_name = "Dernier relevé"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:gauge"

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_last_releve"

    @property
    def native_value(self):
        return _parse_iso_date(self.coordinator.data.get("last_releve"))


# =========================================================================
# Gas sensors (compteur communicant gaz)
# =========================================================================

class BarrGasIndexSensor(BarrBaseSensor):
    """Cumulative gas meter index (m³) — compatible tableau de bord Énergie (gaz)."""

    _attr_name = "Index de consommation"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_gas_index"

    def _latest(self) -> dict:
        idx = self.coordinator.data.get("gas_indexes", {}).get("indexes", [])
        return idx[-1] if idx else {}

    @property
    def native_value(self):
        latest = self._latest()
        val = latest.get("volumeIndex", latest.get("index"))
        return round(float(val), 3) if val is not None else None

    @property
    def extra_state_attributes(self):
        latest = self._latest()
        if not latest:
            return {}
        attrs = {
            "date_releve": latest.get("date"),
            "type_releve": latest.get("type"),
        }
        pcs = latest.get("conversionFactor") or self.coordinator.data.get("gas_pcs")
        if pcs:
            attrs["coefficient_conversion_kwh_m3"] = pcs
            if latest.get("volumeIndex") is not None:
                attrs["index_kwh"] = round(float(latest["volumeIndex"]) * float(pcs), 2)
        return attrs


class BarrGasIndexKwhSensor(BarrBaseSensor):
    """Gas index converted to kWh (via PCS) — useful for the energy dashboard."""

    _attr_name = "Index de consommation (kWh)"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_gas_index_kwh"

    @property
    def native_value(self):
        idx = self.coordinator.data.get("gas_indexes", {}).get("indexes", [])
        if not idx:
            return None
        latest = idx[-1]
        # indexKwh pré-calculé et plafonné (monotone) par le client
        if latest.get("indexKwh") is not None:
            return round(float(latest["indexKwh"]), 3)
        val = latest.get("volumeIndex", latest.get("index"))
        pcs = latest.get("conversionFactor") or self.coordinator.data.get("gas_pcs")
        if val is None or not pcs:
            return None
        return round(float(val) * float(pcs), 3)


# =========================================================================
# Consumption & cost sensors (kWh)
# =========================================================================

class BarrDailySensor(BarrBaseSensor):
    """Consumption of the latest meter reading period (kWh)."""

    _attr_name = "Consommation dernier relevé"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_conso_dernier_releve"

    @property
    def native_value(self):
        item = self._get_latest_valid_daily()
        if not item:
            return None
        total = item.get("energyMeter", {}).get("total")
        return round(total, 3) if total is not None else None

    @property
    def extra_state_attributes(self):
        item = self._get_latest_valid_daily()
        if not item:
            return {}
        attrs = {
            "date": item.get("period", {}).get("startTime"),
            "nature": item.get("nature"),
        }
        if item.get("volume") is not None:
            attrs["volume_m3"] = item["volume"]
        return attrs


class BarrDailyCostSensor(BarrBaseSensor):
    """Cost of the latest meter reading period."""

    _attr_name = "Coût dernier relevé"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_cost_dernier_releve"

    @property
    def native_value(self):
        item = self._get_latest_valid_daily()
        if not item:
            return None
        cost = item.get("cost", {}).get("total")
        return round(cost, 2) if cost is not None else None


class BarrMonthlySensor(BarrBaseSensor):
    """Consumption of the current month (kWh)."""

    _attr_name = "Consommation du mois"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_conso_mois"

    @property
    def native_value(self):
        consumptions = self.coordinator.data.get("monthly", {}).get("consumptions", [])
        if not consumptions:
            return None
        return round(consumptions[-1].get("energyMeter", {}).get("total", 0.0), 2)

    @property
    def extra_state_attributes(self):
        history = self.coordinator.data.get("gas_history") or []
        if not history:
            return {}
        return {
            "historique_kwh": [
                {"mois": f"{m['annee']}-{m['mois']:02d}", "kwh": m["kwh"], "origine": m.get("origine")}
                for m in history[-24:]
            ]
        }


class BarrMonthlyCostSensor(BarrBaseSensor):
    """Cost of the current month."""

    _attr_name = "Coût du mois"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_cost_mois"

    @property
    def native_value(self):
        consumptions = self.coordinator.data.get("monthly", {}).get("consumptions", [])
        if not consumptions:
            return None
        return round(consumptions[-1].get("cost", {}).get("total", 0.0), 2)


class BarrForecastSensor(BarrBaseSensor):
    """Estimated consumption at month end."""

    _attr_name = "Estimation fin de mois"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_forecast_energy"

    @property
    def native_value(self):
        fc = self.coordinator.data.get("forecast", {})
        return round(fc.get("energy", 0.0), 1)


class BarrForecastCostSensor(BarrBaseSensor):
    """Estimated bill at month end."""

    _attr_name = "Facture estimée fin de mois"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "EUR"

    def __init__(self, coordinator, entry, device_info):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_forecast_bill"

    @property
    def native_value(self):
        fc = self.coordinator.data.get("forecast", {})
        return round(fc.get("cost", 0.0), 2)


class BarrPriceSensor(BarrBaseSensor):
    """Tarif effectif du gaz (€/kWh) remonté par le portail (dernière facture).

    Utilisable comme « prix basé sur une entité » dans la source Gaz du
    tableau de bord Énergie (entity_energy_price).
    """

    _attr_name = "Tarif du gaz"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_icon = "mdi:currency-eur"

    def __init__(self, coordinator, entry, device_info, currency: str = "EUR"):
        super().__init__(coordinator, entry, device_info)
        self._attr_unique_id = f"{self._site_id}_tarif_kwh"
        self._attr_native_unit_of_measurement = f"{currency}/{UnitOfEnergy.KILO_WATT_HOUR}"

    @property
    def native_value(self):
        price = self._summary().get("price_kwh")
        return round(float(price), 6) if price is not None else None

    @property
    def extra_state_attributes(self):
        s = self._summary()
        attrs = {"source": s.get("price_kwh_source")}
        inv = s.get("last_invoice") or {}
        if inv:
            attrs["derniere_facture"] = inv.get("reference")
            attrs["facture_ttc_eur"] = inv.get("montant_ttc")
            attrs["facture_kwh"] = inv.get("kwh")
        return attrs

