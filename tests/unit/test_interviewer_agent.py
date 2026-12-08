import pytest
from pydantic_ai.models.test import TestModel
from unittest.mock import MagicMock, patch
from agents.interviewer import interviewer_agent, AutoDetectionResult
from agents.state import GraphState, ODISDeps
from core.models import SearchCriterias


@pytest.fixture
def test_deps():
    state = GraphState()
    return ODISDeps(state=state, client=MagicMock())


@pytest.mark.asyncio
async def test_interviewer_agent_prompt_construction(test_deps):
    """Verify that the system prompt constructs without errors."""
    mock_model = TestModel()
    with interviewer_agent.override(model=mock_model):
        from unittest.mock import AsyncMock

        with patch(
            "agents.tools.search_referentiels_batch", new_callable=AsyncMock
        ) as mock_ref:
            mock_ref.return_value = {}
            # We just need to check if it runs, which triggers prompt construction
            await interviewer_agent.run("Bonjour", deps=test_deps)


@pytest.mark.asyncio
async def test_interviewer_structured_output(test_deps):
    """Verify that the interviewer returns the expected Structured Output."""
    mock_model = TestModel()

    with interviewer_agent.override(model=mock_model):
        from unittest.mock import AsyncMock

        with patch(
            "agents.tools.search_referentiels_batch", new_callable=AsyncMock
        ) as mock_ref:
            mock_ref.return_value = {}
            result = await interviewer_agent.run(
                "Je cherche un job à Paris", deps=test_deps
            )
            assert isinstance(result.output, AutoDetectionResult)
            assert result.output.response is not None
            assert isinstance(result.output.search_criteria, SearchCriterias)


@pytest.mark.asyncio
async def test_interviewer_prompt_omits_empty_criteria_and_lists_form_options(
    test_deps,
):
    """One-shot Auto-Detect omits empty criteria block and lists all form options."""
    from unittest.mock import AsyncMock
    from pydantic_ai.messages import ModelRequest, SystemPromptPart
    import config as cfg
    from agents.agent_config import agent_settings

    assert agent_settings.interviewer.temperature == 0.0

    mock_model = TestModel()
    with interviewer_agent.override(model=mock_model):
        with patch(
            "agents.tools.search_referentiels_batch", new_callable=AsyncMock
        ) as mock_ref:
            mock_ref.return_value = {}
            result = await interviewer_agent.run("Test prompt", deps=test_deps)

    full_prompt = "".join(
        part.content
        for msg in result.all_messages()
        if isinstance(msg, ModelRequest)
        for part in msg.parts
        if isinstance(part, SystemPromptPart)
    )
    assert "## Critères déjà identifiés" not in full_prompt
    assert "commune_pressentie" in full_prompt
    assert "notes_qualitatives" in full_prompt
    assert "recherche_siae" in full_prompt
    assert str(cfg.FREQ_RETOUR_OPTIONS) in full_prompt
    assert str(cfg.TARGET_CITY_SIZE_OPTIONS) in full_prompt
