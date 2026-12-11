"""Read-only editing-profile registry exposure (T2-D).

Returns definitions only. ``rendering_implemented`` distinguishes the
one profile the current engine can render (``original``) from
registered profiles reserved for the future editing engine.
"""

from fastapi import APIRouter

from ..edit_profiles import list_edit_profiles
from ..schemas import EditProfileOut

router = APIRouter(prefix="/api", tags=["edit-profiles"])


@router.get("/edit-profiles", response_model=list[EditProfileOut])
def get_edit_profiles():
    return [
        EditProfileOut(
            id=profile.id,
            version=profile.version,
            display_name=profile.display_name,
            category=profile.category,
            output_kind=profile.output_kind,
            aspect_ratio=profile.aspect_ratio,
            target_width=profile.target_width,
            target_height=profile.target_height,
            resolution_policy=profile.resolution_policy,
            crop_strategy=profile.crop_strategy,
            caption_support=profile.caption_support,
            audio_processing=profile.audio_processing,
            rendering_implemented=profile.rendering_implemented,
            available=profile.available,
            description=profile.description,
        )
        for profile in list_edit_profiles()
    ]
