import copy
import pandas as pd

import config as cfg
from core.models import CriteriaItem, Org, SearchAreaLevel, SearchCriterias
from ui.form_state import FormState, health_key, housing_key


def _app_data():
    return {
        "depcom_df": pd.DataFrame(
            {"dep_code": ["33"], "libgeo": ["Bordeaux"]}, index=["33063"]
        ),
        "rome_index": pd.DataFrame({"label": ["Développeur"]}, index=["M1805"]),
        "codformations_index": pd.DataFrame({"label": ["Informatique"]}, index=["326"]),
        "inclusion_services_index": pd.DataFrame(
            {"label": ["Français"]}, index=["fle"]
        ),
        "waldec_index": pd.DataFrame({"label": ["Culture"]}, index=["006030"]),
        "commune_names": {},
    }


def test_initialize_uses_widget_keys_without_unprefixed_mirrors():
    state = {}
    FormState(state).initialize(cfg.DEMO_DATA_DEFAULT)

    assert state["ui_commune"] is None
    assert "departement_actuel" not in state
    assert "commune_actuelle" not in state
    assert "demo_data" not in state
    assert state[housing_key("Location avec Intermédiation")] is False


def test_hydrate_and_collect_use_one_canonical_value_per_composite():
    state = {"org": None}
    form = FormState(state)
    form.initialize(cfg.DEMO_DATA_DEFAULT)
    form.hydrate(
        SearchCriterias(
            commune_actuelle=CriteriaItem(code="33063", label="Bordeaux"),
            loc_search_area="departement",
            loc_search_code=["33"],
            nb_adultes=1,
            codes_metiers=[[CriteriaItem(code="M1805", label="Développeur")]],
            codes_formations=[[CriteriaItem(code="326", label="Informatique")]],
            hebergement_cible=["Chez l'habitant"],
            besoin_sante=["Maternité"],
            inc_services_selection=[CriteriaItem(code="fle", label="Français")],
            inc_asso_add_selection=[CriteriaItem(code="chant choral", label="Chant choral")],
        ),
        app_data=_app_data(),
    )

    assert "ui_hebergement_cible" not in state
    assert "ui_besoin_sante" not in state
    assert "ui_inc_services_selection" not in state
    assert "ui_inc_asso_add_selection" not in state
    assert state[housing_key("Chez l'habitant")] is True
    assert state[health_key("Maternité")] is True

    criteria = form.collect(_app_data())
    assert criteria.hebergement_cible == ["Chez l'habitant"]
    assert criteria.besoin_sante == ["Maternité"]
    assert criteria.codes_metiers[0][0].code == "M1805"
    assert criteria.inc_services_selection[0].code == "fle"
    assert criteria.inc_asso_add_selection[0].code == "chant choral"


def test_filter_legacy_waldec_codes_warns_and_drops(caplog):
    state = {"org": None}
    form = FormState(state)
    form.initialize(cfg.DEMO_DATA_DEFAULT)
    with caplog.at_level("WARNING"):
        form.hydrate(
            {
                "inc_asso_add_selection": [
                    {"code": "006030", "label": "Chant"},
                    {"code": "011075", "label": "Sport"},
                    {"code": "volley ball", "label": "Volley ball"},
                    {"code": "asso_sport", "label": "Club sportif"},
                ]
            },
            overwrite=True,
        )

    assert state["ui_inc_asso_add_selection_raw"] == ["volley ball", "asso_sport"]
    assert "006030" in caplog.text
    assert "011075" in caplog.text


def test_named_weight_profile_is_derived_without_expert_flag():
    state = {}
    form = FormState(state)
    form.hydrate({"weight_profile": "Famille"}, overwrite=True, exclude_unset=False)

    assert state["ui_weight_profile"] == "Famille"
    assert state["ui_poids_education"] == 1.0
    assert "ui_expert_weights" not in state


def test_prepare_editor_restores_active_commune_and_preserves_unsaved_draft():
    state = {"org": None}
    app_data = _app_data()
    app_data["depcom_df"] = pd.DataFrame(
        {
            "dep_code": ["33", "75"],
            "libgeo": ["Bordeaux", "Paris"],
        },
        index=["33063", "75056"],
    )
    criteria = SearchCriterias(
        commune_actuelle=CriteriaItem(code="75056", label="Paris"),
        loc_search_area="departement",
        loc_search_code=["75"],
        nb_adultes=2,
    )
    form = FormState(state)

    assert form.prepare_editor(
        criteria,
        source_hash=criteria.compute_hash(),
        app_data=app_data,
    )
    assert state["ui_commune"] == "75056"
    assert state["ui_nb_adultes"] == 2

    # A dialog may be closed and reopened before a new search is launched.
    # Keep that user draft instead of injecting the previous active criteria.
    state["ui_nb_adultes"] = 3
    assert not form.prepare_editor(
        criteria,
        source_hash=criteria.compute_hash(),
        app_data=app_data,
    )
    assert state["ui_nb_adultes"] == 3

    newer_criteria = criteria.model_copy(update={"nb_adultes": 1})
    assert form.prepare_editor(
        newer_criteria,
        source_hash=newer_criteria.compute_hash(),
        app_data=app_data,
    )
    assert state["ui_nb_adultes"] == 1


def test_org_defaults_applied_to_form_state():
    test_org = Org(
        id="test_org",
        name="Test Org",
        zone_type="departement",
        default_zones=["33", "75"],
        defaults={
            "hebergement_cible": ["Chez l'habitant"],
            "org_strategic_locations_filter": True,
        },
    )
    defaults = copy.deepcopy(cfg.DEMO_DATA_DEFAULT)
    state = {"org": test_org}

    # Simulate apply_logged_in_org_defaults with org active
    st_mock = state
    defaults["org_context"] = test_org.id
    defaults["org_strategic_locations"] = test_org.default_zones
    defaults["org_strategic_locations_type"] = test_org.zone_type
    for key, val in test_org.defaults.items():
        defaults[key] = val

    form = FormState(st_mock)
    form.initialize(defaults)
    assert st_mock.get("ui_org_strategic_locations_filter") is True


def test_long_term_housing_checkboxes_and_cada_cph_hidden():
    from ui.form_state import long_term_housing_key

    # 1. Verify CADA and CPH are not in active HEBERGEMENT_OPTIONS
    assert (
        "Centre d'accueil de demandeurs d'asile (CADA)" not in cfg.HEBERGEMENT_OPTIONS
    )
    assert "Centre provisoire d'hébergement (CPH)" not in cfg.HEBERGEMENT_OPTIONS

    # 2. Test hydration and collection of long-term housing checkboxes
    state = {}
    form = FormState(state)
    form.hydrate({"logement": ["Location", "Logement Social"]}, overwrite=True)

    assert state[long_term_housing_key("Location")] is True
    assert state[long_term_housing_key("Logement Social")] is True
    assert form.selected_long_term_housing() == ["Location", "Logement Social"]


def test_get_location_validation_errors():
    # 1. Empty state: both departure and search zone missing
    state = {}
    form = FormState(state)
    errors = form.get_location_validation_errors()
    assert len(errors) == 2
    assert "Point de départ" in errors[0]
    assert "Zone de recherche" in errors[1]

    # 2. Departure complete (commune), but search zone empty
    state["ui_commune"] = "33063"
    errors = form.get_location_validation_errors()
    assert len(errors) == 1
    assert "Zone de recherche" in errors[0]

    # 3. Departure complete + France entière via SearchAreaLevel
    state["ui_loc_search_area"] = SearchAreaLevel.FRANCE
    assert form.get_location_validation_errors() == []

    # 4. Departure complete + region selected
    state["ui_loc_search_area"] = SearchAreaLevel.REGION
    state["ui_mobility_region"] = ["75"]
    assert form.get_location_validation_errors() == []

    # 5. Region selected but region list empty -> error
    state["ui_mobility_region"] = []
    errors = form.get_location_validation_errors()
    assert len(errors) == 1
    assert "Zone de recherche" in errors[0]

    # 6. Departure complete + department selected WITHOUT region -> VALID!
    state["ui_loc_search_area"] = SearchAreaLevel.DEPARTEMENT
    state["ui_mobility_region"] = []
    state["ui_mobility_dept"] = ["33"]
    assert form.get_location_validation_errors() == []

    # 7. Department mode but department list empty -> error
    state["ui_mobility_dept"] = []
    errors = form.get_location_validation_errors()
    assert len(errors) == 1
    assert "Zone de recherche" in errors[0]

    # 8. Departure missing commune again
    state["ui_commune"] = None
    state["ui_loc_search_area"] = SearchAreaLevel.FRANCE
    errors = form.get_location_validation_errors()
    assert len(errors) == 1
    assert "Point de départ" in errors[0]


def test_unvisited_form_steps_fallback_to_defaults():
    # If the user only fills step 1 and clicks 'Passer aux résultats',
    # unvisited checkbox groups should fall back to cfg.DEMO_DATA_DEFAULT values.
    state = {
        "ui_commune": "33063",
        "ui_loc_search_area": SearchAreaLevel.FRANCE,
    }
    form = FormState(state)
    assert form.selected_long_term_housing() == ["Location"]
    assert form.selected_housing() == []
    assert form.selected_health() == []

    criteria = form.collect(_app_data())
    assert criteria.logement == ["Location"]
    assert criteria.nb_adultes == 1
    assert criteria.nb_enfants == 0


def test_jaccueille_selected_housing_always_includes_chez_l_habitant():
    org = Org(id="jaccueille", name="J'Accueille")
    state = {"org": org}
    form = FormState(state)
    assert "Chez l'habitant" in form.selected_housing()


def test_render_housing_form_masks_chez_l_habitant_for_jaccueille():
    from unittest.mock import MagicMock, patch
    from app.ui.forms import render_housing_form

    org = Org(id="jaccueille", name="J'Accueille")
    state = {"org": org}
    rendered_checkboxes = []

    def mock_checkbox(label, **kwargs):
        rendered_checkboxes.append(label)
        return False

    with (
        patch("app.ui.forms.st.session_state", state),
        patch("app.ui.forms.st.columns", return_value=[MagicMock(), MagicMock()]),
        patch("app.ui.forms.st.markdown"),
        patch("app.ui.forms.st.checkbox", side_effect=mock_checkbox),
    ):
        render_housing_form()

    assert "Chez l'habitant" not in rendered_checkboxes
    assert state[housing_key("Chez l'habitant")] is True


def test_render_housing_form_shows_chez_l_habitant_for_other_orgs():
    from unittest.mock import MagicMock, patch
    from app.ui.forms import render_housing_form

    org = Org(id="autre_org", name="Autre")
    state = {"org": org}
    rendered_checkboxes = []

    def mock_checkbox(label, **kwargs):
        rendered_checkboxes.append(label)
        return False

    with (
        patch("app.ui.forms.st.session_state", state),
        patch("app.ui.forms.st.columns", return_value=[MagicMock(), MagicMock()]),
        patch("app.ui.forms.st.markdown"),
        patch("app.ui.forms.st.checkbox", side_effect=mock_checkbox),
    ):
        render_housing_form()

    assert "Chez l'habitant" in rendered_checkboxes


def test_association_tag_groups_round_trip():
    """Structured association search groups preserve OR grouping and sync flat selection."""
    from core.models import AssociationSearchGroup

    state = {}
    form = FormState(state)
    criteria = SearchCriterias(
        commune_actuelle=CriteriaItem(code="33063", label="Bordeaux"),
        inc_asso_add_groups=[
            AssociationSearchGroup(tags=["afghanistan", "culture afghane"]),
            AssociationSearchGroup(tags=["volley ball"]),
        ],
    )
    form.hydrate(criteria, app_data=_app_data(), overwrite=True)

    assert state["ui_inc_asso_add_groups_raw"] == [
        ["afghanistan", "culture afghane"],
        ["volley ball"],
    ]
    assert state["ui_inc_asso_add_selection_raw"] == [
        "afghanistan",
        "culture afghane",
        "volley ball",
    ]

    collected = form.collect(_app_data())
    assert len(collected.inc_asso_add_groups) == 2
    assert [t.code for t in collected.inc_asso_add_groups[0].tags] == [
        "afghanistan",
        "culture afghane",
    ]
    assert [t.code for t in collected.inc_asso_add_groups[1].tags] == ["volley ball"]
    assert [t.code for t in collected.inc_asso_add_selection] == [
        "afghanistan",
        "culture afghane",
        "volley ball",
    ]


def test_autodetect_hydration_preserves_org_defaults_and_weight_profile():
    """LLM-emitted default org/weight fields must not overwrite org defaults or profile."""
    from ui.form_state import AUTODETECT_ALLOWED_FIELDS

    state = {
        "ui_org_strategic_locations": ["33", "69"],
        "ui_org_strategic_locations_type": "departement",
        "ui_org_strategic_locations_filter": True,
        "ui_freq_retour": "1 fois/mois",
        "ui_target_city_size_range": ("🏡 Bourg", "🏘️ Petite Ville"),
    }
    form = FormState(state)

    # Simulate an LLM filling schema defaults alongside extracted criteria
    extracted = SearchCriterias(
        commune_actuelle=CriteriaItem(code="33063", label="Bordeaux"),
        weight_profile="Famille",
        poids_emploi=0.0,
        poids_logement=0.0,
        poids_education=0.0,
        org_strategic_locations=[],
        org_strategic_locations_filter=False,
    )
    form.hydrate(
        extracted,
        app_data=_app_data(),
        overwrite=True,
        allowed_fields=AUTODETECT_ALLOWED_FIELDS,
    )

    assert state["ui_commune"] == "33063"
    assert state["ui_org_strategic_locations"] == ["33", "69"]
    assert state["ui_org_strategic_locations_filter"] is True
    assert state["ui_weight_profile"] == "Famille"
    assert state["ui_poids_education"] == 1.0
    assert state["ui_poids_logement"] == 1.0


def test_hydrate_sanitizes_invalid_llm_enum_and_slider_values():
    """Invalid freq_retour, target_city_size, classe_enfants, and counts never break widgets."""
    from ui.form_state import AUTODETECT_ALLOWED_FIELDS

    state = {
        "ui_freq_retour": "1 fois/mois",
        "ui_target_city_size_range": ("🏡 Bourg", "🏘️ Petite Ville"),
    }
    form = FormState(state)

    # 1. Emoji-stripped city size resolves cleanly; invalid freq_retour & classe_enfants are skipped
    extracted = SearchCriterias(
        nb_adultes=4,
        nb_enfants=9,
        freq_retour="2 fois par mois",
        target_city_size=["Petite Ville"],
        classe_enfants=["Maternelle", "Université"],
    )
    form.hydrate(
        extracted,
        app_data=_app_data(),
        overwrite=True,
        allowed_fields=AUTODETECT_ALLOWED_FIELDS,
    )

    assert state["ui_nb_adultes"] == 2
    assert state["ui_nb_enfants"] == 5
    assert state["ui_freq_retour"] == "1 fois/mois"
    assert state["ui_target_city_size_range"] == (
        "🏘️ Petite Ville",
        "🏘️ Petite Ville",
    )
    assert state["ui_classe_enfant_0"] == "Maternelle"
    assert "ui_classe_enfant_1" not in state

    # 2. Completely unknown city size is ignored instead of crashing st.select_slider
    extracted_bad_size = SearchCriterias(target_city_size=["Mégalopole"])
    form.hydrate(
        extracted_bad_size,
        app_data=_app_data(),
        overwrite=True,
        allowed_fields=AUTODETECT_ALLOWED_FIELDS,
    )
    assert state["ui_target_city_size_range"] == (
        "🏘️ Petite Ville",
        "🏘️ Petite Ville",
    )
