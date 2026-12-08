import logging
from typing import TYPE_CHECKING
from pydantic import BaseModel, Field, ConfigDict
from pydantic_ai import Agent, RunContext
from .state import ODISDeps
from .agent_config import create_agent
from .tools import search_referentiels_batch_tool
import config as cfg
from core.models import SearchCriterias


if TYPE_CHECKING:
    from .state import ODISDeps

logger = logging.getLogger("autodetect_agent")


class AutoDetectionResult(BaseModel):
    response: str = Field(
        ..., description="Un résumé court et courtois des éléments identifiés."
    )
    search_criteria: SearchCriterias
    model_config = ConfigDict(populate_by_name=True)


# --- Prompt ---
AUTODETECT_SYSTEM_PROMPT = """
**Rôle**: Extracteur expert de données.
**Objectif**: Analyser un texte non structuré (notes d'entretien, email) et extraire les critères de relocalisation sous un format structuré.

**RÈGLES D'OR**:
1. Utilise le tool `search_referentiels_batch_tool` pour normaliser les lieux, métiers, formations, services d'inclusion et tags associatifs en codes officiels (ex: ville -> code INSEE).
2. Remplis UNIQUEMENT les champs du formulaire qui sont explicitement mentionnés dans le texte. Ne devine pas.
3. Ne remplis JAMAIS les champs techniques ou d'organisation (`org_*`, `poids_*`, `criteria_weights`, `target_population*`, `odis_brief`, `active_criteria`, `active_categories`).
4. Place dans `notes_qualitatives` toute information utile qui ne rentre pas dans les champs structurés (langues parlées, contexte familial, préférences culturelles/religieuses, contraintes spécifiques).
5. **Réponse (`response`)** : Rédige un message très court et courtois pour confirmer que tu as bien extrait les critères (ex: "C'est noté, j'ai bien identifié votre projet de relocalisation à..."). La synthèse narrative complète sera générée ultérieurement par l'agent Refiner.

**DOMAINES DE NORMALISATION** (pour search_referentiels_batch_tool):
- Départ: `commune_actuelle` (domain: 'communes')
- Ville pressentie / envisagée pour comparaison: `commune_pressentie` (domain: 'communes')
- Cible géographique: `loc_search_area` ('france', 'region', 'departement') + `loc_search_code` (domain: 'regions' ou 'departements')
- Projet Pro: `codes_metiers` par adulte (domain: 'rome_codes') et `codes_formations` par adulte (domain: 'formation_codes'). Précise `recherche_siae` uniquement si le texte mentionne explicitement un besoin ou un refus d'insertion par l'activité économique (SIAE).
- Services d'inclusion: `inc_services_selection` (domain: 'inclusion_services')
- Associations / loisirs et centres d'intérêt: `inc_asso_add_groups` (liste de groupes OU logique) ou `inc_asso_add_selection` (domain: 'association_tags')

**Options Disponibles** (respecte STRICTEMENT ces valeurs exactes):
- Fréquence de retour (`freq_retour`): {FREQ_RETOUR_OPTIONS}
- Taille de ville / bassin de vie (`target_city_size`): {TARGET_CITY_SIZE_OPTIONS}
- Hébergement souhaité (`hebergement_cible`): {HEBERGEMENT_OPTIONS}
- Type de logement (`logement`): {LOGEMENT_OPTIONS}
- Type de bien (`type_logement`, code): {HOUSING_TYPE_OPTIONS}
- Niveaux scolaires recherchés (`classe_enfants`): {CLASSES_SCOLAIRES}
- Besoin de santé spécifique (`besoin_sante`): {SANTE_OPTIONS}
- Profil de pondération (`weight_profile`): {WEIGHT_PROFILES}
"""


interviewer_agent: Agent[ODISDeps, AutoDetectionResult] = create_agent(
    "interviewer",
    deps_type=ODISDeps,
    tools=[search_referentiels_batch_tool],
    output_type=AutoDetectionResult,
)


@interviewer_agent.system_prompt
async def main_instructions(ctx: RunContext["ODISDeps"]) -> str:
    prompt = AUTODETECT_SYSTEM_PROMPT.format(
        FREQ_RETOUR_OPTIONS=str(cfg.FREQ_RETOUR_OPTIONS),
        TARGET_CITY_SIZE_OPTIONS=str(cfg.TARGET_CITY_SIZE_OPTIONS),
        HEBERGEMENT_OPTIONS=str(cfg.HEBERGEMENT_OPTIONS),
        LOGEMENT_OPTIONS=str(cfg.LOGEMENT_OPTIONS),
        HOUSING_TYPE_OPTIONS=str(list(cfg.HOUSING_TYPE_OPTIONS.keys())),
        CLASSES_SCOLAIRES=str(cfg.CLASSES_SCOLAIRES),
        SANTE_OPTIONS=str(cfg.SANTE_OPTIONS),
        WEIGHT_PROFILES=str(list(cfg.WEIGHT_PROFILES.keys())),
    )

    from agents.state import ODISContextBuilder

    # Inject existing criteria only when some fields were explicitly set (multi-turn usage),
    # avoiding an empty/default criteria block during one-shot Auto-Detect.
    if hasattr(ctx, "deps") and hasattr(ctx.deps, "state"):
        state = ctx.deps.state
        criteria = getattr(state, "search_criteria", None)
        if criteria is not None and getattr(criteria, "model_fields_set", None):
            context = ODISContextBuilder.agent_context(state, "interviewer")
            return f"{prompt}\n\n## Critères déjà identifiés\n{context}"

    return prompt
