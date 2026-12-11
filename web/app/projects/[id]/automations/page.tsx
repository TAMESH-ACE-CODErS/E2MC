"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { Notice } from "@/components/Notice";
import { ProjectNav } from "@/components/ProjectNav";
import { Shell } from "@/components/Shell";
import { api, ApiError, isAbortError } from "@/lib/api";
import type { AutomationProfile, AutomationProfileInput, EditProfile } from "@/lib/types";

const OUTPUT_KINDS = [
  { id: "shorts", label: "Shorts" },
  { id: "long_form", label: "Long-form clips" },
  { id: "compilation", label: "Compilations" },
] as const;

type OutputKind = (typeof OUTPUT_KINDS)[number]["id"];

const OUTPUT_LABELS: Record<string, string> = Object.fromEntries(
  OUTPUT_KINDS.map((kind) => [kind.id, kind.label]),
);

interface ProfileFormState {
  name: string;
  description: string;
  enabled: boolean;
  outputs: Record<OutputKind, boolean>;
  counts: Record<OutputKind, string>;
  minDuration: string;
  maxDuration: string;
  theme: string;
  audience: string;
  language: string;
  editProfileIds: string[];
}

function emptyForm(): ProfileFormState {
  return {
    name: "",
    description: "",
    enabled: true,
    outputs: { shorts: false, long_form: false, compilation: false },
    counts: { shorts: "3", long_form: "1", compilation: "1" },
    minDuration: "",
    maxDuration: "",
    theme: "",
    audience: "",
    language: "",
    editProfileIds: [],
  };
}

function formFromProfile(profile: AutomationProfile): ProfileFormState {
  const outputs: Record<OutputKind, boolean> = { shorts: false, long_form: false, compilation: false };
  const counts: Record<OutputKind, string> = { shorts: "3", long_form: "1", compilation: "1" };
  for (const kind of OUTPUT_KINDS) {
    outputs[kind.id] = profile.outputs.includes(kind.id);
    const count = profile.output_counts[kind.id];
    if (typeof count === "number") counts[kind.id] = String(count);
  }
  return {
    name: profile.name,
    description: profile.description,
    enabled: profile.enabled,
    outputs,
    counts,
    minDuration: profile.min_duration_seconds != null ? String(profile.min_duration_seconds) : "",
    maxDuration: profile.max_duration_seconds != null ? String(profile.max_duration_seconds) : "",
    theme: profile.theme,
    audience: profile.audience,
    language: profile.language,
    editProfileIds: [...profile.edit_profile_ids],
  };
}

function profileSummary(profile: AutomationProfile): string {
  const parts: string[] = [];
  for (const kind of profile.outputs) {
    const count = profile.output_counts[kind];
    const label = OUTPUT_LABELS[kind] ?? kind;
    parts.push(typeof count === "number" ? `${label} ×${count}` : label);
  }
  if (profile.min_duration_seconds != null && profile.max_duration_seconds != null) {
    parts.push(`${profile.min_duration_seconds}s–${profile.max_duration_seconds}s clips`);
  } else if (profile.min_duration_seconds != null) {
    parts.push(`minimum ${profile.min_duration_seconds}s`);
  } else if (profile.max_duration_seconds != null) {
    parts.push(`maximum ${profile.max_duration_seconds}s`);
  }
  if (profile.language) parts.push(profile.language);
  return parts.join(" · ") || "No outputs configured";
}

/** Map a 422 ApiError (pydantic detail array or plain string) to fields. */
function mapServerErrors(err: unknown, fallback: string): { fields: Record<string, string>; form: string | null } {
  if (!(err instanceof ApiError)) return { fields: {}, form: fallback };
  try {
    const parsed: unknown = JSON.parse(err.message);
    if (Array.isArray(parsed)) {
      const fields: Record<string, string> = {};
      for (const item of parsed) {
        const loc = (item as { loc?: unknown })?.loc;
        const msg = (item as { msg?: unknown })?.msg;
        if (Array.isArray(loc) && typeof msg === "string") {
          const field = String(loc[loc.length - 1]);
          if (!fields[field]) fields[field] = msg;
        }
      }
      if (Object.keys(fields).length > 0) return { fields, form: null };
    }
  } catch {
    /* plain-string detail falls through */
  }
  return { fields: {}, form: err.message || fallback };
}

export default function AutomationsPage() {
  const { id } = useParams<{ id: string }>();
  const [profiles, setProfiles] = useState<AutomationProfile[] | null>(null);
  const [profilesError, setProfilesError] = useState<string | null>(null);
  const [registry, setRegistry] = useState<EditProfile[] | null>(null);
  const [registryError, setRegistryError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState<ProfileFormState>(emptyForm);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const profilesAbort = useRef<AbortController | null>(null);
  const registryAbort = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      profilesAbort.current?.abort();
      registryAbort.current?.abort();
    },
    [],
  );

  const loadProfiles = useCallback(async () => {
    profilesAbort.current?.abort();
    const controller = new AbortController();
    profilesAbort.current = controller;
    try {
      const list = await api.listAutomationProfiles(id, controller.signal);
      setProfiles(Array.isArray(list) ? list : []);
      setProfilesError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setProfilesError(err instanceof ApiError ? err.message : "Failed to load automation profiles.");
    }
  }, [id]);

  const loadRegistry = useCallback(async () => {
    registryAbort.current?.abort();
    const controller = new AbortController();
    registryAbort.current = controller;
    try {
      const list = await api.listEditProfiles(controller.signal);
      setRegistry(Array.isArray(list) ? list : []);
      setRegistryError(null);
    } catch (err) {
      if (isAbortError(err)) return;
      setRegistryError(err instanceof ApiError ? err.message : "Failed to load editing profiles.");
    }
  }, []);

  useEffect(() => {
    void loadProfiles();
    void loadRegistry();
  }, [loadProfiles, loadRegistry]);

  function updateForm(patch: Partial<ProfileFormState>) {
    setForm((prev) => ({ ...prev, ...patch }));
  }

  function startEdit(profile: AutomationProfile) {
    setEditingId(profile.id);
    setForm(formFromProfile(profile));
    setFieldErrors({});
    setFormError(null);
    setNotice(null);
  }

  function cancelEdit() {
    setEditingId(null);
    setForm(emptyForm());
    setFieldErrors({});
    setFormError(null);
  }

  function buildPayload(): { payload: AutomationProfileInput } | { errors: Record<string, string> } {
    const errors: Record<string, string> = {};
    const outputs: string[] = [];
    const outputCounts: Record<string, number> = {};
    for (const kind of OUTPUT_KINDS) {
      if (!form.outputs[kind.id]) continue;
      outputs.push(kind.id);
      const raw = form.counts[kind.id].trim();
      const count = Number(raw);
      if (raw === "" || !Number.isInteger(count) || count < 0 || count > 100) {
        errors[`count_${kind.id}`] = `Enter a whole number between 0 and 100 for ${kind.label}.`;
      } else {
        outputCounts[kind.id] = count;
      }
    }
    const parseDuration = (raw: string, field: string): number | null => {
      const trimmed = raw.trim();
      if (trimmed === "") return null;
      const value = Number(trimmed);
      if (!Number.isFinite(value) || value <= 0) {
        errors[field] = "Enter a positive number of seconds, or leave empty.";
        return null;
      }
      return value;
    };
    const minDuration = parseDuration(form.minDuration, "min_duration_seconds");
    const maxDuration = parseDuration(form.maxDuration, "max_duration_seconds");
    if (minDuration != null && maxDuration != null && minDuration > maxDuration) {
      errors.max_duration_seconds = "Maximum must be at least the minimum.";
    }
    if (!form.name.trim()) {
      errors.name = "Give this profile a name.";
    }
    if (Object.keys(errors).length > 0) return { errors };
    return {
      payload: {
        name: form.name.trim(),
        description: form.description,
        enabled: form.enabled,
        outputs,
        output_counts: outputCounts,
        min_duration_seconds: minDuration,
        max_duration_seconds: maxDuration,
        theme: form.theme,
        audience: form.audience,
        language: form.language.trim(),
        edit_profile_ids: form.editProfileIds,
      },
    };
  }

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    const built = buildPayload();
    if ("errors" in built) {
      setFieldErrors(built.errors);
      setFormError(null);
      return;
    }
    setBusy(true);
    setFieldErrors({});
    setFormError(null);
    try {
      if (editingId) {
        await api.updateAutomationProfile(id, editingId, built.payload);
        setNotice(`Profile "${built.payload.name}" updated.`);
      } else {
        await api.createAutomationProfile(id, built.payload);
        setNotice(`Profile "${built.payload.name}" saved.`);
      }
      cancelEdit();
      await loadProfiles();
    } catch (err) {
      const mapped = mapServerErrors(err, "Failed to save this profile.");
      setFieldErrors(mapped.fields);
      setFormError(mapped.form);
    } finally {
      setBusy(false);
    }
  }

  async function onDelete(profile: AutomationProfile) {
    if (busy) return;
    if (
      !window.confirm(
        `Delete automation profile "${profile.name}"? This only removes the saved settings.`,
      )
    ) {
      return;
    }
    setBusy(true);
    setFormError(null);
    try {
      await api.deleteAutomationProfile(id, profile.id);
      setNotice(`Profile "${profile.name}" deleted.`);
      if (editingId === profile.id) cancelEdit();
      await loadProfiles();
    } catch (err) {
      setFormError(err instanceof ApiError ? err.message : "Failed to delete this profile.");
    } finally {
      setBusy(false);
    }
  }

  function toggleEditProfile(profileId: string, checked: boolean) {
    setForm((prev) => ({
      ...prev,
      editProfileIds: checked
        ? [...prev.editProfileIds, profileId]
        : prev.editProfileIds.filter((existing) => existing !== profileId),
    }));
  }

  const fieldError = (field: string) =>
    fieldErrors[field] ? (
      <p className="field-error" role="alert">
        {fieldErrors[field]}
      </p>
    ) : null;

  return (
    <Shell>
      <div className="breadcrumb">
        <Link href="/">Projects</Link> / <Link href={`/projects/${id}`}>Project</Link> / Automation
      </div>
      <div className="page-head">
        <div>
          <h1>Automation profiles</h1>
          <p className="page-sub">
            Reusable settings for future automated clip production in this project.
          </p>
        </div>
      </div>
      <ProjectNav projectId={id} />

      <div className="notice-banner" role="status">
        <span>
          Profiles only save settings. Running a profile automatically isn’t available yet —
          nothing in E2MC processes videos by itself from a saved profile. Use the{" "}
          <Link href={`/projects/${id}/create`}>Creator Studio</Link> to produce clips today.
        </span>
      </div>
      {notice && <Notice message={notice} onDismiss={() => setNotice(null)} />}

      <section className="panel" aria-label="Saved automation profiles">
        <div className="panel-title">
          <h2>Saved profiles</h2>
          {profiles !== null && (
            <span className="row-meta">
              {profiles.length} {profiles.length === 1 ? "profile" : "profiles"}
            </span>
          )}
        </div>

        {profilesError && (
          <div className="error-banner" role="alert">
            <span>{profilesError}</span>
            <button className="btn btn-sm btn-ghost" onClick={() => void loadProfiles()}>
              Retry
            </button>
          </div>
        )}
        {profiles === null && !profilesError && <p className="loading">Loading profiles…</p>}
        {profiles !== null && profiles.length === 0 && (
          <div className="empty">
            <div className="empty-title">No automation profiles yet</div>
            <p>
              Save your usual theme, outputs and durations once, below. Profiles don’t run
              anything by themselves yet — they simply keep your choices ready.
            </p>
          </div>
        )}
        {profiles !== null && profiles.length > 0 && (
          <ul className="profile-list">
            {profiles.map((profile) => (
              <li key={profile.id} className="profile-card">
                <div className="profile-card-main">
                  <span className="row-title">{profile.name}</span>
                  <span className={`chip ${profile.enabled ? "chip-active" : "chip-archived"}`}>
                    {profile.enabled ? "Enabled" : "Disabled"}
                  </span>
                  <div className="row-meta">{profileSummary(profile)}</div>
                  {profile.theme && <div className="row-desc">{profile.theme}</div>}
                </div>
                <div className="row-actions">
                  <button className="btn btn-sm" onClick={() => startEdit(profile)} disabled={busy}>
                    Edit
                  </button>
                  <button
                    className="btn btn-sm btn-ghost btn-danger"
                    onClick={() => void onDelete(profile)}
                    disabled={busy}
                  >
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel" aria-label={editingId ? "Edit automation profile" : "Create automation profile"}>
        <div className="panel-title">
          <h2>{editingId ? "Edit profile" : "Create a profile"}</h2>
          {editingId && (
            <button className="btn btn-sm btn-ghost" onClick={cancelEdit} disabled={busy}>
              Cancel editing
            </button>
          )}
        </div>
        {formError && (
          <div className="error-banner" role="alert">
            <span>{formError}</span>
          </div>
        )}
        <form onSubmit={onSubmit} noValidate>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="profile-name">Profile name</label>
              <input
                id="profile-name"
                className="input"
                value={form.name}
                maxLength={200}
                onChange={(e) => updateForm({ name: e.target.value })}
                aria-invalid={fieldErrors.name ? true : undefined}
              />
              {fieldError("name")}
            </div>
            <div className="field">
              <label htmlFor="profile-language">Content language</label>
              <input
                id="profile-language"
                className="input"
                value={form.language}
                maxLength={35}
                placeholder="e.g. en or en-US (optional)"
                onChange={(e) => updateForm({ language: e.target.value })}
                aria-invalid={fieldErrors.language ? true : undefined}
              />
              {fieldError("language")}
            </div>
          </div>

          <div className="field" style={{ marginTop: 12 }}>
            <label htmlFor="profile-description">Description (optional)</label>
            <textarea
              id="profile-description"
              className="textarea"
              rows={2}
              value={form.description}
              maxLength={2000}
              onChange={(e) => updateForm({ description: e.target.value })}
            />
          </div>

          <fieldset className="form-fieldset">
            <legend>Outputs</legend>
            <p className="field-hint">
              Preferences for future automated runs. Nothing is rendered from a profile yet.
            </p>
            {OUTPUT_KINDS.map((kind) => (
              <div className="check-row" key={kind.id}>
                <label>
                  <input
                    type="checkbox"
                    className="clip-select"
                    checked={form.outputs[kind.id]}
                    onChange={(e) =>
                      updateForm({
                        outputs: { ...form.outputs, [kind.id]: e.target.checked },
                      })
                    }
                  />
                  {kind.label}
                </label>
                <input
                  type="number"
                  className="input input-count"
                  aria-label={`How many ${kind.label.toLowerCase()} per run`}
                  min={0}
                  max={100}
                  step={1}
                  disabled={!form.outputs[kind.id]}
                  value={form.counts[kind.id]}
                  onChange={(e) =>
                    updateForm({ counts: { ...form.counts, [kind.id]: e.target.value } })
                  }
                />
                <span className="field-hint">per run</span>
              </div>
            ))}
            {fieldError("outputs")}
            {fieldError("output_counts")}
            {OUTPUT_KINDS.map((kind) => fieldError(`count_${kind.id}`))}
          </fieldset>

          <div className="form-grid">
            <div className="field">
              <label htmlFor="profile-min-duration">Minimum clip length (seconds)</label>
              <input
                id="profile-min-duration"
                className="input"
                inputMode="decimal"
                value={form.minDuration}
                placeholder="No minimum"
                onChange={(e) => updateForm({ minDuration: e.target.value })}
                aria-invalid={fieldErrors.min_duration_seconds ? true : undefined}
              />
              {fieldError("min_duration_seconds")}
            </div>
            <div className="field">
              <label htmlFor="profile-max-duration">Maximum clip length (seconds)</label>
              <input
                id="profile-max-duration"
                className="input"
                inputMode="decimal"
                value={form.maxDuration}
                placeholder="No maximum"
                onChange={(e) => updateForm({ maxDuration: e.target.value })}
                aria-invalid={fieldErrors.max_duration_seconds ? true : undefined}
              />
              {fieldError("max_duration_seconds")}
            </div>
            <div className="field">
              <label htmlFor="profile-theme">Theme / topic</label>
              <input
                id="profile-theme"
                className="input"
                value={form.theme}
                maxLength={2000}
                onChange={(e) => updateForm({ theme: e.target.value })}
              />
              {fieldError("theme")}
            </div>
            <div className="field">
              <label htmlFor="profile-audience">Target audience</label>
              <input
                id="profile-audience"
                className="input"
                value={form.audience}
                maxLength={500}
                onChange={(e) => updateForm({ audience: e.target.value })}
              />
              {fieldError("audience")}
            </div>
          </div>

          <fieldset className="form-fieldset">
            <legend>Editing profiles</legend>
            <p className="field-hint">
              Registered rendering styles a future run may use. Only “Original” renders today.
            </p>
            {registryError && (
              <div className="error-banner" role="alert">
                <span>{registryError}</span>
                <button className="btn btn-sm btn-ghost" onClick={() => void loadRegistry()}>
                  Retry
                </button>
              </div>
            )}
            {registry === null && !registryError && <p className="loading">Loading editing profiles…</p>}
            {registry !== null &&
              registry.map((profile) => (
                <label className="check-row check-row-label" key={profile.id}>
                  <input
                    type="checkbox"
                    className="clip-select"
                    checked={form.editProfileIds.includes(profile.id)}
                    onChange={(e) => toggleEditProfile(profile.id, e.target.checked)}
                  />
                  <span>
                    {profile.display_name}{" "}
                    <span className="row-meta">
                      ({profile.id}) —{" "}
                      {profile.rendering_implemented
                        ? "available now"
                        : "registered — not yet supported"}
                    </span>
                  </span>
                </label>
              ))}
            {fieldError("edit_profile_ids")}
          </fieldset>

          <label className="check-row check-row-label">
            <input
              type="checkbox"
              className="clip-select"
              checked={form.enabled}
              onChange={(e) => updateForm({ enabled: e.target.checked })}
            />
            Enabled — keep this profile active for future automation
          </label>

          <div className="job-actions">
            <button className="btn btn-primary" type="submit" disabled={busy}>
              {busy
                ? "Saving…"
                : editingId
                  ? "Save changes"
                  : "Save profile"}
            </button>
          </div>
        </form>
      </section>

      <section className="panel" aria-label="Editing profile registry">
        <div className="panel-title">
          <h2>Editing profiles</h2>
        </div>
        <p className="notice" style={{ marginBottom: 10 }}>
          Every registered rendering style and whether the clip engine can render it today.
        </p>
        {registryError && (
          <div className="error-banner" role="alert">
            <span>{registryError}</span>
            <button className="btn btn-sm btn-ghost" onClick={() => void loadRegistry()}>
              Retry
            </button>
          </div>
        )}
        {registry === null && !registryError && <p className="loading">Loading editing profiles…</p>}
        {registry !== null && (
          <ul className="registry-list">
            {registry.map((profile) => (
              <li key={profile.id} className="registry-row">
                <div className="registry-main">
                  <span className="row-title">{profile.display_name}</span>
                  <span className="num row-meta">{profile.id}</span>
                  <div className="row-desc">{profile.description}</div>
                  <div className="row-meta">
                    {profile.aspect_ratio ?? "Source aspect"}
                    {profile.target_width && profile.target_height
                      ? ` · ${profile.target_width}×${profile.target_height}`
                      : ""}
                    {" · v"}
                    {profile.version}
                  </div>
                </div>
                <span className={`chip ${profile.rendering_implemented ? "chip-completed" : "chip-queued"}`}>
                  {profile.rendering_implemented ? "Available now" : "Registered — not yet supported"}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </Shell>
  );
}
