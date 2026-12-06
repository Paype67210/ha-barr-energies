"""Constants for the Barr Énergies integration."""

DOMAIN = "barr_energies"
PLATFORMS = ["sensor"]

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SITE_ID = "site_id"
CONF_PERSON_ID = "person_id"
CONF_PASC_ID = "pasc_id"
CONF_PDL = "pdl"
CONF_CONTRAT_ID = "contrat_id"
CONF_PDS_ID = "pds_id"
CONF_PRICE_KWH = "price_kwh"
CONF_MAX_INDEX = "max_index_seen"   # index gaz (m³) max jamais vu, persisté entre les fetchs
CONF_MAX_INDEX_KWH = "max_index_kwh_seen"  # idem pour l'index kWh (protège des variations de PCS)

DEFAULT_NAME = "Barr Énergies"
SCAN_INTERVAL_MINUTES = 60

# Tarif TTC indicatif (€/kWh) utilisé pour estimer les coûts, modifiable dans le config flow.
# Valeur indicative pour du gaz naturel (contrat Barr Énergies) ; à remplacer par votre tarif réel.
DEFAULT_PRICE_KWH = 0.12
