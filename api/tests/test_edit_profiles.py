"""T2-D: editing-profile registry integrity and capability honesty."""

import pytest

from api.app.edit_profiles import (
    REGISTRY,
    get_edit_profile,
    is_rendering_implemented,
    list_edit_profiles,
    validate_edit_profile_ids,
    validate_registry,
)
from api.app.models import ClipJob

EXPECTED_IDS = {"original", "shorts_9x16", "long_16x9", "square_1x1", "compilation"}


def test_registry_passes_structural_validation():
    validate_registry()  # must not raise


def test_registry_contains_exactly_the_planned_profiles():
    assert set(REGISTRY) == EXPECTED_IDS
    assert [p.id for p in list_edit_profiles()] == list(REGISTRY)


def test_only_original_is_rendering_implemented():
    assert get_edit_profile("original").rendering_implemented is True
    for profile_id in EXPECTED_IDS - {"original"}:
        assert get_edit_profile(profile_id).rendering_implemented is False
        assert is_rendering_implemented(profile_id) is False
    assert is_rendering_implemented("original") is True
    assert is_rendering_implemented("does-not-exist") is False


def test_unimplemented_profiles_do_not_claim_engine_capabilities():
    for profile in REGISTRY.values():
        # The engine renders no captions and applies no loudness work
        # today, for any profile — the registry must say so.
        assert profile.caption_support == "none"
        assert profile.audio_processing in ("passthrough", "none")


def test_profile_definitions_are_well_formed():
    shorts = get_edit_profile("shorts_9x16")
    assert (shorts.target_width, shorts.target_height) == (1080, 1920)
    assert shorts.aspect_ratio == "9:16"
    assert shorts.category == "clip"
    assert shorts.output_kind == "shorts"

    long_form = get_edit_profile("long_16x9")
    assert (long_form.target_width, long_form.target_height) == (1920, 1080)
    assert long_form.output_kind == "long_form"

    square = get_edit_profile("square_1x1")
    assert (square.target_width, square.target_height) == (1080, 1080)

    compilation = get_edit_profile("compilation")
    assert compilation.category == "compilation"
    assert compilation.output_kind == "compilation"
    assert compilation.target_width is None and compilation.target_height is None

    original = get_edit_profile("original")
    assert original.resolution_policy == "source"
    assert original.target_width is None and original.target_height is None
    assert original.crop_strategy == "none"

    for profile in REGISTRY.values():
        assert profile.version >= 1
        assert profile.available is True  # registered ⇒ referencable in profiles


def test_unknown_profile_lookup_raises():
    with pytest.raises(KeyError):
        get_edit_profile("nope")


def test_validate_edit_profile_ids_rejects_unknown_and_dedupes():
    assert validate_edit_profile_ids(["original", "shorts_9x16", "original"]) == [
        "original",
        "shorts_9x16",
    ]
    with pytest.raises(ValueError):
        validate_edit_profile_ids(["original", "hologram_8k"])


def test_clipjob_profile_default_remains_original():
    default = ClipJob.__table__.c.profile.default
    assert default is not None and default.arg == "original"


def test_edit_profiles_endpoint_exposes_capability_honestly(client):
    resp = client.get("/api/edit-profiles")
    assert resp.status_code == 200
    profiles = {p["id"]: p for p in resp.json()}
    assert set(profiles) == EXPECTED_IDS
    assert profiles["original"]["rendering_implemented"] is True
    for profile_id in EXPECTED_IDS - {"original"}:
        assert profiles[profile_id]["rendering_implemented"] is False
        assert "not yet implemented" in profiles[profile_id]["description"]
