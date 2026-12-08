# ODIS App Architecture Guide

This document describes the design principles, runtime state lifecycle, and core feature architectures of the **ODIS Stream2 App** (`app/`). It serves as an onboarding guide and technical blueprint for software engineers building, debugging, or extending the ODIS runtime.

---

## 🗺️ Architectural Context

*   For the high-level macro-architecture and project overview, see **[PROJECT_ARCHITECTURE.md](../PROJECT_ARCHITECTURE.md)**.
*   For the offline ETL pipelines and data loaders, see **[pipeline/PIPELINE_ARCHITECTURE.md](../pipeline/PIPELINE_ARCHITECTURE.md)**.
*   For details on the background AI expert agents, see **[app/agents/GRAPH_ARCHITECTURE.md](agents/GRAPH_ARCHITECTURE.md)**.

---

## 1. Application Flow & Lifecycle

The Streamlit application coordinates user authentication, profiling, scoring calculations, and dynamic result rendering. 

```mermaid
graph TD
    Login[Login / auth.py] --> Accueil[Accueil / 1_Accueil.py]
    
    Accueil --> InputGate{Input Choice}
    InputGate -->|Manual Wizard| Form[Form Wizard / 2_Formulaire.py]
    InputGate -->|Natural Language| AutoDetect[Interviewer / app/agents/interviewer.py]
    
    AutoDetect -->|Extract SearchCriterias| Form
    Form -->|Submit Run| Scorer[Scoring Engine / app/core/scoring.py]
    
    Scorer -->|Return SearchResultsData| Hydration[Post-Scoring Async Hydration]
    Hydration -->|Render UI| Results[Results UI / 3_Resultats.py]
    
    Results -->|Click city card| DetailPane["En Savoir Plus Dialog (ui/results.py)"]
    Results -->|Click PDF export| PDFGen[PDF Export / app/core/pdf_generator.py]
    Results -->|Trigger analysis| AIAnalysis["AI-powered Analyse Avancée (agents/graph.py)"]
    
    AIAnalysis -->|Reducer Merge| Results
```

### 1.5 Authentification & Organization Profiles (ACL)

ODIS implements a secure, role-based organizational profile context enforced immediately upon app startup.

1.  **Security Gate (`app/utils/auth.py`)**:
    *   Every page enters through `ui/page_shell.py`, which applies the authentication guard before rendering and centralizes telemetry, shared-link routing and standard sidebar actions.
    *   **Local Development**: By default (when Cloud Run environment variable `K_SERVICE` is not detected), the app auto-logins with a fallback developer user (`jacques-local`) belonging to the `jaccueille` organization.
    *   **Forced Auth Override**: Setting `ODIS_FORCE_AUTH=True` in environment variables disables this bypass, forcing the Streamlit login screen to render even during local development.
    *   **Production Authentication (OIDC / Google Workspace)**: On Cloud Run, authentication uses Streamlit's native `st.login("google")` / `st.user` to authenticate an identity. The application then authorizes it on every page entry against the fail-closed `OIDC_AUTHORIZATION_POLICY_JSON` Secret Manager secret. Its strict JSON contract maps `allowed_domains` and `allowed_emails` directly to an existing static Organization profile. An unknown identity, malformed policy, or unknown organization is denied; there is no generic/default organization fallback.

2.  **Organization Defaults & Smart Merge (`app/utils/data_loader.py`)**:
    *   Upon successful authentication, the active user context is stored as a Pydantic `User` model, and their organization context is loaded from `config.ORGANIZATION_PROFILES` as a Pydantic `Org` model in `st.session_state['org']`.
    *   During state initialization (`ensure_data_initialized`), `apply_logged_in_org_defaults()` merges organization settings into the session defaults:
        *   **Strategic Zones**: Binds default search zones (`org_strategic_locations`) and target geographic resolution (`org_strategic_locations_type`).
        *   **Lists**: Performs a Union of default arrays (e.g. adding partner-specific housing lists to global defaults).
        *   **Scalars**: Performs a direct override of scalars (e.g. strategic weight boosts take precedence).
    *   **Toast Gating**: Gated in session state via `org_defaults_applied` to ensure the activation notification toast is only displayed once per login/session.
3.  **Explicit data lifecycle and eager boot loading (`app/utils/data_loader.py`)**:
    *   At container start, `server_boot.py` downloads the active verified dataset release from GCS (`utils/data_sync.py`, cache under `/tmp/odis_data_cache/<run_id>/`) and pre-warms the cached bundle; no parquet is baked into the image. `main.py` and `1_Accueil.py` then synchronously invoke `ensure_data_initialized()`. Production runs in autoscaling `[0, 1]` with idle disconnect (`cloudbuild-promote.yaml`); staging is capped at one instance (`cloudbuild.yaml`).
    *   The complete bundle (11 parquets, ~0.6s loading, ~187 MB RAM) is cached in Streamlit `@st.cache_resource` upon initial container boot. Runtime Shapely overheads were eliminated, relying directly on pipeline-baked `lat`/`lon` floats and raw WKB geometries.
    *   `2_Formulaire.py` receives the already-cached `app_data` instantly (0 ms), ensuring that ordering and filtering metrics (ROME job counts, WALDEC association counts, prospective-city population) are immediately available without spinners.
    *   `3_Resultats.py` uses the cached complete bundle for live scoring and shared-search forks. Immutable shared-result snapshots remain self-contained for display without reloading datasets.

### 1.6 Page shell, loading path and session ownership

| Entry/page | Page-load data | Post-load work | State owner |
| --- | --- | --- | --- |
| `main.py` | Complete bundle (`ensure_data_initialized`) | Authenticated shared-link routing, warms global `@st.cache_resource`, redirects to Accueil | `page_shell` + `FormState` defaults |
| `1_Accueil.py` | Complete bundle (`ensure_data_initialized`) | Instantaneous if warmed on main; optional interviewer/auto-detection | `FormState` |
| `2_Formulaire.py` | Complete bundle (cached, 0 ms) | Interactive wizard only; individual controls never fetch data | Streamlit widget keys through `FormState` |
| `3_Resultats.py` | Complete bundle for live run/fork; none for immutable snapshot | `SearchController` runs deterministic scoring, publishes results, then launches optional post-scoring work | `AppSession` + `SearchController` |
| `4_Analytics.py` | No ODIS scoring bundle | BigQuery analytics query after admin authorization | Page-local filters/cache |

`ui/page_shell.py` owns the common entry convention. `ui/form_state.py` owns the translation between native widget keys and an immutable `SearchCriterias`. `services/app_session.py` owns active-search/reset transitions, while `services/search_controller.py` is the only normal deterministic execution path.

---

## 2. Core Data Models (`app/core/models.py`)

ODIS operates on a strict **Model-First** architecture. The entire state of a user's session and identity is encapsulated in five primary Pydantic models.

### 2.1 `SearchCriterias`
This model represents the user's situation and preferences. All UI inputs and agent context structures stem from this object.
- **Geographic Scope**: `commune_actuelle` (reference location) and `commune_pressentie` (shortlisted city) are strongly-typed as `CriteriaItem` (paired Code-Label objects) to avoid string mismatch bugs.
- **Parameters**: Captures family size, schools (`classe_enfants`), target jobs (`codes_metiers`), and target training (`codes_formations`).
- **Pondération Config**: Holds customized weights (`criteria_weights` and global multipliers like `poids_emploi`, `poids_logement`).
- **Fail-Safe Validator (`fix_stringified_items`)**: A `@model_validator(mode='before')` that captures and parses stringified schemas (e.g. LLM-escaped objects) back into typed `CriteriaItem` dicts dynamically.
- **Change Detection (`compute_hash`)**: Generates an MD5 hash of all input values (excluding the AI summary). This is used by the caching engine to skip calculations if the criteria haven't changed.

### 2.2 `CommuneResult`
Represents the complete scoring details and qualitative output for a single commune.
- **Identifiers**: Holds `codgeo` (INSEE code), `name`, `population`, and `codgeo_bdv` (Bassin de Vie code).
- **Sub-Metric Containers**: Contains typed child models for each category:
  - `employment`: `EmploymentMetrics` (offers count, tension list, matching training).
  - `housing`: `HousingMetrics` (J'Accueille hosts count, rent price per m², social delay).
  - `education`: `EducationMetrics` (facility counts and listings by type).
  - `health`: `HealthMetrics` (APL access indexes, medical centers list).
  - `inclusion`: `InclusionMetrics` (refugee associations, local solidarity networks).
  - `mobility`: `MobilityMetrics` (transit stop densities, EPCI boundary checks).
  - `territoire`: `TerritoryMetrics` (strategic zone boost tags, insecurity indexes).
- **AI Content**: Holds the `refiner_pitch` (refinement narrative), `expert_analysis` (raw expert agent markdowns), and `odis_synthesis` (conversational history payload).
- **Post-scoring publication**: `commune_results_hydrated` becomes `True` only after all providers in the execution plan have returned terminal, validated results and their owned fields have been copied into the model. `hydration_sources` keeps each provider's terminal status and error code.

### 2.3 `SearchResultsData`
The parent wrapper containing the global session results.
- `search_hash`: The criteria MD5 hash used for execution validation.
- `execution_id`: Unique identity for this live attempt. `background_key` uses it for workers and falls back to `search_hash` for legacy snapshots.
- `results`: List of the top-N recommended `CommuneResult` objects sorted in descending order of `global_score`.
- `current_geo`: Reference `CommuneResult` for the user's starting city.
- `commune_pressentie`: Optional comparison `CommuneResult` for the user's shortlisted city.
- `get_by_code(codgeo)`: Centralized lookup helper that searches across recommendations, current geo, and the pressentie city to prevent index errors.

### 2.4 `Org`
Represents a partner organization's identity, default targets, and custom scoring profile.
- **Identity & Resolution**: Holds unique `id` and descriptive metadata.
- **Targets**: Holds `zone_type` (e.g., `departement`) and list of target strategic codes `default_zones`.
- **Defaults**: Holds unstructured key-value dictionary `defaults` merged into the starting session state.
- **AI Free Mode flag**: Controls whether the organization is restricted to AI-free fallback executions.

### 2.5 `User`
Encapsulates a logged-in user profile.
- **Identity**: Holds the `username` (usually email address).
- **Membership**: Ties the user to an organization profile via `org_id`.


---

## 3. UI-Agent Integration & State Synchronization

Streamlit operates on a linear execution model, re-running the entire script upon user interaction. To run heavy computations or interface with external LLMs without blocking the UI, ODIS decouples execution using background threads and in-memory caches.

### 3.1 AI Agent Involvement Use Cases
AI agents are utilized strictly for dynamic parameter translation and qualitative city enrichment:
1.  **Auto-Detection (Form Pre-Population)**: Before entering the wizard, the Interviewer agent (`app/agents/interviewer.py`) parses natural language descriptions of a user's situation and extracts criteria into a structured `SearchCriterias` object, pre-filling the form.
2.  **On-Demand Qualitative Enrichment**: When a user is viewing the scored recommendations list and expands a city's details, they can trigger a **"Full AI Analysis"**. This launches the parallel multi-agent graph swarm (`app/agents/graph.py`) to gather web and RAG context and compile a targeted city briefing.

### 3.2 UI Synchronization Lifecycle
When initiating long-running scoring or enrichment tasks:
1.  `SearchController` assigns an `execution_id` after deterministic scoring and
    calls `launch_post_scoring_tasks`.
2.  `HydrationRun` publishes the complete provider plan, then fans out bounded
    association, service and job workers. Workers write typed terminal outcomes
    to `get_odis_bg_store()` and never mutate the displayed models.
3.  The Results page and its `@st.fragment(run_every=2.0)` actions call the
    synchronizer before reading readiness. A per-commune join/reduce validates
    a private copy, publishes provider-owned fields, and writes
    `commune_results_hydrated = True` last.
4.  The optional `PostScoringRun` analysis stage waits for the same hydration
    publication and a terminal refiner; it is explicitly skipped when
    `ODIS_AUTO_ANALYSE_TOP_CITIES` is disabled. The manual analysis button
    remains independent.

Form widget state is intentionally not wrapped in a second reactive store. Each widget has one native `ui_*` Session State value. `FormState.hydrate()` applies defaults, organization/demo profiles, auto-detection and shared criteria before widgets render; `FormState.collect()` is the sole conversion to `SearchCriterias`. Composite mirrors such as checkbox-list copies, expert flags and organization boost dictionaries are derived instead of persisted.

### 3.3 The State Reducer Pattern
Because deterministic hydration workers and the `pydantic-graph` swarm run outside the main Streamlit thread, ODIS implements two explicit reducers:
- `HydrationRun.reduce_into` validates and publishes provider-owned data on the UI thread without partial writes.
- `merge_search_results` in `app/agents/state.py` merges qualitative agent output into the active `CommuneResult`.

The reducers update the UI:
- Upon background thread completion, the reducer intercepts the newly generated `expert_analysis` and `refiner_pitch` payloads.
- It matches the target city within `st.session_state.search_results` (using the INSEE `codgeo` or normalized name).
- It merges the qualitative fields into the active `CommuneResult` in-place, triggering a clean reactive UI refresh.

### 3.4 AI-Free Fallback Mode
ODIS implements a degraded execution mode ("AI-free" mode) where all Vertex AI / Gemini LLM interactions are completely bypassed.
- **Activation**: Enabled globally when the environment variable `ODIS_AI_FREE_MODE=True` (or `1`, `yes`) is set, or session-specifically when the active organization profile in `ORGANIZATION_PROFILES` has `"ai_free_mode": True`. Checked using the `is_ai_free_mode()` utility in `app/config.py`.
- **UI Impacts**:
  - **Accueil Page**: Completely hides the "Auto Détection" option column and renders a single full-width "Entretien Classique" card.
  - **Results Page**: Hides the "Analyse Avancée" button. (Note: The "Résumé de la situation" expander has been completely removed from the results page).
- **Pipeline & Integration Fallbacks**:
  - **Post-Scoring**: Bypasses launching the background refiner agent. Instead, it immediately generates a static pitch showing the top 3 contributing score indicators sorted by their relative weight contribution (`score_normalise * relative_weight`) and updates the state cache with `status_refiner = "done"`.
  - **Job Curation**: Bypasses the LLM curator agent and returns the top 10 raw France Travail job offers directly (sorted by distance).
  - **RAG Lookup**: BigQuery-based SQL lookups for local associations ("the RAG piece") remain active as they do not require LLMs.

---

## 4. Key App Components

### 4.1 Search Criteria Form Wizard (`app/pages/2_Formulaire.py` & `app/ui/forms.py`)
A multi-step, interactive wizard that guides the user through profiling a beneficiary's situation. Widgets retain native Streamlit keys; `app/ui/form_state.py` is the single hydration/collection adapter to the `SearchCriterias` Pydantic model.

### 4.2 Scoring Engine (`app/core/scoring.py`)
The mathematical engine of the application. It receives the verified GCS release bundle and calculates normalized, weighted compatibility scores across all 36,000+ French communes.
- Runs exclusively on **pure Pandas and NumPy** without GeoPandas wrappers or conversion overhead.
- Performs quantile normalizations to eliminate outliers.
- Applies centile ranking to categories to enforce balanced weights.
- Evaluates mandatory baseline criteria and incorporates regional boosts.
- Details are documented in [SCORING.md](../SCORING.md).

### 4.3 Post-Scoring Hydration (`app/core/hydration.py`, `app/core/hydration_payloads.py`, `app/core/postscoring.py`)
An asynchronous service that runs immediately after scoring. `HydrationPlan` and
`HydrationRun` fan out typed associations, Data Inclusion services and France
Travail jobs, join results per commune, and reduce them transactionally into
`CommuneResult`. The shared executor and deadline bound all sessions; a unique
execution key rejects late results from replaced searches. `PostScoringRun`
coordinates the bounded refiner and optional top-five AI analysis. The latter
uses the LLM graph only when the flag is enabled; the deterministic hydration
orchestrator remains separate from `pydantic-graph`.

### 4.4 Results UI & "En Savoir Plus" Pane (`app/pages/3_Resultats.py` & `app/ui/results.py`)
Renders the final sorted list of candidate communes.
- Displays comparative metric cards and charts.
- Outlines the **"En Savoir Plus" Pane**: An expandable detail container that shows detailed sub-metrics for the focus city, lists local healthcare/education facilities, displays matching job offers, and hosts the trigger to launch the AI analysis.

### 4.5 Full AI Analysis Swarm (`app/agents/graph.py`)
The background MapReduce pipeline built on `pydantic-graph`. When triggered from the "En Savoir Plus" pane, it coordinates 6 domain expert agents to query Brave Search and internal RAG tables to produce the qualitative briefing text. Details are documented in [app/agents/GRAPH_ARCHITECTURE.md](agents/GRAPH_ARCHITECTURE.md).

### 4.6 Decoupled Vector Map & Geospatial Processing (`app/ui/map_vector.py`, `app/core/maps_deck.py` & `app/utils/common.py`)
Renders full-bleed 60 FPS WebGL vector maps using standalone Deck.gl with OpenStreetMap HOT basemap.
- **Pure Python & C-Vectorized Geospatial Processing**: The runtime has completely eradicated `geopandas` and `pyproj`:
  - **Closed-Form IGN Analytical Projection (`app/utils/common.py`)**: Direct closed-form formulas translate Lambert-93 (EPSG:2154) $\leftrightarrow$ WGS84 (EPSG:4326) with sub-centimeter accuracy ($10^{-7}$ degrees) without calling external C PROJ shared libraries.
  - **Vectorized Shapely 2.0 (`shapely.points()`, `shapely.centroid()`, `shapely.from_wkb()`)**: Generates and inspects spatial geometries via GEOS C ufuncs up to $50\times$ faster than legacy wrappers.
  - **Pydeck GeoJsonLayer Native Integration**: Accepts standard `pd.DataFrame` containing Shapely geometry columns, serializing features directly into WebGL buffers.
  - **macOS Fork-Safety**: Eliminates all risk of `pthread_atfork` `SIGSEGV` segmentation faults in multi-threaded environments.
- **Decoupled Geometry & Dynamic Scores**: Decouples static geometry caching (`communes_france.geojson`, 10 MB loaded once into browser memory) from lightweight dynamic score updates (~250 KB JSON payload over WebSocket), eliminating WebSocket network saturation and enabling instantaneous choropleth rendering for all 35,000 communes.

### 4.7 PDF Report Export (`app/core/pdf_generator.py`)
Generates structured, multi-page PDF briefings for social workers. It dynamically converts Markdown summaries into ReportLab Paragraph flowables, rendering tables and page counts.

### 4.8 BigQuery Telemetry, Data Manifest & In-App Admin Dashboard (`app/services/telemetry.py`, `app/ui/sources_dialog.py` & `app/pages/4_Analytics.py`)
Coordinates application usage tracking, data versioning transparency, and internal business intelligence:
- **`search_events`**: Consolidated search events in BigQuery containing `interaction_id`, `timestamp`, `username`, `org_id`, `manifest_version` (referencing `data_manifest.json`), `search_hash`, criteria (dynamically extracted from `SearchCriterias.model_fields` and mapped against ACL `odis_visibility` tags), weights, and recommended cities.
- **`usage_events`**: Functional event logging for page navigation (`page_view` with `origin` tracking) and key user interactions (`view_commune_details`, `run_ia_analysis`, `auto_detect_criteria`, `export_pdf`).
- **Data Manifest Dialog (`app/ui/sources_dialog.py`)**: Accessible from the sidebar on all pages (`ℹ️ Sources des données`), rendering an interactive `@st.dialog` modal displaying the active Data Manifest version, compilation date, and formatted catalog of all 36+ data sources (Odace Silver, Data.gouv.fr, Data Inclusion) with reference years, freshness, and documentation links.
- **`4_Analytics.py`**: Restricted admin BI dashboard guarded by `auth.is_admin()`. Queries BigQuery with REST fallback (`create_bqstorage_client=False`) to deliver activity KPIs, recommendation popularity metrics, and search profile analytics across 3 interactive tabs.



---

## 5. Directory Structure & Extension Guide

### 5.1 Directory Layout
```text
app/
├── core/
│   ├── models.py         # Core Pydantic models (data contracts)
│   ├── scoring.py        # Core Pandas scoring and normalization engine
│   ├── maps_deck.py      # Deck.gl palettes, helpers, and geometry utilities
│   └── pdf_generator.py  # ReportLab document layout builder
├── ui/
│   ├── map_vector.py     # Decoupled Standalone Deck.gl WebGL vector map component
│   ├── components.py     # UI cards, tables, admin sidebar links, and metric displays
│   ├── form_state.py      # Native widget-state hydration and criteria collection
│   ├── forms.py          # Form input wizard layout fields
│   ├── page_shell.py      # Common auth, routing, telemetry, and sidebar conventions
│   ├── results.py        # Results listing orchestrator, radar comparison, refiner panel
│   ├── details_dialog.py # 'En savoir plus' dialog & territory score enrichments
│   ├── ai_analysis_dialog.py # 'Analyse avancée' AI swarm synthesis & interactive chat
│   ├── ccas_dialog.py    # Local CCAS/CIAS contacts modal
│   ├── results_actions.py # PDF export and search sharing dialogs
│   ├── sources_dialog.py # Verified data manifest sources modal
│   ├── feedback.py       # Modal feedback submission
│   └── idle_sleep.py     # Iframe activity listeners & idle monitors
├── pages/
│   ├── 1_Accueil.py      # Entry screen
│   ├── 2_Formulaire.py   # Multi-step search wizard
│   ├── 3_Resultats.py    # Map, rankings list, and chatbot page
│   └── 4_Analytics.py    # Admin BI analytics dashboard
├── services/
│   ├── app_session.py     # Identity/resource-preserving search state transitions
│   ├── search_controller.py # Deterministic execution and result publication
│   ├── share_service.py  # Snapshot persistence, GCS upload, and session restoration
│   ├── telemetry.py      # BigQuery search & usage events logger
│   └── bq_logger.py      # Agent state and chat trajectory BigQuery logger
├── utils/
│   ├── auth.py           # OIDC authentication, policy authorization, and session lifecycle
│   └── data_loader.py    # Lazy-loaded data singletons
└── config.py             # Global constants, admin whitelist, and options catalogs
```

### 5.2 Guidelines for Future Developers

#### Adding a New Scoring Indicator
1.  **ETL Integration**: Add the raw source configuration to `pipeline/sources.yaml`, add or update a cleaner under `pipeline/ingest/cleaners/`, then merge the clean metric in `pipeline/build.py` and scale it in `pipeline/prescoring.py`.
2.  **Config Registration**: Add the indicator name, internal ID, normalization bounds (quantiles), and default weights to [scores_config.yaml](scores_config.yaml).
3.  **Engine Update**: Precomputed indicators need no engine change: `_compute_category_scores` picks up any catalogued column. Only live indicators need a branch in the relevant `_compute_*_scores` method of `app/core/scoring.py`, and conditional ones an entry in `_get_active_criteria`.
4.  **Model Registration**: Add the target metric field to the corresponding sub-metric class (e.g., `HousingMetrics` in [models.py](core/models.py)). Agent visibility is no longer set by field tags: expose the field through a context block (`app/agents/context_blocks.py`) declared by the relevant capability.

#### Adding a New UI Page
1.  Add the page file under `app/pages/` (following Streamlit's numeric naming convention: `X_Name.py`).
2.  Call `st.set_page_config()` first, then `page_shell.enter_page()` with the page telemetry name and any admin/shared-link policy.
3.  Use `page_shell` sidebar primitives and feature-specific components from `app/ui/components.py`.

#### Adding an AI Agent Capability
1.  Create a new Markdown file with YAML frontmatter under `app/agents/capabilities/`.
2.  Define `id`, `name`, `description`, `experts` (e.g., `["mobility_expert"]`), `tools`, `contexts`, and `loading_policy` (`eager_only` or `deferrable`).
3.  The capability is automatically validated and loaded fail-closed by `CapabilityRegistry`.
4.  Update the coordinator `ts_agent.py` prompts / catalog table to plan and select the new capability ID under appropriate user criteria conditions.

- **Capability Deferred Loading**: Controlled by `ODIS_CAPABILITY_DEFERRED_LOADING=false` (default `False` in Phase 1). Checked using `is_capability_deferred_loading_enabled()` in `app/config.py`.

---

## 6. Search Results Permalinks & Sharing (`share_service.py`)

ODIS supports sharing search results via unique permalink URLs (`?search=<share_id>`).

### 6.1 Data Persistence Architecture
* **On-Demand Snapshotting**: Clicking "Partager la recherche" serializes the active `SearchCriterias` and `SearchResultsData` Pydantic models.
* **Storage Location**: Saved as a gzipped JSON blob to Google Cloud Storage (`gs://odis-stream2-app-shares-euw1/searches/<share_id>.json`). Local-disk persistence is not supported.
* **Telemetry**: Logs a `search_shared` event to BigQuery `odis_logs.usage_events`.

### 6.2 URL Parameter Interception & Session Hydration
* **URL Parameter Interception**: the relevant entry scripts call `page_shell.enter_page()`; the query parsing, authentication ordering and redirect policy live in one helper.
* **Session State Restoration**: `restore_shared_search_to_session_state()` re-hydrates `st.session_state` with:
  * `config` (`SearchCriterias`) and `search_results` (`SearchResultsData`).
  * the saved scored map context and view.
  * immutable snapshot metadata through `AppSession.restore_snapshot()`.
  * No engine or fabricated background-task completion is created for a snapshot.
* **Fork on Edit**: Fine-tuning search criteria and re-running a search from a permalink generates a fresh `share_id` snapshot without altering the original sender's permalink.
