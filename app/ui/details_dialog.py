import logging
from typing import List, Optional, Any, Tuple
import pandas as pd
import streamlit as st

import config as cfg
from core.models import (
    CommuneResult,
    CommuneScoreDetail,
    AssociationDetail,
    AssociationFullDetail,
    InclusionServiceDetail,
    InterestSearchGroupResult,
    JobOfferDetail,
)
from core.scoring import _format_kpi_value
from core.enrichment_status import EnrichmentStatus
from core.postscoring import sync_commune_data
from utils.data_loader import fetch_salesforce_jaccueille_bdv
from agents.utils import odis_get_bg_result
from ui.dialog_state import clear_dialog
from ui import ui_telemetry

logger = logging.getLogger("ui.details_dialog")


def _on_details_dialog_dismiss():
    clear_dialog(st.session_state, "active_details_index")


def _enrichment_status_for_city(
    h: Optional[str], status_key: str, codgeo: str
) -> Optional[str]:
    if not h:
        return None
    bg_res = odis_get_bg_result(h)
    if not isinstance(bg_res, dict):
        return None
    status_data = bg_res.get(status_key, {}).get(str(codgeo))
    return status_data.get("status") if isinstance(status_data, dict) else None


def _should_poll_enrichment(h: Optional[str], status_key: str, codgeo: str) -> bool:
    """Only run a timed fragment while a task is genuinely non-terminal."""
    if st.session_state.get("immutable_shared_snapshot"):
        return False
    status = _enrichment_status_for_city(h, status_key, codgeo)
    return status is None or status == EnrichmentStatus.PENDING.value


def _get_jaccueille_salesforce_urls(
    commune: CommuneResult,
) -> Tuple[Optional[str], Optional[str]]:
    """Returns (acc_url, prosp_url) if org_context == 'jaccueille', else (None, None)."""
    org_is_jaccueille = False
    org = st.session_state.get("org")
    if org:
        if isinstance(org, dict):
            org_id = org.get("id")
        elif hasattr(org, "id"):
            org_id = org.id
        else:
            org_id = str(org)
        if str(org_id).lower() == "jaccueille":
            org_is_jaccueille = True

    cfg_obj = st.session_state.get("config")
    if cfg_obj and getattr(cfg_obj, "org_context", None) == "jaccueille":
        org_is_jaccueille = True

    if not org_is_jaccueille:
        return None, None

    df_bdv = fetch_salesforce_jaccueille_bdv()
    bdv_code = (
        commune.codgeo_bdv
        or getattr(commune.territoire, "bassin_de_vie", None)
        or commune.codgeo
    )

    codes_postaux = []
    if not df_bdv.empty and "bassin_de_vie" in df_bdv.columns:
        row = df_bdv[df_bdv["bassin_de_vie"] == str(bdv_code)]
        if not row.empty:
            r = row.iloc[0]
            cp_json = r.get("codes_postaux")
            if cp_json:
                try:
                    import json

                    codes_postaux = (
                        json.loads(cp_json) if isinstance(cp_json, str) else cp_json
                    )
                except Exception as e:
                    logger.warning(
                        "Error parsing codes_postaux JSON for J'Accueille SF link: %s",
                        e,
                    )

    cp_param = ",".join(str(cp) for cp in codes_postaux) if codes_postaux else ""
    acc_report_base = cfg.SF_REPORT_ACCUEILLANTS_URL
    prosp_report_base = cfg.SF_REPORT_PROSPECTS_URL

    acc_url = f"{acc_report_base}?fv0={cp_param}" if cp_param else acc_report_base
    prosp_url = f"{prosp_report_base}?fv0={cp_param}" if cp_param else prosp_report_base
    return acc_url, prosp_url


def render_jaccueille_housing_info(commune: CommuneResult):
    """
    Renders J'Accueille hosts & prospects counts with report links if org_context == 'jaccueille'.
    """
    acc_url, prosp_url = _get_jaccueille_salesforce_urls(commune)
    if not acc_url and not prosp_url:
        return

    housing_data = commune.housing
    j_count = (
        int(housing_data.host_count) if housing_data and housing_data.host_count else 0
    )

    df_bdv = fetch_salesforce_jaccueille_bdv()
    bdv_code = (
        commune.codgeo_bdv
        or getattr(commune.territoire, "bassin_de_vie", None)
        or commune.codgeo
    )
    lead_count = 0
    contact_count = j_count
    if not df_bdv.empty and "bassin_de_vie" in df_bdv.columns:
        row = df_bdv[df_bdv["bassin_de_vie"] == str(bdv_code)]
        if not row.empty:
            r = row.iloc[0]
            if "contact_count" in r and pd.notna(r["contact_count"]):
                contact_count = int(r["contact_count"])
            if "lead_count" in r and pd.notna(r["lead_count"]):
                lead_count = int(r["lead_count"])

    if contact_count == 0 and lead_count == 0:
        return

    st.info(
        f"**{contact_count} accueillants** J'Accueille dans le bassin de vie ([voir la liste sur Salesforce]({acc_url}))  \n"
        f"**{lead_count} prospects** J'Accueille dans le bassin de vie ([voir la liste sur Salesforce]({prosp_url}))"
    )


def _hydrate_inclusion_from_bg_store(commune: CommuneResult, h: Optional[str]) -> bool:
    """Sync available association and DI service payloads into ``commune.inclusion``."""
    if not h:
        return False
    bg_res = odis_get_bg_result(h)
    if not isinstance(bg_res, dict):
        return False

    inc_data = commune.inclusion
    updated = False

    has_asso_data = bool(
        inc_data.asso_inclusion_list_by_cat
        or inc_data.asso_centres_interet_groups
        or inc_data.asso_refugee_list
    )
    if not has_asso_data and "enrichment" in bg_res:
        enrich_data = bg_res["enrichment"].get(str(commune.codgeo))
        if enrich_data:
            inc_data.asso_refugee_list = [
                AssociationDetail.model_validate(a)
                for a in enrich_data.get("refugee", [])
            ]
            inc_data.asso_refugee_count = len(inc_data.asso_refugee_list)
            raw_inclusion = enrich_data.get("inclusion", {})
            inc_data.asso_inclusion_list_by_cat = {
                cat: [AssociationDetail.model_validate(a) for a in asso_list]
                for cat, asso_list in raw_inclusion.items()
            }
            inc_data.asso_inclusion_count = sum(
                len(items) for items in inc_data.asso_inclusion_list_by_cat.values()
            )
            inc_data.asso_centres_interet_groups = [
                InterestSearchGroupResult.model_validate(g)
                for g in enrich_data.get("centres_interet_groups", [])
            ]
            inc_data.asso_centres_interet_count = sum(
                len(g.associations) for g in inc_data.asso_centres_interet_groups
            )
            updated = True

    if not inc_data.services_detailed and "inclusion_services_enrichment" in bg_res:
        incl_services_data = bg_res["inclusion_services_enrichment"].get(
            str(commune.codgeo)
        )
        if incl_services_data:
            inc_data.services_detailed = {
                cat: [InclusionServiceDetail.model_validate(s) for s in svc_list]
                for cat, svc_list in incl_services_data.items()
            }
            updated = True

    return updated


_REFUGEE_DEFAULT_DISPLAY_LIMIT = 10


def _toggle_refugee_show_all(state_key: str) -> None:
    """Toggle full-list display state for BDV refugee associations."""
    st.session_state[state_key] = not bool(st.session_state.get(state_key, False))


def _render_refugee_associations_expander(
    refugee_list: List[AssociationDetail],
    *,
    cod_key: str,
    label_prefix: str = "Structures référencées",
    default_limit: int = _REFUGEE_DEFAULT_DISPLAY_LIMIT,
) -> None:
    """Render Top-10 refugee associations by default with an on-demand expand button."""
    total = len(refugee_list)
    state_key = f"odis_show_all_refugee_{cod_key}"
    show_all = bool(st.session_state.get(state_key, False))
    visible = (
        refugee_list
        if show_all or total <= default_limit
        else refugee_list[:default_limit]
    )
    if total > len(visible):
        header = f"{label_prefix} ({len(visible)} affichées sur {total} dans le BDV)"
    else:
        header = f"{label_prefix} ({total})"

    with st.expander(header, expanded=show_all):
        for idx, asso in enumerate(visible):
            _render_association_entry(asso, key_prefix=f"ref_{cod_key}_{idx}")
        if total > default_limit:
            btn_label = (
                f"Réduire à {default_limit} associations"
                if show_all
                else f"Afficher toutes les associations ({total})"
            )
            st.button(
                btn_label,
                key=f"{state_key}_btn",
                on_click=_toggle_refugee_show_all,
                args=(state_key,),
            )


@st.cache_data(ttl=3600, max_entries=256, show_spinner=False)
def _load_association_full_detail(
    association_id: str, codgeo: str = ""
) -> Optional[dict]:
    """Fetch and cache full RNA V6 association details from BigQuery on demand.

    Args:
        association_id: Canonical association ID (RNA ``W...`` or ``AMALIA:...``).
        codgeo: Optional commune INSEE code to prefer the local establishment.

    Returns:
        Raw BigQuery record dict, or ``None`` if unavailable.
    """
    from services.mcp_server import get_rna_rag_service

    svc = get_rna_rag_service()
    if svc is None:
        logger.warning(
            "RNARagService unavailable while loading association detail for %s",
            association_id,
        )
        return None
    try:
        return svc.get_association_detail(association_id, codgeo=codgeo or None)
    except Exception as exc:
        logger.warning(
            "Failed to load association detail for %s from BigQuery: %s",
            association_id,
            exc,
        )
        return None


def _render_association_popover_body(
    asso: AssociationDetail, full: Optional[AssociationFullDetail]
) -> None:
    """Render structured association details inside the lazy popover."""
    title = (full.name if full and full.name else asso.name) or asso.id
    etab = full.nom_etablissement if full else asso.nom_etablissement
    st.markdown(f"**{title}**")
    if etab:
        role = " (siège)" if (full and full.is_siege) else ""
        st.caption(f"Établissement : {etab}{role}")

    commune = (full.commune_nom if full else None) or asso.commune_nom
    cp = full.code_postal if full else None
    bdv = full.bdv_libelle if full else None
    loc_parts = [
        p
        for p in [
            f"{cp} {commune}".strip() if cp and commune else commune,
            f"Bassin de vie {bdv}" if bdv else None,
        ]
        if p
    ]
    if loc_parts:
        st.caption(f":material/location_on: {' · '.join(loc_parts)}")

    objet = (full.objet if full and full.objet else None) or asso.description
    if objet:
        st.markdown(objet)

    tags = (full.tags_normalises if full and full.tags_normalises else None) or list(
        asso.matched_tags or []
    )
    if tags:
        st.caption("Tags")
        st.markdown(" ".join(f":gray-badge[{tg}]" for tg in tags))

    if full and full.thematiques:
        st.caption("Thématiques d'inclusion")
        st.markdown(" ".join(f":blue-badge[{th}]" for th in full.thematiques))

    if full and full.publics_cibles:
        st.caption(f"Publics cibles : {', '.join(full.publics_cibles)}")

    meta_parts: list[str] = []
    if asso.id:
        meta_parts.append(f"ID : `{asso.id}`")
    if full and full.siret:
        meta_parts.append(f"SIRET : `{full.siret}`")
    elif full and full.siren:
        meta_parts.append(f"SIREN : `{full.siren}`")
    date_decla = (full.date_decla if full else None) or asso.date_decla
    if date_decla:
        meta_parts.append(f"Déclaration : {date_decla}")
    if full and full.perimetre_action:
        meta_parts.append(f"Périmètre : {full.perimetre_action}")
    if full and full.accueil_direct_public is True:
        meta_parts.append("Accueil direct du public")
    if full and full.libelle_naf:
        meta_parts.append(f"NAF : {full.libelle_naf}")
    if meta_parts:
        st.divider()
        st.caption(" · ".join(meta_parts))


def _render_association_entry(
    asso: AssociationDetail,
    *,
    key_prefix: str = "asso",
    show_matched_tags: bool = False,
) -> None:
    """Render one association row with location badge, antenne, tags, and lazy detail popover."""
    if asso.is_same_commune is True:
        pill = ":blue-badge[Sur place]"
    elif asso.commune_nom:
        pill = f":gray-badge[{asso.commune_nom}]"
    else:
        pill = ""

    display_name = (
        f"{asso.name[:67].rstrip()}…" if len(asso.name) > 70 else asso.name
    )
    etab_part = f" — *{asso.nom_etablissement}*" if asso.nom_etablissement else ""
    tags_part = (
        " " + " ".join(f":gray-badge[{tg}]" for tg in asso.matched_tags)
        if show_matched_tags and asso.matched_tags
        else ""
    )

    col_title, col_actions = st.columns([8, 4], vertical_alignment="top")
    with col_title:
        st.markdown(f"• **{display_name}**{etab_part}{tags_part}")
    with col_actions:
        with st.container(
            horizontal=True,
            horizontal_alignment="right",
            vertical_alignment="center",
        ):
            if pill:
                st.markdown(pill, width="content")
            pop = st.popover(
                "Fiche",
                icon=":material/info:",
                type="tertiary",
                key=f"asso_pop_{key_prefix}_{asso.id}",
                on_change="rerun",
            )
            with pop:
                if pop.open:
                    raw = _load_association_full_detail(asso.id, asso.codgeo or "")
                    full = AssociationFullDetail.model_validate(raw) if raw else None
                    _render_association_popover_body(asso, full)

    if asso.description:
        st.caption(f"&nbsp;&nbsp;&nbsp;&nbsp;{asso.description}")


def _build_deduped_di_structures(
    services_detailed: dict[str, List[InclusionServiceDetail]],
) -> dict[str, List[dict]]:
    """Group DI structures by thematic with global cross-expander deduplication."""
    seen_struct_keys: set[str] = set()
    grouped_structs: dict[str, List[dict]] = {}

    for thematique, services in sorted(services_detailed.items()):
        if not services:
            continue
        struct_map: dict[str, dict] = {}
        for srv in services:
            struct_key = srv.structure_id or srv.nom_structure or srv.name
            if struct_key in seen_struct_keys:
                continue
            if struct_key not in struct_map:
                struct_map[struct_key] = {
                    "nom": (srv.nom_structure or srv.name).title(),
                    "presentation_structure": getattr(
                        srv, "presentation_structure", None
                    )
                    or "",
                    "lien_source": srv.lien_source,
                    "distance_km": getattr(srv, "distance_km", None),
                    "commune_nom": getattr(srv, "commune_nom", "") or "",
                    "is_same_commune": getattr(srv, "is_same_commune", None),
                    "services": [],
                }
            else:
                srv_same = getattr(srv, "is_same_commune", None)
                srv_dist = getattr(srv, "distance_km", None)
                curr_same = struct_map[struct_key].get("is_same_commune")
                curr_dist = struct_map[struct_key].get("distance_km")
                # Prefer an on-site delivery over a neighboring one, then shortest distance
                is_closer = (
                    (srv_same is True and curr_same is not True)
                    or (
                        srv_dist is not None
                        and (curr_dist is None or srv_dist < curr_dist)
                        and not (curr_same is True and srv_same is not True)
                    )
                )
                if is_closer:
                    struct_map[struct_key]["distance_km"] = srv_dist
                    struct_map[struct_key]["commune_nom"] = (
                        getattr(srv, "commune_nom", "") or ""
                    )
                    struct_map[struct_key]["is_same_commune"] = srv_same

            svc_label = srv.name
            if svc_label and not any(
                item["name"] == svc_label.capitalize()
                for item in struct_map[struct_key]["services"]
            ):
                struct_map[struct_key]["services"].append(
                    {
                        "name": svc_label.capitalize(),
                        "description": srv.description or "",
                    }
                )

        if not struct_map:
            continue
        seen_struct_keys.update(struct_map.keys())
        grouped_structs[thematique] = sorted(
            struct_map.values(),
            key=lambda item: (
                0 if item.get("is_same_commune") is True else 1,
                item["distance_km"]
                if item.get("distance_km") is not None
                else 999,
                item["nom"],
            ),
        )
    return grouped_structs


def _render_di_structure_entry(struct_data: dict) -> None:
    """Render one Data Inclusion structure row and its child services."""
    url_part = (
        f" [↗ Fiche]({struct_data['lien_source']})"
        if struct_data.get("lien_source")
        else ""
    )
    dist_val = struct_data.get("distance_km")
    commune_val = struct_data.get("commune_nom")
    is_same = struct_data.get("is_same_commune")
    if is_same is True or dist_val == 0:
        pill = " :blue-badge[Sur place]"
    elif dist_val is not None:
        pill = (
            f" :gray-badge[{commune_val} · {dist_val} km]"
            if commune_val
            else f" :gray-badge[{dist_val} km]"
        )
    else:
        pill = f" :gray-badge[{commune_val}]" if commune_val else ""

    header_text = f"• **{struct_data['nom']}**{pill}{url_part}"
    if struct_data.get("presentation_structure"):
        st.markdown(header_text, help=struct_data["presentation_structure"])
    else:
        st.markdown(header_text)

    for service in struct_data.get("services", []):
        if service.get("description"):
            st.caption(
                f"&nbsp;&nbsp;&nbsp;&nbsp;└ {service['name']}",
                help=service["description"],
            )
        else:
            st.caption(f"&nbsp;&nbsp;&nbsp;&nbsp;└ {service['name']}")


def render_inclusion_guichet_unique(commune: CommuneResult, h: Optional[str]) -> None:
    """Render Lot 2 Guichet Unique view: Action sociale, Réfugiés BDV, and Recherches."""
    if _hydrate_inclusion_from_bg_store(commune, h):
        st.rerun()

    inc_data = commune.inclusion
    bg_res = odis_get_bg_result(h) if h else None
    is_snapshot = bool(st.session_state.get("immutable_shared_snapshot"))
    svc_status = _enrichment_status_for_city(
        h, "inclusion_services_status", commune.codgeo
    )
    asso_status = _enrichment_status_for_city(
        h, "association_enrichment_status", commune.codgeo
    )

    # 1. Guichet Unique Action sociale (Services DI + Associations V6 par sous-thématique)
    st.markdown("##### Action sociale — Guichet unique")
    di_by_theme = (
        _build_deduped_di_structures(inc_data.services_detailed)
        if inc_data.services_detailed
        else {}
    )
    assos_by_theme = inc_data.asso_inclusion_list_by_cat or {}
    all_themes = sorted(set(di_by_theme.keys()) | set(assos_by_theme.keys()))

    if all_themes:
        for t_idx, thematique in enumerate(all_themes):
            di_structs = di_by_theme.get(thematique, [])
            assos_list = assos_by_theme.get(thematique, [])
            total_count = len(di_structs) + len(assos_list)
            if total_count == 0:
                continue
            with st.expander(f"{thematique} ({total_count})", expanded=False):
                if di_structs:
                    st.caption("**Services & Structures (Data·Inclusion)**")
                    for struct_data in di_structs:
                        _render_di_structure_entry(struct_data)
                if assos_list:
                    if di_structs:
                        st.divider()
                    st.caption("**Associations locales**")
                    for idx, asso in enumerate(assos_list):
                        _render_association_entry(
                            asso, key_prefix=f"inc_{commune.codgeo}_{t_idx}_{idx}"
                        )
    elif inc_data.services_grouped:
        for thematique, names in sorted(inc_data.services_grouped.items()):
            items = sorted({name for name in names if pd.notna(name)})
            if items:
                with st.expander(f"{thematique} ({len(items)})", expanded=False):
                    for name in items:
                        st.markdown(f"- {name}")
    elif is_snapshot:
        st.caption("Services et associations non inclus dans cet instantané partagé.")
    elif h and (
        svc_status in {None, EnrichmentStatus.PENDING.value}
        or asso_status in {None, EnrichmentStatus.PENDING.value}
        or not isinstance(bg_res, dict)
    ):
        st.caption("Recherche des services et associations en cours…")
    else:
        st.caption(
            "Aucun service ni association thématique identifié pour les besoins sélectionnés."
        )

    # 2. Associations — Intégration des réfugiés (Bassin de Vie, Top 10 par défaut + bouton)
    st.markdown("##### Intégration des réfugiés (Bassin de Vie)")
    if inc_data.asso_refugee_list:
        _render_refugee_associations_expander(
            inc_data.asso_refugee_list,
            cod_key=f"{commune.codgeo}_v6",
            label_prefix="Structures référencées",
        )
    elif h and asso_status in {None, EnrichmentStatus.PENDING.value} and not is_snapshot:
        st.caption("Chargement des associations réfugiés…")
    else:
        st.caption("Aucune association dédiée répertoriée dans le Bassin de Vie.")

    # 3. Besoins spécifiques et centres d'intérêt (1 expander par Recherche structurée)
    st.markdown("##### Besoins spécifiques & centres d'intérêt")
    if inc_data.asso_centres_interet_groups:
        for g_idx, grp in enumerate(inc_data.asso_centres_interet_groups):
            if grp.total_bdv_count > len(grp.associations):
                header = (
                    f"{grp.label} ({len(grp.associations)} affichées "
                    f"sur {grp.total_bdv_count} dans le BDV)"
                )
            else:
                header = f"{grp.label} ({len(grp.associations)})"
            with st.expander(header, expanded=False):
                if not grp.associations:
                    st.caption("Aucune association correspondante dans le Bassin de Vie.")
                else:
                    show_tags = len(grp.tags) > 1
                    for idx, asso in enumerate(grp.associations):
                        _render_association_entry(
                            asso,
                            key_prefix=f"ci_{commune.codgeo}_{g_idx}_{idx}",
                            show_matched_tags=show_tags,
                        )
    elif h and asso_status in {None, EnrichmentStatus.PENDING.value} and not is_snapshot:
        st.caption("Chargement des centres d'intérêt…")
    elif not all_themes:
        st.caption(
            "Sélectionnez des besoins d'inclusion ou des recherches dans vos critères "
            "pour afficher les structures locales correspondantes."
        )
    else:
        st.caption("Aucune recherche de centre d'intérêt renseignée.")

    # Reserve bottom scroll room so the last association popover opens comfortably
    st.space(220)


def render_associations_enrichment(commune: CommuneResult, h: Optional[str]):
    """Render association enrichment once; polling is controlled by the caller."""
    inc_data = commune.inclusion
    if _hydrate_inclusion_from_bg_store(commune, h):
        st.rerun()

    total_assos = (
        (inc_data.asso_refugee_count or 0)
        + (inc_data.asso_inclusion_count or 0)
        + (inc_data.asso_centres_interet_count or 0)
    )
    if total_assos > 0:
        if inc_data.asso_refugee_list:
            _render_refugee_associations_expander(
                inc_data.asso_refugee_list,
                cod_key=f"{commune.codgeo}_legacy",
                label_prefix="**Intégration des réfugiés & migrants**",
            )
        if inc_data.asso_inclusion_list_by_cat:
            for c_idx, (cat, asso_list) in enumerate(
                sorted(inc_data.asso_inclusion_list_by_cat.items())
            ):
                with st.expander(f"**{cat}** ({len(asso_list)})", expanded=False):
                    for idx, asso in enumerate(asso_list):
                        _render_association_entry(
                            asso, key_prefix=f"leg_{commune.codgeo}_{c_idx}_{idx}"
                        )
    else:
        bg_res = odis_get_bg_result(h) if h else None
        status_data = (
            bg_res.get("association_enrichment_status", {}).get(str(commune.codgeo))
            if isinstance(bg_res, dict)
            else None
        )
        status = status_data.get("status") if isinstance(status_data, dict) else None
        if st.session_state.get("immutable_shared_snapshot"):
            st.caption("Associations non incluses dans cet instantané partagé.")
        elif status in {
            EnrichmentStatus.ERROR.value,
            EnrichmentStatus.TIMEOUT.value,
            EnrichmentStatus.NOT_CONFIGURED.value,
        }:
            st.info("Associations temporairement indisponibles.")
        elif status == EnrichmentStatus.PARTIAL.value:
            st.warning(
                "Liste d'associations partielle : certaines données sont temporairement indisponibles."
            )
        elif status == EnrichmentStatus.PENDING.value:
            st.caption("Traitement des associations locales en cours…")
        elif h and (
            not isinstance(bg_res, dict)
            or "association_enrichment_status" not in bg_res
        ):
            st.caption("Traitement des associations locales en cours…")
        else:
            st.info("Aucune association répertoriée.")


def render_inclusion_services_enrichment(commune: CommuneResult, h: Optional[str]):
    """Render structured inclusion services with Data Inclusion details, or fallback to grouped services."""
    inc_data = commune.inclusion
    if h and not inc_data.services_detailed:
        bg_res = odis_get_bg_result(h)
        if isinstance(bg_res, dict) and "inclusion_services_enrichment" in bg_res:
            incl_services_data = bg_res["inclusion_services_enrichment"].get(
                str(commune.codgeo)
            )
            if incl_services_data:
                inc_data.services_detailed = {
                    cat: [InclusionServiceDetail.model_validate(s) for s in svc_list]
                    for cat, svc_list in incl_services_data.items()
                }
                st.rerun()

    bg_res = odis_get_bg_result(h) if h else None
    status_data = (
        bg_res.get("inclusion_services_status", {}).get(str(commune.codgeo))
        if isinstance(bg_res, dict)
        else None
    )
    status = status_data.get("status") if isinstance(status_data, dict) else None
    is_loading = (
        bool(h)
        and not st.session_state.get("immutable_shared_snapshot")
        and (status is None or status == EnrichmentStatus.PENDING.value)
    )

    if inc_data.services_detailed:
        for thematique, sorted_structs in sorted(
            _build_deduped_di_structures(inc_data.services_detailed).items()
        ):
            with st.expander(f"{thematique} ({len(sorted_structs)})", expanded=False):
                for struct_data in sorted_structs:
                    _render_di_structure_entry(struct_data)
    else:
        services_grouped = inc_data.services_grouped
        if services_grouped:
            for thematique, names in sorted(services_grouped.items()):
                items = sorted({name for name in names if pd.notna(name)})
                if items:
                    with st.expander(f"{thematique} ({len(items)})", expanded=False):
                        for name in items:
                            st.write(f"• {name}")
        elif not is_loading:
            st.info("Aucun service spécifique référencé.")

        if is_loading:
            st.caption(
                "⌛ _Chargement des détails des services depuis Data Inclusion..._"
            )

    if not h:
        return

    if st.session_state.get("immutable_shared_snapshot"):
        st.caption(
            "Détails des services Data Inclusion non inclus dans cet instantané partagé."
        )
    elif status in {
        EnrichmentStatus.ERROR.value,
        EnrichmentStatus.TIMEOUT.value,
        EnrichmentStatus.NOT_CONFIGURED.value,
    }:
        st.caption("Détails des services Data Inclusion temporairement indisponibles.")
    elif status == EnrichmentStatus.PARTIAL.value:
        st.caption("Détails des services Data Inclusion partiels.")


def render_jobs_enrichment(commune: CommuneResult, h: Optional[str]):
    """Render job enrichment once; polling is controlled by the caller."""
    emp_data = commune.employment

    if h and not emp_data.matching_job_offers:
        bg_res = odis_get_bg_result(h)
        if isinstance(bg_res, dict) and "jobs_enrichment" in bg_res:
            jobs_city_data = bg_res["jobs_enrichment"].get(str(commune.codgeo))
            if jobs_city_data:
                if jobs_city_data.get("status") in {
                    EnrichmentStatus.SUCCESS_NONEMPTY.value,
                    EnrichmentStatus.SUCCESS_EMPTY.value,
                    EnrichmentStatus.PARTIAL.value,
                }:
                    raw_jobs = jobs_city_data.get("jobs", [])
                    emp_data.matching_job_offers = [
                        [JobOfferDetail.model_validate(o) for o in adult_list]
                        for adult_list in raw_jobs
                    ]
                    if "total" in jobs_city_data:
                        emp_data.standard_jobs_matching_total = jobs_city_data["total"]
                    if emp_data.matching_job_offers:
                        st.rerun()  # Only rerun when copying changed visible content.

    bg_res = odis_get_bg_result(h) if h else None
    jobs_city_data = (
        bg_res.get("jobs_enrichment", {}).get(str(commune.codgeo))
        if isinstance(bg_res, dict) and "jobs_enrichment" in bg_res
        else None
    )

    # Helper function to render a single job offer in the premium style
    def render_job_card(offer):
        company_display = f" chez **{offer.company}**" if offer.company else ""
        st.markdown(f"**{offer.title}**{company_display}")

        # Badges line
        badges = []
        if offer.contract_label or offer.contract_type:
            badges.append(f"💼 {offer.contract_label or offer.contract_type}")
        if offer.location:
            badges.append(f"📍 {offer.location}")
        loc_insee = getattr(offer, "location_insee", None)
        if loc_insee and str(loc_insee) == str(commune.codgeo):
            badges.append("🟢 **Même commune**")
        if offer.salary:
            badges.append(f"💰 {offer.salary}")

        # New context badges (experience and work duration)
        experience = getattr(offer, "experience", None)
        if experience:
            badges.append(f"🎓 {experience}")
        work_duration = getattr(offer, "work_duration", None)
        if work_duration:
            badges.append(f"⏱️ {work_duration}")

        if badges:
            st.markdown(" | ".join(badges))

        brief = getattr(offer, "job_brief", None)
        if brief:
            st.markdown(f"{brief}")
        elif offer.description:
            st.caption(offer.description)

        # Display publication date
        date_creation = getattr(offer, "date_creation", None)
        if date_creation:
            date_str = (
                date_creation.split("T")[0] if "T" in date_creation else date_creation
            )
            st.caption(f"Publiée le : {date_str}")

        if offer.url:
            st.link_button("Voir l'Offre", offer.url, type="secondary")
        st.divider()

    if emp_data.matching_job_offers and any(emp_data.matching_job_offers):
        for i, adult_jobs in enumerate(emp_data.matching_job_offers):
            if not adult_jobs:
                continue
            title = f"Meilleures offres pour l'Adulte {i + 1}"
            with st.expander(title, expanded=True):
                # Group offers by ROME label
                from collections import defaultdict

                grouped = defaultdict(list)
                for offer in adult_jobs:
                    r_label = getattr(offer, "rome_label", None) or "Autre"
                    grouped[r_label].append(offer)

                # If we have results for more than 1 ROME code, group in nested expanders
                if len(grouped) > 1:
                    for rome_label, rome_offers in grouped.items():
                        with st.expander(
                            f"💼 {rome_label} ({len(rome_offers)})", expanded=False
                        ):
                            for offer in rome_offers:
                                render_job_card(offer)
                else:
                    # Otherwise, list them directly
                    for offer in adult_jobs:
                        render_job_card(offer)

    elif jobs_city_data and jobs_city_data.get("status") in {
        EnrichmentStatus.ERROR.value,
        EnrichmentStatus.TIMEOUT.value,
        EnrichmentStatus.NOT_CONFIGURED.value,
    }:
        with st.expander("💼 Offres d'emploi directes", expanded=True):
            st.info("⚠️ Offres d'emploi temporairement indisponibles.")
    elif (
        jobs_city_data
        and jobs_city_data.get("status") == EnrichmentStatus.PARTIAL.value
    ):
        with st.expander("💼 Offres d'emploi directes", expanded=True):
            st.warning(
                "⚠️ Offres d'emploi partielles : certaines recherches sont temporairement indisponibles."
            )
    elif (
        jobs_city_data
        and jobs_city_data.get("status") == EnrichmentStatus.PENDING.value
    ):
        st.caption("Traitement des offres d'emploi locales en cours…")
    elif st.session_state.get("immutable_shared_snapshot"):
        st.caption(
            "Offres d'emploi en direct non incluses dans cet instantané partagé."
        )
    elif h and (not bg_res or "jobs_enrichment" not in bg_res or not jobs_city_data):
        st.caption("Traitement des offres d'emploi locales en cours…")
    else:
        st.info("Aucune offre d'emploi directe répertoriée dans le rayon de recherche.")


@st.fragment(run_every=3.0)
def polling_associations_fragment(commune: CommuneResult, h: Optional[str]):
    """Poll associations only until their provider state becomes terminal."""
    render_associations_enrichment(commune, h)
    if not _should_poll_enrichment(h, "association_enrichment_status", commune.codgeo):
        st.rerun()


@st.fragment(run_every=3.0)
def polling_inclusion_services_fragment(commune: CommuneResult, h: Optional[str]):
    """Poll inclusion services only until their provider state becomes terminal."""
    render_inclusion_services_enrichment(commune, h)
    if not _should_poll_enrichment(h, "inclusion_services_status", commune.codgeo):
        st.rerun()


@st.fragment(run_every=3.0)
def polling_inclusion_guichet_fragment(commune: CommuneResult, h: Optional[str]):
    """Poll both services and associations until both providers reach terminal state."""
    render_inclusion_guichet_unique(commune, h)
    still_polling = _should_poll_enrichment(
        h, "inclusion_services_status", commune.codgeo
    ) or _should_poll_enrichment(h, "association_enrichment_status", commune.codgeo)
    if not still_polling:
        st.rerun()


@st.fragment(run_every=3.0)
def polling_jobs_fragment(commune: CommuneResult, h: Optional[str]):
    """Poll job offers only until their provider state becomes terminal."""
    render_jobs_enrichment(commune, h)
    if not _should_poll_enrichment(h, "jobs_enrichment", commune.codgeo):
        st.rerun()


def render_scores_for_category(
    commune: CommuneResult,
    category_key: str,
    metric_filter: Optional[str] = None,  # "discrete", "continuous", or None
    scores_list: Optional[List[CommuneScoreDetail]] = None,
    acc_url: Optional[str] = None,
    prosp_url: Optional[str] = None,
):
    """Renders normalized indicator scores and discrete badges for a specific category."""
    # category_key: emploi, logement, education, sante, inclusion, mobilite, territoire
    scores: List[CommuneScoreDetail] = (
        scores_list if scores_list is not None else commune.scores.get(category_key, [])
    )
    if metric_filter == "discrete":
        scores = [s for s in scores if s.metric_type == "discrete"]
    elif metric_filter == "continuous":
        scores = [s for s in scores if s.metric_type != "discrete"]

    if not scores:
        if metric_filter == "continuous":
            st.info("Aucun indicateur continu pour cette catégorie.")
        return

    # Filter out redundant education presence scores if we have the counts tab
    if category_key == "education" and scores_list is None:
        scores = [s for s in scores if not s.label.startswith("Présence")]

    # Always sort discrete metrics first (if mixed), then alphabetical by score_id
    scores = sorted(
        scores,
        key=lambda x: (
            0 if getattr(x, "metric_type", "continuous") == "discrete" else 1,
            x.score_id,
        ),
    )

    with st.container(border=False):
        for s in scores:
            p_val_raw = s.score_normalise
            p_val = (
                float(max(0.0, min(1.0, p_val_raw)))
                if p_val_raw is not None and pd.notna(p_val_raw)
                else 0.0
            )

            if s.metric_type == "discrete":
                c_label, c_val = st.columns([3, 2], vertical_alignment="center")
                status_c = s.status_label or (
                    str(s.valeur_kpi_commune or s.valeur_kpi)
                    if (s.valeur_kpi_commune or s.valeur_kpi) is not None
                    else "Donnée indisponible"
                )
                if p_val < 0.35:
                    badge_color = "gray"
                    badge_icon = ":material/cancel:"
                elif p_val < 0.65:
                    badge_color = "orange"
                    badge_icon = ":material/info:"
                else:
                    badge_color = "green"
                    badge_icon = ":material/check_circle:"

                with c_label:
                    st.markdown(f"**{s.label}**")
                    if s.score_id == "heb_jaccueille_accueillants_score" and acc_url:
                        st.caption(
                            f"[:material/open_in_new: Voir la liste sur Salesforce]({acc_url})"
                        )
                    elif s.score_id == "heb_jaccueille_prospects_score" and prosp_url:
                        st.caption(
                            f"[:material/open_in_new: Voir la liste sur Salesforce]({prosp_url})"
                        )
                with c_val:
                    st.badge(status_c, icon=badge_icon, color=badge_color)

            else:
                c_label, c_val = st.columns([2.8, 1.2], vertical_alignment="center")
                if p_val < 0.05:
                    p_val_bar = 0.05
                    bar_color = "linear-gradient(90deg, #505050, #000000)"
                elif p_val < 0.35:
                    p_val_bar = p_val
                    bar_color = "linear-gradient(90deg, #f87171, #ef4444)"
                elif p_val < 0.65:
                    p_val_bar = p_val
                    bar_color = "linear-gradient(90deg, #fbbf24, #f59e0b)"
                else:
                    p_val_bar = p_val
                    bar_color = "linear-gradient(90deg, #34d399, #10b981)"

                with c_label:
                    st.markdown(f"**{s.label}**")
                    st.markdown(
                        f"""
                        <div style="width: 100%; background-color: rgba(128, 128, 128, 0.15); border-radius: 4px; height: 8px; margin-top: 2px; overflow: hidden;">
                            <div style="width: {p_val_bar * 100}%; background: {bar_color}; height: 100%; border-radius: 4px;"></div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

                    val_kpi_c = (
                        s.valeur_kpi_commune
                        if s.valeur_kpi_commune is not None
                        else s.valeur_kpi
                    )
                    c_val_fmt = _format_kpi_value(
                        val_kpi_c,
                        s.unit,
                        s.score_id,
                        s.score_normalise_commune or s.score_normalise,
                    )
                    unit_str = f" {s.unit}" if s.unit and s.unit != "None" else ""
                    c_txt = (
                        f"{c_val_fmt}"
                        if c_val_fmt is not None
                        else "Donnée indisponible"
                    )

                    if getattr(s, "bdv_applied", False):
                        b_val_fmt = _format_kpi_value(
                            s.valeur_kpi_bdv, s.unit, s.score_id, s.score_normalise_bdv
                        )
                        b_txt = (
                            f"{b_val_fmt}"
                            if b_val_fmt is not None
                            else "Donnée indisponible"
                        )
                        if (
                            s.valeur_kpi_commune is None
                            and s.score_normalise_commune is None
                        ):
                            st.caption(f"Bassin de Vie : {b_txt}{unit_str}")
                        else:
                            st.caption(
                                f"Commune : {c_txt} | Bassin de Vie : {b_txt}{unit_str}"
                            )
                    else:
                        st.caption(f"Commune : {c_txt}{unit_str}")

                with c_val:
                    if p_val_raw is not None and pd.notna(p_val_raw):
                        score_pct_str = f"{p_val * 100:.0f}/100"
                    else:
                        score_pct_str = "N/A"
                    st.markdown(
                        f"<div style='text-align: right; font-weight: 600; font-size: 1.05rem;'>{score_pct_str}</div>",
                        unsafe_allow_html=True,
                    )
        st.markdown("<br>", unsafe_allow_html=True)


@st.dialog(
    title="Détails du Territoire", width="large", on_dismiss=_on_details_dialog_dismiss
)
def show_details_dialog(index: Any):
    """Displays thematic details for a city in a large modal."""
    if (
        "search_results" not in st.session_state
        or not st.session_state.search_results
        or not st.session_state.search_results.get_by_code(index)
    ):
        st.error("Données de la ville introuvables.")
        return

    commune = st.session_state.search_results.get_by_code(index)

    if not commune:
        st.error("Détails non disponibles.")
        return

    ui_telemetry.track_ui_event(
        "view_commune_details", {"codgeo": commune.codgeo, "name": commune.name}
    )

    # --- Header ---
    st.markdown(f"## 📍 {commune.name} (code INSEE: {commune.codgeo})")

    # Active search hash for background enrichment (SOTA Pattern)
    h = st.session_state.get("active_search_hash")

    # Sync background results into model if available
    if h and not st.session_state.get("immutable_shared_snapshot"):
        sync_commune_data(commune, odis_get_bg_result(h))

    # Salesforce J'Accueille report links (org == jaccueille)
    acc_url, prosp_url = _get_jaccueille_salesforce_urls(commune)

    with st.container(border=False):
        col1, col2, col3, col4 = st.columns(4)
        with col1:
            st.metric(
                "Population",
                f"{commune.population:,}".replace(",", " "),
                help="Population totale de la commune",
            )
        with col2:
            pop_coeff_display = getattr(commune, "coeff_population_gauss", 1.0)
            pop_coeff_val = (
                float(pop_coeff_display)
                if pop_coeff_display is not None and pd.notna(pop_coeff_display)
                else 1.0
            )
            st.metric(
                "Adéquation démographique",
                f"{pop_coeff_val * 100:.0f}%",
                help="Correspondance avec la taille de ville ciblée, calculée sur la population du Bassin de Vie pour prendre en compte le cadre de vie réel et les services du quotidien.",
            )
        with col3:
            st.metric(
                "Bassin de Vie",
                commune.name_bdv,
                help="Territoire d'influence économique et sociale",
            )
        with col4:
            st.metric(
                "Score",
                f"{commune.global_score * 100:.0f}/100",
                help="Score = Adéquation besoins × Adéquation démographique.",
            )

    def _render_cat_scores(
        cat_key: str,
        metric_filter: Optional[str] = None,
        scores_list: Optional[List[CommuneScoreDetail]] = None,
    ):
        render_scores_for_category(
            commune=commune,
            category_key=cat_key,
            metric_filter=metric_filter,
            scores_list=scores_list,
            acc_url=acc_url,
            prosp_url=prosp_url,
        )

    # --- Tabs ---
    tab_emploi, tab_logement, tab_edu, tab_sante, tab_vie, tab_mob, tab_ter = st.tabs(
        [
            "💼 Emploi & Formation",
            "🏠 Logement",
            "🎓 Éducation",
            "🏥 Santé",
            "🤝 Vie Sociale & Inclusion",
            "🚉 Mobilité",
            "🛡️ Contexte Territorial",
        ]
    )

    with tab_emploi:
        employment_data = commune.employment
        c1, c2 = st.columns([1, 1], gap="medium")
        with c1:
            with st.container(border=False):
                st.markdown("#### :material/work: Opportunités")

                live_total = employment_data.standard_jobs_total
                matching_total = employment_data.standard_jobs_matching_total
                availability = employment_data.source_availability

                if availability.get("france_travail") == "unavailable":
                    st.info(
                        "Données France Travail indisponibles pour cette release : elles ne sont pas comptées dans le score."
                    )
                if availability.get("emplois_inclusion") == "unavailable":
                    st.info(
                        "Données Emplois de l'inclusion indisponibles pour cette release : elles ne sont pas comptées dans le score."
                    )

                if live_total > 0:
                    st.info(
                        f"**{matching_total} postes** correspondent à votre recherche sur cette zone."
                    )

                # 1. Hydrated live France Travail job offers first
                if _should_poll_enrichment(h, "jobs_enrichment", commune.codgeo):
                    polling_jobs_fragment(commune, h)
                else:
                    render_jobs_enrichment(commune, h)

                # 2. SIAE matching or local listings second (only if recherche_siae is True)
                cfg_obj = st.session_state.get("config")
                recherche_siae = (
                    getattr(cfg_obj, "recherche_siae", True) if cfg_obj else True
                )
                if hasattr(commune, "search_criteria") and commune.search_criteria:
                    recherche_siae = getattr(
                        commune.search_criteria, "recherche_siae", recherche_siae
                    )

                if recherche_siae:
                    matching_siae = employment_data.inclusive_jobs_matching_summary
                    if matching_siae:
                        with st.expander(
                            f"Offres par les SIAE correspondant au projet ({employment_data.inclusive_jobs_matching_total})",
                            expanded=True,
                        ):
                            for label, count in matching_siae.items():
                                st.write(
                                    f"• **{label}** : {count} offre{'s' if count > 1 else ''}"
                                )
                    elif employment_data.inclusive_jobs_total > 0:
                        with st.expander(
                            f"Toutes les offres par les SIAE locales ({employment_data.inclusive_jobs_total})",
                            expanded=False,
                        ):
                            for (
                                label,
                                count,
                            ) in employment_data.inclusive_jobs_summary.items():
                                st.write(
                                    f"• **{label}** : {count} offre{'s' if count > 1 else ''}"
                                )

                # 3. Métiers recherchés at the bottom
                with st.expander("Métiers les plus recherchés", expanded=False):
                    top_professions = employment_data.top_professions
                    if top_professions:
                        for m in top_professions:
                            st.write(f"• {m}")
                    else:
                        st.write("Pas de données détaillées.")

                # 4. Formations proposées at the bottom
                with st.expander("Formations proposées", expanded=False):
                    training_programs = employment_data.training_programs
                    if training_programs:
                        pref_forms = []
                        for k in st.session_state:
                            if k.startswith("ui_formations_adult"):
                                val = st.session_state[k]
                                if isinstance(val, list):
                                    pref_forms.extend(val)
                                elif isinstance(val, str) and val:
                                    pref_forms.append(val)
                        unique_prefs = set(str(p).lower() for p in pref_forms)
                        for label in training_programs:
                            is_pref = any(p in label.lower() for p in unique_prefs)
                            icon = "⭐ " if is_pref else ""
                            st.write(f"• {icon}{label}")
                    else:
                        st.info(
                            "Aucune formation spécifique listée pour ce territoire."
                        )

                # Discrete indicators for employment (if configured)
                _render_cat_scores("emploi", metric_filter="discrete")

        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/monitoring: Indicateurs Emploi")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("emploi", metric_filter="continuous")

    with tab_logement:
        c1, c2 = st.columns([1, 1], gap="medium")

        with c1:
            st.markdown("#### :material/check_circle: Statuts & Partenariats")
            _render_cat_scores("logement", metric_filter="discrete")

        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/home: Indicateurs Logement")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("logement", metric_filter="continuous")

    with tab_edu:
        education_data = commune.education
        c1, c2 = st.columns([1, 1], gap="medium")
        with c1:
            with st.container(border=False):
                st.markdown("#### :material/school: Établissements")
                facility_details = education_data.facility_details
                if facility_details:
                    for cat, names in sorted(facility_details.items()):
                        items = sorted(list(set([n for n in names if pd.notna(n)])))
                        if items:
                            with st.expander(f"{cat} ({len(items)})", expanded=False):
                                for name in items:
                                    st.write(f"• {name}")
                else:
                    st.info("Aucune information détaillée sur les établissements.")

                _render_cat_scores("education", metric_filter="discrete")
        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/analytics: Indicateurs Éducation")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("education", metric_filter="continuous")

    with tab_sante:
        health_data = commune.health
        c1, c2 = st.columns([1, 1], gap="medium")
        with c1:
            with st.container(border=False):
                st.markdown(
                    "#### :material/medical_services: Structures & Professionnels"
                )
                facility_details = health_data.facility_details
                if facility_details:
                    for cat, names in sorted(facility_details.items()):
                        items = sorted(list(set([n for n in names if pd.notna(n)])))
                        if items:
                            with st.expander(f"{cat} ({len(items)})", expanded=False):
                                for name in items:
                                    st.write(f"• {name}")
                else:
                    st.info("Aucune information détaillée sur les structures de santé.")

                _render_cat_scores("sante", metric_filter="discrete")
        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/medical_services: Indicateurs Santé")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("sante", metric_filter="continuous")

    with tab_vie:
        c1, c2 = st.columns([1, 1], gap="medium")
        with c1:
            with st.container(border=False):
                st.markdown(
                    "#### :material/volunteer_activism: Accompagnement, inclusion & vie associative"
                )
                if _should_poll_enrichment(
                    h, "inclusion_services_status", commune.codgeo
                ) or _should_poll_enrichment(
                    h, "association_enrichment_status", commune.codgeo
                ):
                    polling_inclusion_guichet_fragment(commune, h)
                else:
                    render_inclusion_guichet_unique(commune, h)

                _render_cat_scores("inclusion", metric_filter="discrete")

        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/diversity_3: Indicateurs Inclusion")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("inclusion", metric_filter="continuous")

    with tab_mob:
        c1, c2 = st.columns([1, 1], gap="medium")
        with c1:
            st.markdown("#### :material/commute: Réseaux & Connexions")
            _render_cat_scores("mobilite", metric_filter="discrete")
        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/commute: Indicateurs Mobilité")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("mobilite", metric_filter="continuous")

    with tab_ter:
        c1, c2 = st.columns([1, 1], gap="medium")
        with c1:
            st.markdown("#### :material/security: Contexte Territorial")
            if commune.territoire.ter_insecurite:
                st.info(
                    f"🚨 **Sécurité** : {commune.territoire.ter_insecurite:.1f} crimes+délits pour 1000 hab. (Moyenne départementale)."
                )

            if commune.territoire.maire_extreme_droite:
                st.warning(
                    "⚠️ **Municipalité** : Le maire actuel est classé à l'extrême droite."
                )

            _render_cat_scores("territoire", metric_filter="discrete")

            if commune.territoire.electoral_history:
                try:
                    import json

                    history = json.loads(commune.territoire.electoral_history)
                    if isinstance(history, dict):
                        muni_list = history.get("municipales", [])
                        pres_list = history.get("presidentielles", [])

                        if muni_list:
                            with st.expander("🗳️ Élections Municipales"):
                                rows_muni = [
                                    {
                                        "Scrutin": item.get("election", ""),
                                        "Tour": item.get("tour", ""),
                                        "Nuance Majoritaire": item.get("nuance", ""),
                                        "Score": f"{item.get('percentage', 0):.1f}%",
                                    }
                                    for item in muni_list
                                ]
                                st.dataframe(
                                    pd.DataFrame(rows_muni),
                                    hide_index=True,
                                    width="stretch",
                                )

                        if pres_list:
                            with st.expander("🗳️ Élections Présidentielles"):
                                rows_pres = [
                                    {
                                        "Scrutin": item.get("election", ""),
                                        "Tour": item.get("tour", ""),
                                        "Nuance Majoritaire": item.get("nuance", ""),
                                        "Score": f"{item.get('percentage', 0):.1f}%",
                                    }
                                    for item in pres_list
                                ]
                                st.dataframe(
                                    pd.DataFrame(rows_pres),
                                    hide_index=True,
                                    width="stretch",
                                )
                    elif isinstance(history, list) and history:
                        with st.expander("🗳️ Historique Électoral"):
                            table_rows = [
                                {
                                    "Scrutin": item.get("election", ""),
                                    "Tour": item.get("tour", "-"),
                                    "Nuance Majoritaire": item.get("nuance", ""),
                                    "Score": f"{item.get('percentage', 0):.1f}%",
                                }
                                for item in history
                            ]
                            st.dataframe(
                                pd.DataFrame(table_rows),
                                hide_index=True,
                                width="stretch",
                            )
                except Exception as e:
                    st.caption("Erreur lors du chargement de l'historique électoral.")

        with c2:
            c_h_title, c_h_score = st.columns([2.8, 1.2], vertical_alignment="bottom")
            with c_h_title:
                st.markdown("#### :material/security: Indicateurs Territoriaux")
            with c_h_score:
                with st.container(
                    border=False,
                    width="stretch",
                    horizontal=True,
                    horizontal_alignment="right",
                ):
                    st.text(
                        "Score",
                        help="Score relatif aux scores des autres territoires de la recherche",
                    )
            _render_cat_scores("territoire", metric_filter="continuous")
