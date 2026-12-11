"""Versioned editing-profile registry (T2-D).

A registry entry is a *definition*, not a capability claim. Four states
are kept strictly separate:

- **registered** — present in this registry;
- **schema-valid** — passes the structural checks in ``validate_registry``;
- **rendering-implemented** — the clip engine can actually render it
  today (only ``original``);
- **available** — may be referenced by stored automation profiles.

Only ``original`` is rendering-implemented. The vertical/square/long and
compilation entries describe intended targets for the future editing
engine (T6); referencing them in a saved profile stores intent only and
must never be presented to users as production-ready output.
"""

from dataclasses import dataclass
from typing import Optional

CATEGORIES = ("clip", "compilation")
RESOLUTION_POLICIES = ("source", "fixed")
CROP_STRATEGIES = ("none", "center_crop", "pad", "blur_pad")
CAPTION_SUPPORTS = ("none",)
AUDIO_PROCESSINGS = ("passthrough", "none")


@dataclass(frozen=True)
class EditProfile:
    id: str
    version: int
    display_name: str
    category: str  # clip | compilation
    output_kind: Optional[str]  # shorts | long_form | compilation | None
    aspect_ratio: Optional[str]  # "9:16" | ... | None (source)
    target_width: Optional[int]
    target_height: Optional[int]
    resolution_policy: str  # source | fixed
    crop_strategy: str
    caption_support: str  # engine support today: "none" for every profile
    audio_processing: str
    rendering_implemented: bool
    description: str

    @property
    def available(self) -> bool:
        """Registered profiles may be referenced by saved automation profiles."""
        return True


def _not_yet(what: str) -> str:
    return f"Registered for future use; {what} — not yet implemented by the rendering engine."


REGISTRY: dict[str, EditProfile] = {
    profile.id: profile
    for profile in (
        EditProfile(
            id="original",
            version=1,
            display_name="Original",
            category="clip",
            output_kind=None,
            aspect_ratio=None,
            target_width=None,
            target_height=None,
            resolution_policy="source",
            crop_strategy="none",
            caption_support="none",
            audio_processing="passthrough",
            rendering_implemented=True,
            description="Source-aspect trim rendered by the current clip engine.",
        ),
        EditProfile(
            id="shorts_9x16",
            version=1,
            display_name="Shorts (9:16)",
            category="clip",
            output_kind="shorts",
            aspect_ratio="9:16",
            target_width=1080,
            target_height=1920,
            resolution_policy="fixed",
            crop_strategy="center_crop",
            caption_support="none",
            audio_processing="passthrough",
            rendering_implemented=False,
            description=_not_yet("vertical reframing and caption burn-in"),
        ),
        EditProfile(
            id="long_16x9",
            version=1,
            display_name="Long-form (16:9)",
            category="clip",
            output_kind="long_form",
            aspect_ratio="16:9",
            target_width=1920,
            target_height=1080,
            resolution_policy="fixed",
            crop_strategy="center_crop",
            caption_support="none",
            audio_processing="passthrough",
            rendering_implemented=False,
            description=_not_yet("fixed-canvas long-form rendering"),
        ),
        EditProfile(
            id="square_1x1",
            version=1,
            display_name="Square (1:1)",
            category="clip",
            output_kind=None,
            aspect_ratio="1:1",
            target_width=1080,
            target_height=1080,
            resolution_policy="fixed",
            crop_strategy="center_crop",
            caption_support="none",
            audio_processing="passthrough",
            rendering_implemented=False,
            description=_not_yet("square reframing"),
        ),
        EditProfile(
            id="compilation",
            version=1,
            display_name="Compilation",
            category="compilation",
            output_kind="compilation",
            aspect_ratio=None,
            target_width=None,
            target_height=None,
            resolution_policy="source",
            crop_strategy="none",
            caption_support="none",
            audio_processing="passthrough",
            rendering_implemented=False,
            description=_not_yet("multi-clip compilation assembly"),
        ),
    )
}


def validate_registry(registry: dict[str, EditProfile] | None = None) -> None:
    """Structural integrity checks over the registry (raises ValueError)."""
    registry = REGISTRY if registry is None else registry
    if "original" not in registry:
        raise ValueError("edit-profile registry must contain the 'original' profile")
    for profile in registry.values():
        if profile.id not in registry or registry[profile.id] is not profile:
            raise ValueError(f"registry key mismatch for profile {profile.id!r}")
        if not isinstance(profile.version, int) or isinstance(profile.version, bool) or profile.version < 1:
            raise ValueError(f"profile {profile.id!r} has invalid version {profile.version!r}")
        if profile.category not in CATEGORIES:
            raise ValueError(f"profile {profile.id!r} has invalid category {profile.category!r}")
        if profile.resolution_policy not in RESOLUTION_POLICIES:
            raise ValueError(f"profile {profile.id!r} has invalid resolution policy")
        if profile.crop_strategy not in CROP_STRATEGIES:
            raise ValueError(f"profile {profile.id!r} has invalid crop strategy")
        if profile.caption_support not in CAPTION_SUPPORTS:
            raise ValueError(f"profile {profile.id!r} has invalid caption support")
        if profile.audio_processing not in AUDIO_PROCESSINGS:
            raise ValueError(f"profile {profile.id!r} has invalid audio processing")
        if profile.aspect_ratio is not None:
            parts = profile.aspect_ratio.split(":")
            if len(parts) != 2 or not all(p.isdigit() and int(p) > 0 for p in parts):
                raise ValueError(f"profile {profile.id!r} has invalid aspect ratio")
        width, height = profile.target_width, profile.target_height
        if (width is None) != (height is None):
            raise ValueError(f"profile {profile.id!r} must set both target dimensions or neither")
        if width is not None:
            if width <= 0 or height <= 0 or width % 2 or height % 2:
                raise ValueError(f"profile {profile.id!r} target dimensions must be positive and even")
            if profile.resolution_policy != "fixed":
                raise ValueError(f"profile {profile.id!r} fixed dimensions require resolution_policy='fixed'")
        if profile.id == "original" and not profile.rendering_implemented:
            raise ValueError("the 'original' profile must remain rendering-implemented")


def list_edit_profiles() -> list[EditProfile]:
    return list(REGISTRY.values())


def get_edit_profile(profile_id: str) -> EditProfile:
    try:
        return REGISTRY[profile_id]
    except KeyError:
        raise KeyError(f"Unknown edit profile: {profile_id}") from None


def is_rendering_implemented(profile_id: str) -> bool:
    profile = REGISTRY.get(profile_id)
    return bool(profile and profile.rendering_implemented)


def validate_edit_profile_ids(profile_ids) -> list[str]:
    """Validate referenced edit-profile ids; returns them as a clean list."""
    cleaned: list[str] = []
    for profile_id in profile_ids:
        if not isinstance(profile_id, str) or profile_id not in REGISTRY:
            raise ValueError(f"Unknown edit profile: {profile_id!r}")
        if profile_id not in cleaned:
            cleaned.append(profile_id)
    return cleaned


validate_registry()
