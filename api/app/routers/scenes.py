"""Scene management endpoints over the Stage 0 storyboard document."""

import hashlib
import json
from pathlib import Path

from e2mc.errors import DocumentError
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from ..deps import get_ai_provider, get_session
from ..models import Asset, Project, utcnow
from ..schemas import (
    SceneAssistRequest,
    SceneAssistResponse,
    SceneCreate,
    SceneImportPreview,
    SceneImportRequest,
    SceneListOut,
    SceneOut,
    SceneReorder,
    SceneUpdate,
    StoryboardAiApplyRequest,
    StoryboardAssistResponse,
    StoryboardSceneProposal,
)
from ..services import ai_service
from ..services.render_service import validate_document
from ..services.storyboard_service import StoryboardService, propose_scenes_from_script

router = APIRouter(prefix="/api", tags=["scenes"])


def _get_project(session: Session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _document(project: Project) -> dict:
    return json.loads(project.document_json)


def _scene_list(document: dict, document_json: str) -> SceneListOut:
    scenes = []
    start = 0.0
    for raw in document["scenes"]:
        scenes.append(
            SceneOut(
                id=raw["id"],
                title=raw.get("title"),
                subtitle=raw.get("subtitle"),
                duration_seconds=float(raw["duration_seconds"]),
                image=raw.get("image") or {},
                start_seconds=round(start, 3),
            )
        )
        start += float(raw["duration_seconds"])
    return SceneListOut(
        scenes=scenes,
        total_duration_seconds=round(start, 3),
        short_source_scene_id=document["short"]["source_scene_id"],
        document_revision=document_revision(document_json),
    )


STORYBOARD_CONFLICT_DETAIL = (
    "Storyboard changed since it was loaded. Refresh the storyboard and try again."
)
REVISION_HEADER = "x-storyboard-revision"


def document_revision(document_json: str) -> str:
    """Content hash identifying one exact stored storyboard revision."""
    return hashlib.sha256(document_json.encode("utf-8")).hexdigest()


def check_expected_revision(request, project: Project) -> None:
    """Fail fast with 409 when the client based its mutation on a stale
    revision (header absent = legacy/direct API callers keep CAS-only
    in-flight protection via save_document_cas)."""
    expected = request.headers.get(REVISION_HEADER) if request is not None else None
    if expected and expected != document_revision(project.document_json):
        raise HTTPException(status_code=409, detail=STORYBOARD_CONFLICT_DETAIL)


def save_document_cas(
    session: Session,
    project_id: str,
    expected_json: str,
    new_document: dict,
    extra_values: dict | None = None,
) -> None:
    """Atomically replace the storyboard only if it is unchanged since load.

    Optimistic concurrency: the UPDATE matches only the exact document
    revision the caller based its mutation on. Zero matched rows means a
    concurrent mutation landed first — a controlled 409, never a silent
    last-write-wins overwrite. Callers validate before invoking this.
    """
    values = {"document_json": json.dumps(new_document), "updated_at": utcnow()}
    if extra_values:
        values.update(extra_values)
    result = session.execute(
        sa_update(Project)
        .where(Project.id == project_id, Project.document_json == expected_json)
        .values(values)
    )
    if result.rowcount != 1:
        session.rollback()
        raise HTTPException(status_code=409, detail=STORYBOARD_CONFLICT_DETAIL)


def _save_document(
    session: Session, project: Project, document: dict, expected_json: str
) -> None:
    try:
        validate_document(document)
    except Exception as exc:  # noqa: BLE001 - surface validation failures as 422
        raise HTTPException(status_code=422, detail=f"Invalid storyboard: {exc}") from exc
    save_document_cas(session, project.id, expected_json, document)
    session.commit()
    session.refresh(project)


def _mutate(session: Session, project: Project, operation, request=None) -> SceneListOut:
    check_expected_revision(request, project)
    expected_json = project.document_json
    service = StoryboardService(_document(project))
    try:
        operation(service)
    except DocumentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    document = service.normalize()
    _save_document(session, project, document, expected_json)
    return _scene_list(document, project.document_json)


@router.get("/projects/{project_id}/scenes", response_model=SceneListOut)
def list_scenes(project_id: str, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _scene_list(_document(project), project.document_json)


@router.post("/projects/{project_id}/scenes", response_model=SceneListOut, status_code=201)
def add_scene(project_id: str, payload: SceneCreate, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _mutate(
        session,
        project,
        lambda service: service.add_scene(
            title=payload.title,
            subtitle=payload.subtitle,
            duration_seconds=payload.duration_seconds,
            seed=payload.seed,
        ),
        request=request,
    )


@router.post("/projects/{project_id}/scenes/reorder", response_model=SceneListOut)
def reorder_scenes(project_id: str, payload: SceneReorder, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _mutate(session, project, lambda service: service.reorder(payload.order), request=request)


@router.post("/projects/{project_id}/scenes/import/preview", response_model=SceneImportPreview)
def preview_import(project_id: str, payload: SceneImportRequest, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    document = _document(project)
    proposed = _propose(project, document)
    total = round(sum(float(s["duration_seconds"]) for s in proposed), 3)
    return SceneImportPreview(
        mode=payload.mode,
        scenes=[
            SceneOut(
                id=s["id"],
                title=s.get("title"),
                subtitle=s.get("subtitle"),
                duration_seconds=float(s["duration_seconds"]),
                image=s["image"],
            )
            for s in proposed
        ],
        total_duration_seconds=total,
    )


@router.post("/projects/{project_id}/scenes/import", response_model=SceneListOut)
def apply_import(project_id: str, payload: SceneImportRequest, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    document = _document(project)
    proposed = _propose(project, document)

    def operation(service: StoryboardService) -> None:
        if payload.mode == "replace":
            service.document["scenes"] = proposed
        else:
            service.scenes.extend(proposed)

    return _mutate(session, project, operation, request=request)


@router.post(
    "/projects/{project_id}/storyboard/assist", response_model=StoryboardAssistResponse
)
def assist_storyboard(
    project_id: str,
    session: Session = Depends(get_session),
    provider=Depends(get_ai_provider),
):
    """Generate an AI storyboard proposal from the saved script (no writes)."""
    project = _get_project(session, project_id)
    if provider is None:
        raise HTTPException(status_code=503, detail="AI assistance is not configured.")
    if project.script is None or not project.script.content.strip():
        raise HTTPException(
            status_code=409, detail="Write a script before drafting a storyboard."
        )
    if len(project.script.content) > ai_service.MAX_STORYBOARD_SCRIPT_CHARS:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Script is too long for AI drafting "
                f"(max {ai_service.MAX_STORYBOARD_SCRIPT_CHARS} characters)."
            ),
        )
    document = _document(project)
    try:
        scenes, _prompt_version = ai_service.storyboard_draft(
            provider,
            project_id=project.id,
            project_title=project.name,
            project_description=project.description,
            script_content=project.script.content,
        )
    except ai_service.AiTimeout as exc:
        raise HTTPException(status_code=504, detail="AI provider timed out. Please try again.") from exc
    except ai_service.AiBadResponse as exc:
        raise HTTPException(
            status_code=502, detail="AI provider returned an unusable response."
        ) from exc
    except ai_service.AiProviderError as exc:
        raise HTTPException(status_code=502, detail="AI provider request failed.") from exc
    return StoryboardAssistResponse(
        scenes=[StoryboardSceneProposal(**scene) for scene in scenes],
        total_duration_seconds=round(sum(s["duration_seconds"] for s in scenes), 3),
        model=provider.model,
    )


@router.post(
    "/projects/{project_id}/scenes/{scene_id}/assist", response_model=SceneAssistResponse
)
def assist_scene(
    project_id: str,
    scene_id: str,
    payload: SceneAssistRequest,
    session: Session = Depends(get_session),
    provider=Depends(get_ai_provider),
):
    """Return a refinement proposal for one scene (no writes)."""
    project = _get_project(session, project_id)
    if provider is None:
        raise HTTPException(status_code=503, detail="AI assistance is not configured.")
    scenes = _document(project)["scenes"]
    index = next((i for i, s in enumerate(scenes) if s.get("id") == scene_id), None)
    if index is None:
        raise HTTPException(status_code=404, detail="Scene not found.")
    try:
        proposal = ai_service.refine_scene(
            provider,
            project_id=project.id,
            project_title=project.name,
            scene=scenes[index],
            previous=scenes[index - 1] if index > 0 else None,
            following=scenes[index + 1] if index + 1 < len(scenes) else None,
            instruction=(payload.instruction or "").strip(),
        )
    except ai_service.AiTimeout as exc:
        raise HTTPException(status_code=504, detail="AI provider timed out. Please try again.") from exc
    except ai_service.AiBadResponse as exc:
        raise HTTPException(
            status_code=502, detail="AI provider returned an unusable response."
        ) from exc
    except ai_service.AiProviderError as exc:
        raise HTTPException(status_code=502, detail="AI provider request failed.") from exc
    return SceneAssistResponse(
        title=proposal.title,
        subtitle=proposal.subtitle,
        duration_seconds=proposal.duration_seconds,
        model=proposal.model,
    )


@router.post("/projects/{project_id}/scenes/import/ai/apply", response_model=SceneListOut)
def apply_ai_storyboard(
    project_id: str,
    payload: StoryboardAiApplyRequest,
    request: Request,
    session: Session = Depends(get_session),
):
    """Persist a reviewed AI proposal. Every client field is re-validated and
    scene objects are reconstructed server-side (ids, generated images)."""
    project = _get_project(session, project_id)

    def operation(service: StoryboardService) -> None:
        if payload.mode == "replace":
            service.document["scenes"] = []
        for index, scene in enumerate(payload.scenes, start=1):
            service.add_scene(
                title=scene.title.strip() or f"Scene {index}",
                subtitle=scene.subtitle,
                duration_seconds=scene.duration_seconds,
                seed=scene.seed,
            )

    return _mutate(session, project, operation, request=request)


@router.patch("/projects/{project_id}/scenes/{scene_id}", response_model=SceneListOut)
def update_scene(
    project_id: str,
    scene_id: str,
    payload: SceneUpdate,
    request: Request,
    session: Session = Depends(get_session),
):
    project = _get_project(session, project_id)
    if payload.asset_id is not None and payload.image_path is not None:
        raise HTTPException(
            status_code=422,
            detail="Send either asset_id or image_path, not both.",
        )

    image_path = payload.image_path
    if payload.asset_id is not None:
        asset = (
            session.query(Asset)
            .filter(Asset.id == payload.asset_id, Asset.project_id == project.id)
            .first()
        )
        if asset is None:
            raise HTTPException(status_code=404, detail="Asset not found.")
        candidate = request.app.state.settings.projects_dir / project.id / "assets" / asset.filename
        if not candidate.is_file():
            raise HTTPException(status_code=422, detail="Asset file not found.")
        image_path = str(candidate)

    if image_path is not None:
        assets_dir = (request.app.state.settings.projects_dir / project_id / "assets").resolve()
        candidate = Path(image_path)
        try:
            candidate.resolve().relative_to(assets_dir)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="Local images must be uploaded assets of this project.",
            ) from exc
        if not candidate.is_file():
            raise HTTPException(status_code=422, detail="Asset file not found.")
    return _mutate(
        session,
        project,
        lambda service: service.update_scene(
            scene_id,
            title=payload.title,
            subtitle=payload.subtitle,
            duration_seconds=payload.duration_seconds,
            seed=payload.seed,
            image_path=image_path,
        ),
        request=request,
    )


@router.delete("/projects/{project_id}/scenes/{scene_id}", response_model=SceneListOut)
def delete_scene(project_id: str, scene_id: str, request: Request, session: Session = Depends(get_session)):
    project = _get_project(session, project_id)
    return _mutate(session, project, lambda service: service.delete_scene(scene_id), request=request)


def _propose(project: Project, document: dict) -> list:
    if project.script is None or not project.script.content.strip():
        raise HTTPException(status_code=409, detail="Write a script before importing it into the storyboard.")
    proposed = propose_scenes_from_script(
        project.script.content,
        [s["id"] for s in document["scenes"]],
        document["documentary"]["width"],
        document["documentary"]["height"],
    )
    if not proposed:
        raise HTTPException(status_code=422, detail="The script has no sections to import.")
    return proposed
