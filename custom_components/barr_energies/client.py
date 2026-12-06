"""API Client for Barr Énergies — portail « Mon agence en ligne » (ael.barr-energies.fr).

Cette intégration ne gère que les **compteurs gaz communicants** de Barr Énergies
(l'électricité relève d'une autre intégration).

Le portail de Barr Énergies (entreprise « GDB » — Gaz de Barr) est une application
e-fluid « AEL fournisseur » servie par :

    https://ael.barr-energies.fr            (SPA Angular, racine)
    https://ael.barr-energies.fr/application (API REST, préfixe appliqué à toutes les requêtes)

Configuration runtime : GET /ressources/configuration/ael-configuration.json
    -> champ « clientId » (client OAuth public utilisé par la SPA).

Flux OAuth2 PKCE (identique dans la forme au portail ES, mais sans 2FA) :
    1. GET  /                                          (pose les cookies du WAF)
    2. POST /application/auth/externe/authentification (username, password, client_id)
    3. GET  /application/auth/authorize-internet       (PKCE S256) -> 303 ?code=
    4. POST /application/auth/tokenUtilisateurInternet  (code + verifier) -> access_token
    5. GET  /application/rest/produits/contrats        -> contrat(s) du compte

Toutes les requêtes REST doivent embarquer le jeton Bearer ET les cookies de session.

Données du compteur communicant (gaz) :
    GET /application/rest/produits/contrats/{id}?expand=pointAccesServicesClient(pointDeService(...))
        -> PASC (point d'accès au service client) -> PDS (point de service = compteur)
    GET /application/rest/produits/pointsDeService/{pdsId}/releves?select=...&expand=...
        -> relevés horodatés ; chaque relevé embarque des « grandeurs physiques » :
           - type 11 / sous-type 42 « volume gaz » : releveOuCalcule=0 -> index (m³),
             releveOuCalcule=1 -> consommation de la période (m³)
           - type 1 / sous-type 1 « énergie active » : consommation de la période (kWh)
           - type 5 / sous-type 41 « PCS moyen » : coefficient de conversion m³ -> kWh
    GET /application/rest/interfaces/ael/contrats/{contratId}/consommationsMensuelles
        -> consommations mensuelles (kWh) par poste tarifaire
    GET /application/rest/produits/acteurs
        -> titulaire du compte (nom, prénom)
"""

import base64
import datetime
import hashlib
import json
import logging
import re
import secrets

from aiohttp import ClientSession

_LOGGER = logging.getLogger(__name__)

# --- Portail Barr Énergies ---
BASE_URL = "https://ael.barr-energies.fr"
API_URL = f"{BASE_URL}/application"
CONFIG_URL = f"{BASE_URL}/ressources/configuration/ael-configuration.json"
REDIRECT_URI = f"{BASE_URL}/autorisation-callback.html"

# clientId OAuth public du portail (fallback si la configuration runtime est illisible)
FALLBACK_CLIENT_ID = "4866E5hh_oHOCgIoT_Xdq1W1hu"

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

# codes des grandeurs physiques (modeleGrandeurPhysique)
TYPE_ENERGIE_ACTIVE = "1"   # énergie active (kWh)
TYPE_VOLUME_GAZ = "11"      # volume gaz (m³)
ST_VOLUME_GAZ = "42"
ST_ACTIVE = "1"
ST_PCS = "41"               # PCS moyen (kWh/m³)
RELEVE_INDEX = "0"          # releveOuCalcule = relevé (index)
RELEVE_CALCULE = "1"        # releveOuCalcule = calculé (consommation de la période)

# mnemos stables des modèles de grandeurs (les ids de modèles tournent à chaque
# session ; seuls les mnemos sont fiables). Le filtrage par type/sousType/roc
# seul est ambigu : les relevés mensuels remontent la conso de la période dans
# un modèle pourtant étiqueté « relevé » (roc=0), ce qui produisait un index
# oscillant (0 / 36 / 157...) et des statistiques aberrantes.
MNEMO_INDEX = "INDEX_1"     # index vol gaz brut TH (m³, cumul compteur)
MNEMO_VOL_TERIOD = "TH"     # vol gaz brut TH (m³, conso de la période)
MNEMO_KWH = "CATHN"         # nrj active net TH (kWh, conso de la période)

# fenêtre de relevés demandée au portail
RELEVES_LIMIT = 200
MONTHS_HISTORY = 24


class AuthenticationFailedException(Exception):
    """Raised when authentication fails."""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _parse_iso_date(text: str) -> datetime.datetime | None:
    """Parse une date ISO e-fluid ('2026-11-01T06:00:00.000+01:00') -> datetime aware."""
    if not text:
        return None
    try:
        return datetime.datetime.fromisoformat(text)
    except ValueError:
        return None


class BarrEnergiesClient:
    """Async API client for the Barr Énergies customer portal (ael.barr-energies.fr)."""

    def __init__(
        self,
        session: ClientSession,
        email: str,
        password: str,
        access_token: str = None,
        refresh_token: str = None,
        expires_at: datetime.datetime = None,
        client_id: str = None,
        contrat_id: str = None,
        pasc_id: str = None,
        pds_id: str = None,
        pdl: str = None,
        person_id: str = None,
        customer_name: str = None,
        price_kwh: float = 0.12,
        max_index_seen: float = None,
        max_index_kwh_seen: float = None,
    ):
        self.session = session
        self.email = email
        self.password = password
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.expires_at = expires_at
        self.client_id = client_id or FALLBACK_CLIENT_ID
        self.contrat_id = contrat_id
        self.pasc_id = pasc_id
        self.pds_id = pds_id
        self.pdl = pdl
        self.person_id = person_id
        self.customer_name = customer_name
        self.price_kwh = price_kwh
        self.real_price_kwh = None   # tarif effectif remonté par le portail (facture)
        self.last_invoice = None
        # index max jamais vu (persisté) : le portail n'expanse pas toujours le
        # modèle INDEX_1 des relevés récents, le max d'un fetch peut donc être
        # inférieur au vrai index cumul -> le capteur total_increasing verrait une
        # baisse (reset) et gonflerait les statistiques. On ne rapporte jamais
        # une valeur inférieure au max persisté.
        self.max_index_seen = max_index_seen
        self.max_index_kwh_seen = max_index_kwh_seen
        # méta du compteur / contrat découverts à l'authentification
        # site_id STABLE : le PDG (pdl), car les ids opaques e-fluid (pasc_id,
        # pds_id, contrat_id) tournent à chaque session et créeraient un
        # nouvel appareil/entités à chaque redémarrage.
        self.site_id = (re.sub(r"[^0-9]", "", str(pdl)) if pdl else "") or pasc_id
        self.pds_reference = None
        self.pds_activite = None      # 'gaz' attendu (contrôlé dans le config flow)
        self.meter_type = None
        self.site_address_raw = None
        self.tariff_option = None
        self.offer_label = None
        self.device_cookies: dict = {}
        self._pasc_details: dict = {}

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------
    def _headers(self, with_token: bool = True) -> dict:
        h = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if with_token and self.access_token:
            h["Authorization"] = f"Bearer {self.access_token}"
        return h

    async def _get_client_id(self) -> str:
        """Lit le clientId OAuth dans la configuration runtime du portail (avec fallback)."""
        try:
            async with self.session.get(CONFIG_URL, headers=self._headers(False)) as resp:
                if resp.status == 200:
                    cfg = await resp.json()
                    cid = cfg.get("clientId")
                    if cid:
                        self.client_id = cid
        except Exception as err:
            _LOGGER.debug("Lecture configuration runtime Barr: %s (fallback utilisé)", err)
        return self.client_id

    # ------------------------------------------------------------------
    # Authentification OAuth2 PKCE
    # ------------------------------------------------------------------
    async def authenticate(self) -> None:
        """Login complet Barr Énergies : cookies WAF -> credentials -> PKCE -> token -> contrat/PDS."""
        await self._get_client_id()

        # 1. Poser les cookies du WAF : un GET racine est obligatoire avant le POST
        async with self.session.get(BASE_URL + "/", headers=self._headers(False)) as resp:
            await resp.read()

        # 2. Authentification par identifiants (username en minuscules, comme la SPA)
        form = {
            "username": self.email.strip().lower(),
            "password": self.password,
            "client_id": self.client_id,
        }
        async with self.session.post(
            f"{API_URL}/auth/externe/authentification",
            data=form,
            headers={
                **self._headers(False),
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "Origin": BASE_URL,
                "Referer": BASE_URL + "/",
            },
        ) as resp:
            body = await resp.text()
            try:
                data = json.loads(body)
            except ValueError:
                raise AuthenticationFailedException(
                    f"Authentification Barr Énergies: réponse inattendue (HTTP {resp.status})"
                )
            if resp.status != 200 or str(data.get("code")) != "0":
                raise AuthenticationFailedException(
                    "Identifiants Barr Énergies invalides (email ou mot de passe incorrect)"
                )

        # 3. PKCE : authorize-internet -> code (en suivant les redirects)
        verifier = _b64url(secrets.token_bytes(96))
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        params = {
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "client_id": self.client_id,
        }
        code = None
        status, location = None, ""
        async with self.session.get(
            f"{API_URL}/auth/authorize-internet",
            params=params,
            headers=self._headers(False),
            allow_redirects=False,
        ) as resp:
            status, location = resp.status, resp.headers.get("Location", "")
        for _ in range(5):
            if status in (301, 302, 303, 307, 308):
                m = re.search(r"[?&]code=([^&]+)", location)
                if m:
                    code = m.group(1)
                    break
                async with self.session.get(location, headers=self._headers(False), allow_redirects=False) as resp:
                    status, location = resp.status, resp.headers.get("Location", "")
                continue
            break
        if not code:
            raise AuthenticationFailedException("Échec de l'autorisation OAuth (pas de code)")

        # 4. Échange du code contre un access_token
        form = {
            "client_id": self.client_id,
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        }
        async with self.session.post(
            f"{API_URL}/auth/tokenUtilisateurInternet",
            data=form,
            headers={**self._headers(False), "Content-Type": "application/x-www-form-urlencoded"},
        ) as resp:
            body = await resp.text()
            if resp.status != 200:
                raise AuthenticationFailedException(f"Échange du token OAuth failed (HTTP {resp.status})")
            token_json = json.loads(body)
        self.access_token = token_json["access_token"]
        self.refresh_token = token_json.get("refresh_token")
        expires_in = int(token_json.get("expires_in", 3600))
        self.expires_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=expires_in)

        # 5. Découverte du contrat, du PASC et du point de service (compteur)
        await self._discover_account()

    async def _discover_account(self) -> None:
        """Découvre le contrat, le PASC, le PDS (compteur) et l'adresse de livraison."""
        contrats = await self._get_json(
            "/rest/produits/contrats",
            params={
                "select": "id,reference,ancienneReference,type(code,libelle),segmentAcheminement(code,libelle),offreProduit(libelle,activite(code,libelle)),pointAccesServicesClient,espaceDeLivraison",
                "expand": "pointAccesServicesClient(pointDeService),offreProduit,espaceDeLivraison(adresse)",
                "limit": 50,
            },
        )
        if not contrats:
            raise AuthenticationFailedException("Aucun contrat sur ce compte Barr Énergies")
        contrat = contrats[0]
        self.contrat_id = contrat["id"]
        self._pasc_details = contrat.get("pointAccesServicesClient") or {}
        self.pasc_id = self._pasc_details.get("id")
        self.person_id = self._pasc_details.get("reference")
        offre = contrat.get("offreProduit") or {}
        self.offer_label = offre.get("libelle")

        # Détail du contrat : PASC -> point de service (compteur) + espace de livraison (adresse)
        detail = await self._get_json(
            f"/rest/produits/contrats/{self.contrat_id}",
            params={
                "select": "id,reference,pointAccesServicesClient,espaceDeLivraison,offreProduit",
                "expand": (
                    "pointAccesServicesClient(id,reference,pointDeService(id,reference,referenceExterne,"
                    "activite(code,libelle),ammCommunicant,modeReleve(code,libelle),technologieTelereleve(code,libelle),"
                    "espaceDeLivraison(adresse))),"
                    "espaceDeLivraison(adresse(donneeGeographiqueSuperieure(libelle,codePostal,commune,"
                    "donneeGeographiqueSuperieure(libelle,codePostal,commune,donneeGeographiqueSuperieure(libelle,codePostal,commune))))),"
                    "offreProduit(libelle,activite(code,libelle))"
                ),
            },
        )
        pasc = detail.get("pointAccesServicesClient") or {}
        self.pasc_id = pasc.get("id", self.pasc_id)
        self.person_id = pasc.get("reference", self.person_id)
        pds = pasc.get("pointDeService") or {}
        if isinstance(pds, list):
            pds = pds[0] if pds else {}
        self.pds_id = pds.get("id")
        self.pds_reference = pds.get("reference")
        # Le « point de livraison gaz » (PDG) est la référence du PDS
        self.pdl = self.pds_reference
        # site_id stable = PDG (les ids opaques e-fluid tournent à chaque session)
        pdl_digits = re.sub(r"[^0-9]", "", str(self.pdl)) if self.pdl else ""
        self.site_id = pdl_digits or self.pasc_id
        self.pds_activite = (pds.get("activite") or {}).get("libelle")
        self.meter_type = "GAZ"
        edl = detail.get("espaceDeLivraison") or {}
        self.site_address_raw = self._format_address(edl.get("adresse"))

        # Nom du titulaire
        if not self.customer_name:
            try:
                acteurs = await self._get_json(
                    "/rest/produits/acteurs",
                    params={"select": "nom,prenom,intitule", "limit": 5},
                )
                if acteurs:
                    a = acteurs[0]
                    name = " ".join(filter(None, [a.get("prenom"), a.get("nom")])).strip()
                    self.customer_name = name or a.get("intitule") or self.email
            except Exception:
                pass
            if not self.customer_name:
                self.customer_name = self.email

    @staticmethod
    def _format_address(adresse: dict) -> str | None:
        """Reconstruit une adresse postale lisible depuis la hiérarchie DonneeGeographique."""
        if not isinstance(adresse, dict):
            return None
        parts = []
        node = adresse
        for _ in range(4):
            if not isinstance(node, dict):
                break
            libelle = node.get("libelle")
            complement = (node.get("complementNumero") or {}).get("libelle")
            if libelle:
                num = f"{libelle} {complement}" if complement else str(libelle)
                parts.append(num)
            cp = node.get("codePostal")
            if isinstance(cp, dict) and cp.get("codePostal"):
                ville = cp.get("localite") or (node.get("commune") or {}).get("libelle") or ""
                parts.append(f"{cp['codePostal']} {ville}".strip())
                break
            node = node.get("donneeGeographiqueSuperieure")
        # dédoublonne en gardant l'ordre (numéro, voie, CP ville)
        seen = []
        for p in parts:
            if p and p not in seen:
                seen.append(p)
        return ", ".join(seen) if seen else None

    async def ensure_token_valid(self) -> None:
        """Re-authentifie si le token est absent ou proche de l'expiration."""
        if (
            not self.access_token
            or not self.expires_at
            or datetime.datetime.now(datetime.timezone.utc)
            >= self.expires_at - datetime.timedelta(minutes=5)
        ):
            await self.authenticate()

    # ------------------------------------------------------------------
    # GET JSON authentifié (avec re-authentification sur 401/403 de token)
    # ------------------------------------------------------------------
    async def _get_json(self, path: str, params: dict = None):
        await self.ensure_token_valid()
        url = f"{API_URL}{path}"
        async with self.session.get(url, params=params, headers=self._headers()) as resp:
            if resp.status in (401, 403):
                _LOGGER.debug("Token Barr Énergies refusé (HTTP %s), re-authentification", resp.status)
                self.access_token = None
                self.expires_at = None
                await self.authenticate()
                async with self.session.get(url, params=params, headers=self._headers()) as resp2:
                    if resp2.status != 200:
                        body = await resp2.text(errors="replace")
                        raise RuntimeError(f"GET {path} failed (HTTP {resp2.status}): {body[:200]}")
                    return await resp2.json()
            if resp.status != 200:
                body = await resp.text(errors="replace")
                raise RuntimeError(f"GET {path} failed (HTTP {resp.status}): {body[:200]}")
            return await resp.json()

    # ------------------------------------------------------------------
    # Relevés du compteur
    # ------------------------------------------------------------------
    async def _fetch_releves(self) -> list:
        """Récupère les relevés du point de service, triés du plus ancien au plus récent.

        Le portail n'expanse les grandeurs physiques que sur un sous-ensemble de relevés
        selon la variante de requête : on interroge deux variantes et on fusionne par id.
        """
        if not self.pds_id:
            return []
        path = f"/rest/produits/pointsDeService/{self.pds_id}/releves"
        variantes = [
            {
                "select": (
                    "id,dateReleve,natureReleve,statutReleve,"
                    "grandeursPhysiques(valeur,modeleGrandeurPhysique(releveOuCalcule,mnemo,libelle,"
                    "type,sousType,posteHorosaisonnier(libelle)))"
                ),
                "expand": "grandeursPhysiques(modeleGrandeurPhysique(type,sousType,releveOuCalcule,mnemo,libelle,posteHorosaisonnier))",
                "limit": RELEVES_LIMIT,
            },
            {
                "select": "id,dateReleve,natureReleve,statutReleve",
                "expand": "grandeursPhysiques(modeleGrandeurPhysique)",
                "limit": RELEVES_LIMIT,
            },
        ]
        by_id: dict = {}
        for params in variantes:
            try:
                releves = await self._get_json(path, params=params)
            except Exception as err:
                _LOGGER.debug("Variante releves %s: %s", list(params.values())[0][:40], err)
                continue
            for r in releves or []:
                rid = r.get("id") or r.get("dateReleve")
                if rid not in by_id:
                    by_id[rid] = r
                else:
                    # fusionne les grandeurs si la variante courante les a expansées
                    g_new = [g for g in (r.get("grandeursPhysiques") or []) if isinstance(g.get("modeleGrandeurPhysique"), dict)]
                    g_old = [g for g in (by_id[rid].get("grandeursPhysiques") or []) if isinstance(g.get("modeleGrandeurPhysique"), dict)]
                    if g_new and not g_old:
                        by_id[rid] = r
        rows = []
        for r in by_id.values():
            day = _parse_iso_date(r.get("dateReleve"))
            if day is None:
                continue
            grandeurs = []
            for g in r.get("grandeursPhysiques") or []:
                m = g.get("modeleGrandeurPhysique")
                if not isinstance(m, dict):
                    continue
                grandeurs.append({
                    "valeur": g.get("valeur"),
                    "mnemo": m.get("mnemo"),
                    "libelle": m.get("libelle"),
                    "type": (m.get("type") or {}).get("code"),
                    "sousType": (m.get("sousType") or {}).get("code"),
                    "releveOuCalcule": (m.get("releveOuCalcule") or {}).get("code"),
                    "poste": (m.get("posteHorosaisonnier") or {}).get("libelle") if isinstance(m.get("posteHorosaisonnier"), dict) else m.get("posteHorosaisonnier"),
                })
            rows.append({
                "date": day,
                "nature": (r.get("natureReleve") or {}).get("libelle"),
                "statut": (r.get("statutReleve") or {}).get("libelle"),
                "grandeurs": grandeurs,
            })
        rows.sort(key=lambda r: r["date"])
        return rows

    @staticmethod
    def _grandeur(row: dict, type_code: str = None, sous_type: str = None,
                  releve_ou_calcule: str = None, mnemo: str = None):
        """Extrait la valeur d'une grandeur physique d'un relevé.

        Le mnemo est prioritaire : les relevés gaz mélangent des grandeurs de
        même type/sousType/roc dont seul le mnemo distingue l'index (INDEX_1)
        de la consommation de période (TH / CATHN).
        """
        grandeurs = row.get("grandeurs", [])
        if mnemo is not None:
            for g in grandeurs:
                if g.get("mnemo") == mnemo:
                    return g["valeur"]
            return None
        for g in grandeurs:
            if type_code is not None and g["type"] != type_code:
                continue
            if sous_type is not None and g["sousType"] != sous_type:
                continue
            if releve_ou_calcule is not None and g["releveOuCalcule"] != releve_ou_calcule:
                continue
            return g["valeur"]
        return None

    # ------------------------------------------------------------------
    # Consommations mensuelles (contrat)
    # ------------------------------------------------------------------
    async def _fetch_consommations_mensuelles(self) -> list:
        """Retourne [{consommation kWh, mois, annee, origine, poste}] trié chronologiquement."""
        if not self.contrat_id:
            return []
        try:
            data = await self._get_json(
                f"/rest/interfaces/ael/contrats/{self.contrat_id}/consommationsMensuelles",
                params={"limit": MONTHS_HISTORY},
            )
        except Exception as err:
            _LOGGER.debug("consommationsMensuelles indisponible: %s", err)
            return []
        out = []
        for poste in data.get("postes") or []:
            for d in poste.get("data") or []:
                try:
                    out.append({
                        "kwh": float(d.get("consommation") or 0.0),
                        "mois": int(d.get("mois")),
                        "annee": int(d.get("annee")),
                        "origine": d.get("origine"),
                        "poste": poste.get("libelle"),
                    })
                except (TypeError, ValueError):
                    continue
        out.sort(key=lambda d: (d["annee"], d["mois"]))
        return out

    # ------------------------------------------------------------------
    # Tarif effectif remonté par le portail (dernière facture : TTC / kWh)
    # ------------------------------------------------------------------
    async def _fetch_real_price_kwh(self) -> None:
        """Calcule le prix effectif du kWh (€/kWh TTC) depuis la dernière facture.

        Le portail n'expose pas de prix unitaire directement ; la facture fournit
        `montantTTC` et `consommationTotale` (kWh) sur la période de facturation.
        Best effort : en cas d'indisponibilité, on garde le tarif configuré.
        """
        self.real_price_kwh = None
        self.last_invoice = None
        if not self.contrat_id:
            return
        try:
            factures = await self._get_json(
                f"/rest/produits/contrats/{self.contrat_id}/factures",
                params={
                    "select": "id,reference,montantTTC,consommationTotale,dateEdition,dateDebutConso,dateFinConso,statutReglement",
                    "limit": 10,
                },
            )
        except Exception as err:
            _LOGGER.debug("Factures Barr indisponibles: %s", err)
            return
        for f in factures or []:
            ttc = (f.get("montantTTC") or {}).get("value")
            conso = (f.get("consommationTotale") or {}).get("value")
            if not ttc or not conso or float(conso) <= 0:
                continue
            self.real_price_kwh = round(float(ttc) / float(conso), 6)
            self.last_invoice = {
                "reference": f.get("reference"),
                "montant_ttc": float(ttc),
                "kwh": float(conso),
                "date_edition": f.get("dateEdition"),
                "periode_debut": f.get("dateDebutConso"),
                "periode_fin": f.get("dateFinConso"),
            }
            _LOGGER.debug(
                "Tarif gaz effectif Barr: %.5f €/kWh (facture %s, %.2f € / %.0f kWh)",
                self.real_price_kwh, f.get("reference"), float(ttc), float(conso),
            )
            return

    # ------------------------------------------------------------------
    # Données agrégées (mapping consommé par sensor.py)
    # ------------------------------------------------------------------
    async def async_get_data(self) -> dict:
        """Récupère relevés + consommations mensuelles et les mappe pour les capteurs."""
        await self.ensure_token_valid()
        now = datetime.datetime.now(datetime.timezone.utc)
        data: dict = {}

        releves = await self._fetch_releves()
        mensuelles = await self._fetch_consommations_mensuelles()
        await self._fetch_real_price_kwh()
        price_kwh = self.real_price_kwh or self.price_kwh

        # --- Index et consommations issues des relevés (compteur gaz) ---
        # Index : mnemo INDEX_1 uniquement, en ne gardant que les valeurs
        # strictement croissantes (les relevés mensuels remontent parfois la
        # conso de période ou 0 dans le champ index -> valeurs aberrantes).
        index_rows = []       # index du compteur (m³)
        daily_rows = []       # consommation de la dernière période relevée
        latest_pcs = None
        max_index = None
        for r in releves:
            pcs = self._grandeur(r, "5", ST_PCS)
            if pcs is not None:
                latest_pcs = pcs
            index_val = self._grandeur(r, mnemo=MNEMO_INDEX)
            if index_val is None:
                index_val = self._grandeur(r, TYPE_VOLUME_GAZ, ST_VOLUME_GAZ, RELEVE_INDEX)
            try:
                index_f = float(index_val) if index_val is not None else None
            except (TypeError, ValueError):
                index_f = None
            if index_f is not None and index_f > 0 and (max_index is None or index_f >= max_index):
                max_index = index_f
                index_rows.append({
                    "date": r["date"].isoformat(),
                    "type": r["nature"] or "REEL",
                    "volumeIndex": index_f,
                    "index": index_f,
                    "conversionFactor": latest_pcs,
                })
        # Index jamais décroissant : on persiste le max vu et on ne rapporte que ça
        if max_index is not None:
            self.max_index_seen = max(self.max_index_seen or 0.0, max_index)
        if self.max_index_seen:
            if index_rows:
                if index_rows[-1]["index"] < self.max_index_seen:
                    index_rows[-1]["index"] = index_rows[-1]["volumeIndex"] = round(self.max_index_seen, 3)
            elif releves:
                index_rows.append({
                    "date": releves[-1]["date"].isoformat(),
                    "type": releves[-1]["nature"] or "REEL",
                    "volumeIndex": round(self.max_index_seen, 3),
                    "index": round(self.max_index_seen, 3),
                    "conversionFactor": latest_pcs,
                })
            # Index kWh lui aussi plafonné (le PCS varie légèrement d'un relevé
            # à l'autre ; sans ce clamp l'index kWh pourrait baisser même si le
            # m³ est stable, et total_increasing verrait un reset).
            if index_rows and latest_pcs:
                kwh_val = index_rows[-1]["index"] * float(latest_pcs)
                self.max_index_kwh_seen = max(self.max_index_kwh_seen or 0.0, kwh_val)
                index_rows[-1]["indexKwh"] = round(self.max_index_kwh_seen, 3)
            for row in index_rows:
                if "indexKwh" not in row and row.get("conversionFactor"):
                    row["indexKwh"] = round(row["index"] * float(row["conversionFactor"]), 3)
            conso_m3 = self._grandeur(r, mnemo=MNEMO_VOL_TERIOD)
            if conso_m3 is None:
                conso_m3 = self._grandeur(r, TYPE_VOLUME_GAZ, ST_VOLUME_GAZ, RELEVE_CALCULE)
            conso_kwh = self._grandeur(r, mnemo=MNEMO_KWH)
            if conso_kwh is None:
                conso_kwh = self._grandeur(r, TYPE_ENERGIE_ACTIVE, ST_ACTIVE, RELEVE_CALCULE)
            if conso_kwh is not None or conso_m3 is not None:
                kwh = float(conso_kwh) if conso_kwh is not None else None
                daily_rows.append({
                    "period": {"startTime": r["date"].isoformat()},
                    "energyMeter": {"total": round(kwh, 3) if kwh is not None else None},
                    "cost": {"total": round(kwh * price_kwh, 4) if kwh is not None else None},
                    "volume": float(conso_m3) if conso_m3 is not None else None,
                    "nature": r["nature"],
                    "status": r["statut"],
                })

        # --- Consommation du mois en cours ---
        month_key = (now.year, now.month)
        month_kwh = sum(m["kwh"] for m in mensuelles if (m["annee"], m["mois"]) == month_key)
        # fallback : somme des consommations relevées depuis le début du mois
        if month_kwh == 0 and daily_rows:
            month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            month_kwh = sum(
                d["energyMeter"]["total"] or 0.0
                for d in daily_rows
                if _parse_iso_date(d["period"]["startTime"]) and _parse_iso_date(d["period"]["startTime"]) >= month_start
            )
        monthly_item = {
            "energyMeter": {"total": round(month_kwh, 2)},
            "cost": {"total": round(month_kwh * price_kwh, 2)},
            "mois": now.month,
            "annee": now.year,
        }

        # --- Estimation fin de mois (moyenne des 3 derniers mois complets) ---
        complete_months = [m["kwh"] for m in mensuelles if (m["annee"], m["mois"]) < month_key]
        last3 = complete_months[-3:] if complete_months else []
        avg_month = sum(last3) / len(last3) if last3 else (month_kwh or 0.0)
        days_in_month = (now.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
        days_left = max((days_in_month - now).days, 0)
        # prorata du mois en cours : consommation moyenne journalière du mois
        day_of_month = now.day
        avg_day = (month_kwh / day_of_month) if day_of_month > 0 and month_kwh else (avg_month / 30.0)
        forecast_kwh = month_kwh + avg_day * days_left
        forecast = {
            "energy": round(forecast_kwh, 1),
            "cost": round(forecast_kwh * price_kwh, 2),
        }

        # --- Assemblage du mapping (gaz uniquement) ---
        data["gas_indexes"] = {"indexes": index_rows}
        data["gas_daily"] = {"consumptions": daily_rows}
        data["gas_monthly"] = {"consumptions": [monthly_item]}
        data["gas_history"] = mensuelles
        data["gas_pcs"] = latest_pcs
        # clés génériques réutilisées par les capteurs de consommation/coût
        data["daily"] = data["gas_daily"]
        data["monthly"] = data["gas_monthly"]
        data["forecast"] = forecast

        data["last_releve"] = releves[-1]["date"].isoformat() if releves else None
        data["account_summary"] = self.get_account_summary()
        return data

    # ------------------------------------------------------------------
    # Résumé de compte
    # ------------------------------------------------------------------
    def get_account_summary(self) -> dict:
        pdl = re.sub(r"[^0-9]", "", str(self.pdl)) if self.pdl else ""
        if not pdl:
            pdl = re.sub(r"[^A-Za-z0-9]+", "_", str(self.pds_reference or self.pasc_id or "Inconnu")).strip("_")
        return {
            "customer_name": self.customer_name or self.email,
            "email": self.email,
            "person_id": str(self.person_id or ""),
            "site_id": self.site_id or self.pasc_id or "",
            "pdl": pdl,
            "address": self.site_address_raw or "Non renseignée",
            "meter_type": "GAZ",
            "first_com_date": (self._pasc_details or {}).get("dateDebut", ""),
            "tariff": self.offer_label or "",
            "has_gas": True,
            "contrat_id": self.contrat_id or "",
            "pds_id": self.pds_id or "",
            "activite": self.pds_activite or "",
            "price_kwh": self.real_price_kwh or self.price_kwh,
            "price_kwh_source": "portail" if self.real_price_kwh else "manuel",
            "last_invoice": self.last_invoice,
        }

    def get_entry_title(self) -> str:
        info = self.get_account_summary()
        name = info["customer_name"]
        ref = info["pdl"]
        if ref and ref != "Inconnu":
            return f"Barr Énergies - {name} (Gaz {ref})"
        return f"Barr Énergies ({self.email})"
