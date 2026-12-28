"""Method recommender and sample-size calculators (M4.3). Read-only and stateless: nothing is stored."""

from __future__ import annotations


import hashlib
import json
from typing import Any


from fastapi import APIRouter, Depends, HTTPException, Query, status

from app import audit, design_tools, genre_templates, methodology_advisor, research_types, saturation_guidance, suggestion_store
from app.agent.llm import LLMConfigurationError, LLMResponseError
from app.ai_controls import llm_for_project, require_ai_on
from app.ai_inputs import AiInputs
from app.config import get_settings
from app.database import get_db
from app.dependencies import READ_ROLES, WRITE_ROLES, current_user, project_access
from app.models import Project, User
from app.prompt_registry import load_prompt
from sqlalchemy.orm import Session

router = APIRouter(prefix="/projects/{project_id}/design", tags=["design"])
METHODOLOGY_ADVICE_PROMPT = ("methodology_advice", 1)


@router.get("/method-recommendation")
def method_recommendation(
    goal: str = Query(...),
    can_randomize: bool | None = Query(None),
    accessible_population: bool | None = Query(None),
    project: Project = Depends(project_access(READ_ROLES)),
) -> dict[str, Any]:
    try:
        return design_tools.recommend_method(goal, can_randomize=can_randomize, accessible_population=accessible_population)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

@router.get("/methodology-recommendation")
def methodology_recommendation(
    goal: str = Query(...),
    can_randomize: bool | None = Query(None),
    accessible_population: bool | None = Query(None),
    vulnerable_population: bool | None = Query(None),
    sensitive_topic: bool | None = Query(None),
    project: Project = Depends(project_access(READ_ROLES)),
) -> dict[str, Any]:
    try:
        return methodology_advisor.recommend(
            project.research_type,
            goal,
            human_participants=research_types.human_participants(project),
            can_randomize=can_randomize,
            accessible_population=accessible_population,
            vulnerable_population=vulnerable_population,
            sensitive_topic=sensitive_topic,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.get("/genre-outline")
def genre_outline(
    genre: str = Query(...),
    project: Project = Depends(project_access(READ_ROLES)),
) -> dict[str, Any]:
    try:
        sections = genre_templates.outline(genre)
    except genre_templates.GenreError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return {"genre": genre, "sections": sections, "note": "Starting outline only: edit it to fit the study and journal."}


@router.post("/methodology-advice")
def methodology_advice(
    goal: str = Query(...),
    can_randomize: bool | None = Query(None),
    accessible_population: bool | None = Query(None),
    vulnerable_population: bool | None = Query(None),
    sensitive_topic: bool | None = Query(None),
    project: Project = Depends(project_access(WRITE_ROLES)),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Turn deterministic methodology guidance into an advisory, reviewable suggestion."""
    try:
        recommendation = methodology_advisor.recommend(
            project.research_type, goal,
            human_participants=research_types.human_participants(project),
            can_randomize=can_randomize, accessible_population=accessible_population,
            vulnerable_population=vulnerable_population, sensitive_topic=sensitive_topic,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    require_ai_on(project)
    prompt = load_prompt(*METHODOLOGY_ADVICE_PROMPT)
    rendered = json.dumps(recommendation, sort_keys=True, ensure_ascii=False)
    try:
        llm = llm_for_project(get_settings(), project, purpose="methodology_advice", inputs=AiInputs.literature())
        result = llm.complete_json(
            prompt.system, prompt.render_user(recommendation=rendered),
            {"type": "object", "additionalProperties": False, "required": ["advice", "cautions"],
             "properties": {"advice": {"type": "string", "minLength": 1, "maxLength": 6000},
                            "cautions": {"type": "array", "items": {"type": "string", "maxLength": 1000}, "maxItems": 20}}},
        )
    except (LLMConfigurationError, LLMResponseError) as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    target_id = hashlib.sha256(f"{project.id}|{goal}|{rendered}".encode()).hexdigest()[:64]
    content = result["advice"].strip()
    if result["cautions"]:
        content += "\n\nCautions:\n" + "\n".join(f"- {str(item).strip()}" for item in result["cautions"])
    suggestion = suggestion_store.create_suggestion(
        db, project_id=project.id, target_kind="methodology", target_id=target_id,
        content=content, model_id=llm.model, prompt_version=prompt.ref,
        producing_agent="methodology-advice", evidence=[], guidance="Advice only. Review and decide yourself.",
        input_hash=hashlib.sha256(rendered.encode()).hexdigest(), input_chars=len(rendered),
    )
    audit.record(db, actor=audit.user_actor(user), action="methodology.advice_suggested",
                 project_id=project.id, payload={"suggestion_id": str(suggestion.id), "input_hash": suggestion.input_hash},
                 model_id=llm.model, prompt_version=prompt.ref)
    db.commit()
    return {"suggestion_id": suggestion.id, "advice": content, "model_id": llm.model,
            "prompt_version": prompt.ref, "deterministic_recommendation": recommendation,
            "note": "Suggestions only: no method, gate or project state was changed."}


@router.get("/saturation-guidance")
def saturation(
    design: str = Query(...),
    homogeneous: bool | None = Query(None),
    narrow_objective: bool | None = Query(None),
    project: Project = Depends(project_access(READ_ROLES)),
) -> dict[str, Any]:
    try:
        return saturation_guidance.saturation_guidance(design, homogeneous=homogeneous, narrow_objective=narrow_objective)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


@router.get("/sample-size")
def sample_size(
    test: str = Query(...),
    d: float | None = Query(None),
    p1: float | None = Query(None),
    p2: float | None = Query(None),
    r: float | None = Query(None),
    margin: float | None = Query(None),
    confidence: float | None = Query(None),
    p: float | None = Query(None),
    population: int | None = Query(None),
    f: float | None = Query(None),
    groups: int | None = Query(None),
    f2: float | None = Query(None),
    predictors: int | None = Query(None),
    alpha: float | None = Query(None),
    power: float | None = Query(None),
    sides: int | None = Query(None),
    attrition: float = Query(0.0),
    project: Project = Depends(project_access(READ_ROLES)),
) -> dict[str, Any]:
    values = {
        "d": d, "p1": p1, "p2": p2, "r": r, "margin": margin, "confidence": confidence,
        "p": p, "population": population,
        "f": f, "groups": groups, "f2": f2, "predictors": predictors, "alpha": alpha, "power": power, "sides": sides,
    }
    allowed = {
        "two_means": {"d", "alpha", "power", "sides"},
        "one_mean": {"d", "alpha", "power", "sides"},
        "two_proportions": {"p1", "p2", "alpha", "power", "sides"},
        "correlation": {"r", "alpha", "power", "sides"},
        "survey_proportion": {"margin", "confidence", "p", "population"},
        "anova_oneway": {"f", "groups", "alpha", "power"},
        "regression": {"f2", "predictors", "alpha", "power"},
    }
    if test not in allowed:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"test must be one of: {', '.join(design_tools.TESTS)}")
    stray = sorted(k for k, v in values.items() if v is not None and k not in allowed[test])
    if stray:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{test} does not use: {', '.join(stray)}")
    try:
        return design_tools.sample_size(test, values, attrition)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
