# Intégration Home Assistant - Barr Énergies

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/default)

Intégration personnalisée Home Assistant pour récupérer automatiquement les données de votre **compteur communicant** (gaz) depuis le portail **Mon agence en ligne** de Barr Énergies (`https://ael.barr-energies.fr`).

## Fonctionnalités

- **Configuration via l'interface graphique (Config Flow)** : aucun YAML requis.
- **Authentification OAuth2 PKCE** du portail (sans 2FA) ; le jeton est renouvelé automatiquement.
- **Compatible tableau de bord Énergie** : l'entité `Index de consommation` a la device class `gas` et le state class `total_increasing`.
- **Capteurs créés automatiquement** (format `sensor.<pasc>_<nom_capteur>`) :
  - `index_de_consommation` (index gaz en m³) et `index_de_consommation_kwh` (index en kWh via le PCS)
  - `consommation_dernier_releve` / `cout_dernier_releve` (dernière période relevée, kWh et €)
  - `consommation_du_mois` / `cout_du_mois` (cumul mensuel, historique en attributs)
  - `estimation_fin_de_mois` / `facture_estimee_fin_de_mois` (projections)
  - `dernier_releve`, `titulaire_du_compte`, `point_de_livraison`, `adresse_de_raccordement`, `derniere_synchronisation`
- Cette intégration ne gère que les **compteurs gaz communicants** (l'électricité relève d'une autre intégration).

---

## Installation

### Méthode 1 : via HACS (recommandé)

1. Ouvrez **HACS** > **Intégrations** > « ⋮ » > **Dépôts personnalisés**.
2. Ajoutez l'URL du dépôt, catégorie **Intégration**, puis téléchargez.
3. Redémarrez Home Assistant.

### Méthode 2 : manuelle

1. Copiez `custom_components/barr_energies` dans `/config/custom_components/`.
2. Redémarrez Home Assistant.

---

## Configuration

1. **Paramètres** > **Appareils et services** > **Ajouter une intégration** > **Barr Énergies**.
2. Saisissez votre **email**, votre **mot de passe** et votre **tarif (€/kWh TTC)**.
3. Validez : l'appareil et ses capteurs sont créés instantanément.

---

## Tableau de bord Énergie

1. **Paramètres** > **Tableaux de bord** > **Énergie** > **Gaz** > **Ajouter une consommation gaz**.
2. Sélectionnez le capteur `Index de consommation` (unité `m³`).
