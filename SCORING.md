# ⚙️ Logique de Scoring ODIS (Recherche Inversée)

Ce document détaille le fonctionnement interne du moteur de scoring de l'application ODIS. Contrairement aux moteurs de recherche classiques qui filtrent par critères binaires, ODIS calcule un **score de compatibilité** entre une commune et le projet de vie d'une personne.

---

## 🏗️ L'Architecture du Score

![Explication de la logique de scoring](./images/Screenshot-4.png)

### Flux Global du Score (Pre-scoring vs Live-scoring)

Le score global est régi par une architecture à **Multiplicateur Transverse** :

$$\text{Score global} = \text{Adéquation besoins} \times \text{Adéquation démographique}$$

```mermaid
graph TD
    %% Offline Pipeline (Pre-scoring)
    subgraph Offline ["⚡ Pipeline de Prescoring (Offline ETL)"]
        A["Données Brutes (INSEE, RNA, SSMSI, USH, CAF, etc.)"] --> B["pipeline/prescoring.py"]
        B --> C["Calcul des Ratios & Indicateurs Métier"]
        C --> D["Scaling Min-Max [0, 1] & Bornage"]
        D --> E["Consolidation PLM (Paris, Lyon, Marseille)"]
        E --> F[("Dataset final (odis_communes.parquet)")]
    end

    %% Online Engine (Live-scoring)
    subgraph Online ["🟢 Moteur de Scoring Dynamique (Live Streamlit)"]
        G["Profil Utilisateur & Critères (SearchCriterias)"] --> H["Moteur de Scoring (app/core/scoring.py)"]
        F --> H
        
        %% Filtering
        H --> H1["Filtrage Pré-Scoring (_filter_communes)"]
        H1 --> H2{"Filtres Géographiques Cumulés"}
        
        %% Geographic filters
        H2 --> H2a["1. Périmètre principal (Département, Région, France)"]
        H2 --> H2b["2. Restriction opérationnelle J'Accueille (Optionnelle)"]
        
        H2a & H2b --> H3["Communes retenues pour l'évaluation"]
        
        %% Dynamic Calculations
        H3 --> I1["1. Matchs Thématiques (Emploi, Santé, Formations...)"]
        H3 --> I2["2. Proximité Géographique (Décroissance linéaire)"]
        H3 --> I3["3. Adéquation Démographique (Trapèze Bassin de Vie + Plancher 30%)"]
        
        %% BdV Boost on domain criteria
        I1 & I2 --> J["Boost Bassin de Vie (bdv_factor par critère)"]
        
        %% Category aggregation
        J --> K["Agrégation par Catégorie (7 Catégories Thématiques)"]
        K --> L["Score Besoins (Moyenne Pondérée des 7 Catégories)"]
        
        %% Global Multiplier
        L & I3 --> M["Multiplicateur Global : Score Besoins × Adéquation Démographique"]
        M --> N["Cutoff Map (Top 50 000 pour la Carte Interactive)"]
    end
```

---

## 📐 Déroulement du Calcul en 7 Étapes

### 1. Filtrage Pré-Scoring (`_filter_communes`)

Avant de lancer les calculs géométriques et indicateurs de scoring (très coûteux en performance), ODIS restreint la liste des communes évaluées :

* **Périmètre Géographique Principal** : Filtrage selon le choix de l'utilisateur (Département spécifique, Région, ou France métropolitaine).
* **Filtre Opérationnel J'Accueille** : Si l'utilisateur appartient à l'organisation `jaccueille` et active le filtre de restriction opérationnelle (`org_strategic_locations_filter` à `True`), les communes sont filtrées selon un double critère géographique :
  * **Maille Bassin de Vie** : Le bassin de vie de la commune doit compter au moins un contact accueillant actif (base contacts) OU au moins un prospect inscrit (base prospects).
  * **Maille Département** : La présence d'une zone stratégique dans un département identifie les bassins de vie opérationnels qui la recouvrent.
  * *Calcul* : Un **Inner Join** (intersection) de ces deux mailles détermine la liste des bassins de vie opérationnels éligibles. Toutes les communes de ces bassins sont conservées, y compris lorsqu'un bassin de vie traverse une limite départementale.
  * *Exception* : La commune actuelle de l'usager et la commune pressentie de comparaison sont systématiquement exemptées de ce filtrage pour garantir leur évaluation et comparaison dans les résultats.

---

### 2. Proximité Géographique (Distance)

Pour les communes retenues à l'étape 1, un score de distance est calculé par rapport à la localisation actuelle de l'utilisateur :

- On utilise une **décroissance linéaire** : plus la commune est proche, plus le score est élevé ($Score = 1 - \frac{distance}{distance\_max}$), avec $distance\_max = 50$ km (`max_bound` de `mob_dist_current_loc_scaled`). Les distances sont calculées en Lambert-93, entre centroïdes.
- Les deux critères de proximité (`mob_dist_current_loc_scaled` et `mob_epci_scaled`) ne sont actifs que si la recherche porte sur le département ou la région de la commune actuelle **et** qu'une fréquence de retour est indiquée.
- Leur poids est multiplié selon cette fréquence dans `get_effective_weight()` : ×3 (1 fois/semaine), ×2 (1 fois/mois), ×1 (1 fois/an), ×0 (pas d'attache). La commune actuelle elle-même est exclue de ce critère.

---

### 3. L'Adéquation Démographique (Fonction Trapézoïdale sur le Bassin de Vie) 🎯

Contrairement aux indicateurs thématiques, la taille de ville n'est pas un critère noyé dans une catégorie : c'est un **modulateur transverse d'adéquation territoriale** calculé sur la population du **Bassin de Vie (INSEE)**.

#### Pourquoi le Bassin de Vie ?
* Une commune de banlieue métropolitaine (ex: 45 000 hab. aux portes de Lyon ou Paris) évolue dans un bassin de vie de 1,5 à 12 millions d'habitants. En évaluant la population du Bassin de Vie, elle est naturellement distinguée d'une véritable petite ville autonome.
* Une commune satellite rurale (ex: 800 hab. à 10 min d'une petite ville) bénéficie du bassin d'emploi et des services de son pôle.

#### La Fonction Trapézoïdale avec Plancher Résiduel (30%) :
$$C_{\text{pop}} = 0.30 + 0.70 \times \max\left(0, \; \min\left(\frac{pop - a}{b - a}, \; 1, \; \frac{d - pop}{d - c}\right)\right)$$

* **Sur le plateau idéal $[b, c]$** : Adéquation maximale ($100\%$).
* **Entre $a$ et $b$ ou $c$ et $d$** : Rampe de tolérance progressive.
* **Hors bornes (ex: Métropole de 1,5M pour une recherche Petite Ville)** : Le score ne tombe pas à 0.0 mais au **plancher résiduel de 30%** (`DEMOGRAPHIC_MIN_FLOOR = 0.30`). Cela évite d'éteindre la carte ou de créer des trous blancs arbitraires tout en garantissant l'exclusion du Top 5.

#### Bornes de configuration (`app/config.py`) :

| Taille recherchée | Plancher $a$ | Plateau idéal $[b, c]$ (100%) | Pente haute $d$ |
| :--- | :---: | :---: | :---: |
| **🚜 Commune rurale** | $0$ | **$500$ à $3\,000$ hab.** | $8\,000$ hab. |
| **🏡 Bourg** | $2\,000$ | **$5\,000$ à $15\,000$ hab.** | $30\,000$ hab. |
| **🏘️ Petite Ville** | $10\,000$ | **$20\,000$ à $50\,000$ hab.** | $100\,000$ hab. |
| **🏙️ Ville moyenne** | $35\,000$ | **$70\,000$ à $300\,000$ hab.** | $800\,000$ hab. |

Ces populations sont celles du **Bassin de Vie**, pas de la commune.

L'utilisateur choisit une **plage** de tailles (par défaut *Bourg → Petite Ville*). `get_trapezoid_for_range()` construit alors une enveloppe unique : $a$ et $b$ viennent de la borne basse, $c$ et $d$ de la borne haute. La plage par défaut donne $[2\,000,\ 5\,000,\ 50\,000,\ 100\,000]$.

--- | :---: | :---: | :---: | :--- |
| **🚜 Commune rurale** | $0$ | **$1\,000$ à $30\,000$ hab.** | $60\,000$ hab. | Campagnes profondes, massifs et petits bourgs ruraux |
| **🏡 Bourg** | $2\,000$ | **$10\,000$ à $70\,000$ hab.** | $130\,000$ hab. | Territoires de bourgs et petites armatures (Sarlat, Dinan, Guingamp...) |
| **🏘️ Petite Ville** *(défaut)* | $10\,000$ | **$30\,000$ à $200\,000$ hab.** | $450\,000$ hab. | Sous-préfectures et préfectures (Bergerac, Aurillac, Dieppe, Albi, Périgueux...) |
| **🏙️ Ville moyenne** | $30\,000$ | **$80\,000$ à $500\,000$ hab.** | $1\,200\,000$ hab. | Agglomérations régionales (Pau, Angoulême, Bourges, Poitiers, Brest...) |

---

### 4. L'Enrichissement par le Bassin de Vie sur les Critères Métier (Boost Opportunity) 🚀

On considère qu'une commune n'est pas une île : elle bénéficie des opportunités de son **Bassin de Vie**.

Pour chaque critère thématique (Emploi, Santé, Éducation), nous appliquons une logique de **Boost non-pénalisant** :

- **Formule** : $Score = S_{commune} + (1 - S_{commune}) \times (S_{BassinDeVie} \times factor)$
- **Avantages** :
  - **Non pénalisant** : Si le bassin de vie est pauvre en services, le score local n'est pas dégradé.
  - **Bonus de proximité** : Si des opportunités existent dans le bassin de vie immédiat, elles viennent compenser le manque local.
  - **Factor** : Chaque critère a un facteur de pondération dans `scores_config.yaml` (ex: 0.5 pour le match métier, 0.8 pour les formations, 0.0 quand le critère ne vaut qu'à l'échelle de la commune) qui reflète l'accessibilité territoriale du service.

---

### 5. Le Pattern "Baseline Criteria" (Indicateurs Socles) 🛡️

ODIS intègre des **critères de référence (Baselines)** dans `scores_config.yaml`. Contrairement aux critères facultatifs qui s'activent selon les besoins de l'utilisateur, les Baselines sont **systématiquement actives** et contribuent au score global avec des poids fixes.

- **Objectif** : Garantir qu'un standard minimum de qualité territoriale (sécurité, accès aux soins de base, transports durables) soit évalué pour chaque dossier.
- **Visibilité** : Ces critères sont visibles dans les rapports détaillés et utilisés par l'IA pour justifier ses recommandations.

---

### 6. Normalisation et Agrégation des Scores 📊

1. **Échelle commune $[0, 1]$** : Tous les indicateurs du catalogue sont normalisés linéairement entre 0.0 et 1.0, soit entre des bornes fixes (`min_bound` / `max_bound`), soit entre deux quantiles (`quantile_level`) quand les bornes sont laissées vides.
2. **Score de catégorie ($S_{\text{cat}}$)** : Moyenne pondérée, ligne par ligne, des critères actifs et disponibles de la catégorie, avec les poids effectifs du profil (poids catalogue, boost organisationnel et règle de fréquence).
3. **Score Besoins ($S_{\text{besoins}}$)** : Moyenne pondérée des 7 scores de catégories disponibles selon les curseurs de l'utilisateur (`poids_emploi`, `poids_logement`, `poids_education`, `poids_inclusion`, `poids_sante`, `poids_mobilite`, `poids_territoire`).
4. **Score Global ($S_{\text{global}}$)** :
   $$S_{\text{global}} = S_{\text{besoins}} \times C_{\text{pop}}$$
   L'interface multiplie cet indice par 100 pour l'afficher sur une échelle lisible `0–100%`.

---

## 📋 Catalogue des 57 Indicateurs

Tableaux générés depuis [`app/scores_config.yaml`](./app/scores_config.yaml), qui reste la seule source de vérité : **57 critères** sur 7 catégories, dont 13 critères socles.

Colonne *Manquant* : `exclude` retire le critère du dénominateur de la commune quand la donnée est absente ; `zero` compte l'absence comme un score nul.

### 🏠 Logement & Hébergement (17 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Taux Vacance Structurelle (> 2 ans)** | `log_vac_scaled` | Pre-scoring | 1.0 | Non | 0.0 | `exclude` | Part des logements vacants depuis plus de 2 ans sur le parc total |
| **Taux de Logements Sociaux Inoccupés (Vacants ou Vides)** | `log_soc_inoc_scaled` | Pre-scoring | 3.0 | Non | 0.0 | `exclude` | Nombre de logements sociaux innocupés (vacants ou vide) sur le parc de logements sociaux |
| **Taux d'Occupation (Sous-occupation)** | `log_occup_scaled` | Pre-scoring | 1.0 | Non | 0.0 | `exclude` | Part des logements sous-occupés |
| **Loyer Moyen - Appartement (Ensemble)** | `log_loyer_moyen_appt_all_scaled` | Pre-scoring | 5.0 | Non | 0.0 | `exclude` | Loyer moyen d'annonce par m² pour tous les appartements |
| **Loyer Moyen - Appartement (T1 & T2)** | `log_loyer_moyen_appt_t1_t2_scaled` | Pre-scoring | 5.0 | Non | 0.0 | `exclude` | Loyer moyen d'annonce par m² pour les appartements T1 et T2 |
| **Loyer Moyen - Appartement (T3+)** | `log_loyer_moyen_appt_t3_p_scaled` | Pre-scoring | 5.0 | Non | 0.0 | `exclude` | Loyer moyen d'annonce par m² pour les appartements T3 et plus |
| **Loyer Moyen - Maison** | `log_loyer_moyen_house_all_scaled` | Pre-scoring | 5.0 | Non | 0.0 | `exclude` | Loyer moyen d'annonce par m² pour les maisons |
| **Location avec Intermédiation** | `heb_loc_iml_scaled` | Pre-scoring | 1.0 | Non | 0.8 | `zero` | Nombre d'associations proposant de l'intermédiation locative ou Solibail (Source RNA) |
| **Centre d'hébergement et de réinsertion sociale (CHRS)** | `heb_chrs_scaled` | Pre-scoring | 2.0 | Non | 0.5 | `zero` | Nombre de structures CHRS identifiées (Source BPE) |
| **Centre provisoire d'hébergement (CPH)** | `heb_cph_scaled` | Pre-scoring | 2.0 | Non | 0.5 | `zero` | Nombre de structures CPH identifiées (Source BPE) |
| **Centre d'accueil de demandeurs d'asile (CADA)** | `heb_cada_scaled` | Pre-scoring | 2.0 | Non | 0.5 | `zero` | Nombre de structures CADA identifiées (Source BPE) |
| **Foyer de Jeunes Travailleurs (FJT)** | `heb_fjt_scaled` | Pre-scoring | 2.0 | Non | 0.5 | `zero` | Nombre de structures FJT identifiées (Source BPE) |
| **Pensions de Famille** | `heb_pension_scaled` | Pre-scoring | 2.0 | Non | 0.5 | `zero` | Nombre de pensions de famille identifiées (Source BPE) |
| **Associations d'Hébergement Citoyen** | `heb_asso_habitant_scaled` | Pre-scoring | 2.0 | Non | 0.8 | `zero` | Nombre d'associations proposant de l'hébergement citoyen (Source RNA/RNAG) |
| **Accueillants J'Accueille dans le bassin de vie** | `heb_jaccueille_accueillants_score` | Live-scoring | 3.0 | Non | 1.0 | `zero` | Au moins un accueillant actif dans le bassin de vie (Source J'Accueille) |
| **Prospects J'Accueille dans le bassin de vie** | `heb_jaccueille_prospects_score` | Live-scoring | 2.0 | Non | 1.0 | `zero` | Au moins un prospect inscrit dans le bassin de vie (Source J'Accueille) |
| **Délai moyen Logement Social** | `log_soc_delay_scaled` | Pre-scoring | 5.0 | **Oui** | 0.0 | `exclude` | Délai moyen entre la demande et l'attribution (Source USH) |

### 💼 Emploi & Formations (9 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Match besoins et Centres de formation** | `form_match_adult1_scaled` | Live-scoring | 2.0 | Non | 0.8 | `zero` | Nombre centres de formations |
| **Match besoins et Centres de formation** | `form_match_adult2_scaled` | Live-scoring | 2.0 | Non | 0.8 | `zero` | Nombre centres de formations |
| **Déclin de la population active** | `workclass_decline_scaled` | Pre-scoring | 3.0 | **Oui** | 0.0 | `exclude` | Évolution de la population active (Source Insee) |
| **Opportunités Emploi - Adulte 1** | `met_match_adult1_scaled` | Live-scoring | 3.0 | Non | 0.5 | `zero` | Nombre d'offres d'emploi en direct pour l'adulte 1 (Source: France Travail) |
| **Tension de recrutement - Adulte 1** | `met_match_adult1_tension_scaled` | Live-scoring | 1.0 | Non | 0.0 | `zero` | Nombre d'offres signalées avec 'Manque de candidats' pour l'adulte 1 (Source: France Travail) |
| **Opportunités Emploi - Adulte 2** | `met_match_adult2_scaled` | Live-scoring | 3.0 | Non | 0.5 | `zero` | Nombre d'offres d'emploi en direct pour l'adulte 2 (Source: France Travail) |
| **Tension de recrutement - Adulte 2** | `met_match_adult2_tension_scaled` | Live-scoring | 1.0 | Non | 0.0 | `zero` | Nombre d'offres signalées avec 'Manque de candidats' pour l'adulte 2 (Source: France Travail) |
| **Offres SIAE correspondantes - Adulte 1** | `met_siae_match_adult1_scaled` | Live-scoring | 3.0 | Non | 0.5 | `zero` | Nombre d'offres en SIAE pour l'adulte 1 (Source: Les emplois de l'inclusion) |
| **Offres SIAE correspondantes - Adulte 2** | `met_siae_match_adult2_scaled` | Live-scoring | 3.0 | Non | 0.5 | `zero` | Nombre d'offres en SIAE pour l'adulte 2 (Source: Les emplois de l'inclusion) |

### 🤝 Inclusion & Solidarité (6 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Lien Social** | `inc_asso_core_scaled` | Pre-scoring | 1.0 | **Oui** | 0.8 | `zero` | Densité d'associations favorisant le lien social |
| **Accompagnement Réfugiés** | `inc_asso_refug_scaled` | Pre-scoring | 1.0 | **Oui** | 0.8 | `zero` | Densité d'associations spécialisées réfugiés (Source RNA) |
| **Densité SIAE** | `inc_siae_density_scaled` | Pre-scoring | 1.0 | **Oui** | 0.8 | `zero` | Densité de structures d'insertion (ACI, AI, EI, ETTI, EITI) |
| **Loisirs & Centres d'intérêt** | `inc_asso_add_scaled` | Live-scoring | 1.0 | Non | 1.0 | `zero` | Couverture des centres d'intérêt sélectionnés sur le Bassin de Vie |
| **Services Inclusion** | `inc_services_incl_scaled` | Live-scoring | 1.0 | Non | 0.8 | `zero` | Présence des services d'inclusion sélectionnés |
| **Associations d'Action Sociale** | `inc_asso_thematiques_scaled` | Live-scoring | 0.75 | Non | 0.8 | `zero` | Couverture des besoins d'inclusion sélectionnés par les associations d'action sociale |

### 🎓 Éducation & Famille (7 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Accueil Petite Enfance** | `edu_petite_enfance_scaled` | Pre-scoring | 3.0 | Non | 0.0 | `zero` | Nombre de places (collectif + individuel) pour 100 enfants de moins de 3 ans (Source: CAF) |
| **Ecole Maternelle** | `edu_maternelle_scaled` | Live-scoring | 2.0 | Non | 0.0 | `zero` | Présence d'une école maternelle |
| **Ecole Elémentaire** | `edu_elementaire_scaled` | Live-scoring | 2.0 | Non | 0.0 | `zero` | Présence d'une école élémentaire |
| **Collège** | `edu_college_scaled` | Live-scoring | 1.0 | Non | 0.5 | `zero` | Présence d'un collège |
| **Lycée** | `edu_lycee_scaled` | Live-scoring | 1.0 | Non | 0.8 | `zero` | Présence d'un lycée |
| **Nombre de classes à risque de fermeture** | `edu_classes_ferm_scaled` | Pre-scoring | 1.0 | Non | 0.5 | `exclude` | Nombre d'écoles avec des classes à faible effectif (< 20 élèves) |
| **Evolution Démographique Jeune** | `youth_decline_scaled` | Pre-scoring | 1.0 | Non | 0.0 | `exclude` | Evolution de la population des moins de 15 ans entre 2017 et 2023 |

### 🩺 Santé (8 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Hôpital** | `sante_hopital_scaled` | Pre-scoring | 2.0 | Non | 0.8 | `zero` | Nombre d'hôpitaux identifiés (Source BPE) |
| **Maternité** | `sante_maternite_scaled` | Pre-scoring | 2.0 | Non | 0.25 | `zero` | Nombre de maternités identifiées (Source BPE) |
| **Soutien Psychologique** | `sante_psy_scaled` | Pre-scoring | 2.0 | Non | 0.0 | `zero` | Nombre d'établissements de soutien psychologique (Source BPE) |
| **Dialyse** | `sante_dialyse_scaled` | Pre-scoring | 2.0 | Non | 0.0 | `zero` | Nombre de structures de dialyse (Source BPE) |
| **Maison de santé** | `sante_maison_sante_scaled` | Pre-scoring | 2.0 | Non | 0.0 | `zero` | Nombre de maisons de santé (Source BPE) |
| **Addictologie** | `sante_addictologie_scaled` | Pre-scoring | 2.0 | Non | 0.0 | `zero` | Nombre de centres d'addictologie (Source BPE) |
| **Santé maternelle et infantile (PMI)** | `sante_pmi_scaled` | Pre-scoring | 2.0 | Non | 0.0 | `zero` | Nombre de centres PMI (Source BPE) |
| **Accessibilité Médicale (APL)** | `sante_rdv_delay_scaled` | Pre-scoring | 2.0 | **Oui** | 0.0 | `exclude` | Indicateur d'Accessibilité Potentielle Localisée (Source DREES) |

### 🧭 Mobilité (5 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Même agglomération que la localisation actuelle** | `mob_epci_scaled` | Live-scoring | 1.0 | Non | 0.0 | `zero` |  |
| **Proximité avec la commune actuelle** | `mob_dist_current_loc_scaled` | Live-scoring | 1.0 | Non | 0.0 | `exclude` | Distance à vol d'oiseau avec la commune actuelle |
| **Présence d'une gare SNCF** | `mob_gare_scaled` | Pre-scoring | 1.0 | **Oui** | 0.0 | `zero` | Présence d'une gare ferroviaire dans la commune |
| **Densité des transports en commun** | `mob_trans_pub_density_scaled` | Live-scoring | 3.0 | **Oui** | 0.0 | `zero` | Nombre d'arrêts de transports en commun (bus, tram, métro, train) pour 1000 habitants |
| **Part des actifs effectuant leurs trajets domicile-travail sans voiture** | `mob_dur_share_scaled` | Pre-scoring | 3.0 | **Oui** | 0.5 | `exclude` | Part modale des transports domicile-travail sans voiture (Source Ecolab / RP Insee) |

### 🌳 Territoire (5 critères)

| Critère | ID YAML | Calcul | Poids | Socle | Boost BdV | Manquant | Description |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Couleur politique de l'équipe municipale** | `ter_pol_scaled` | Pre-scoring | 1.0 | **Oui** | 0.0 | `exclude` | Affiliation à un parti politique d'extrème droite |
| **Adhésion Réseau ANVITA** | `ter_anvita_scaled` | Pre-scoring | 3.0 | **Oui** | 0.0 | `zero` | Commune, EPCI, Département ou Région membre de l'ANVITA |
| **Signataire CTAI** | `ter_ctai_scaled` | Pre-scoring | 3.0 | **Oui** | 0.0 | `zero` | Commune, EPCI, Département ou Région signataire d'un Contrat territorial d'accueil et d'intégration (CTAI) |
| **Zone Stratégique** | `ter_strategic_locations_scaled` | Live-scoring | 3.0 | Non | 0.0 | `zero` | Commune située dans une zone stratégique pour l'organisation |
| **Indice de Sécurité** | `ter_insecurite_scaled` | Pre-scoring | 1.0 | **Oui** | 0.5 | `exclude` | Taux cumulé des crimes et délits pour 1000 hab. (Source SSMSI) |

---

## ⚡ Limitations de Performance (Map Cutoff) 🏁

Pour garantir une expérience utilisateur fluide sur la carte interactive Pydeck / Deck.gl (évitant le gel du navigateur avec des dizaines de milliers de polygones) :

- **Seuil** : 50 000 communes maximum (`MAX_MAP_POLYGONS` dans `app/config.py`).
- **Logique** : Seules les 50 000 meilleures communes selon le `weighted_score` sont conservées pour l'affichage cartographique.
- **Exception** : La **commune actuelle** (départ) et la **commune pressentie** sont systématiquement conservées dans le jeu de données, même si leur score est faible, afin de servir de points de repère.

> Avec 34 736 communes dans le jeu de données actuel, ce seuil n'est jamais atteint : il reste un garde-fou. L'empreinte mémoire est surtout réduite par l'élagage des colonnes avant stockage en session (`_prune_irrelevant_metrics`).
