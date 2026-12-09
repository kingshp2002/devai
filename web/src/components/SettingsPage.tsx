import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, post } from "../api";
import type { SettingsView, Status } from "../types";
import { Badge, Card, Dot, Empty, ErrorNote, formatMb } from "./ui";

export default function SettingsPage(props: { status: Status | null; onChanged: () => void }) {
  const [settings, setSettings] = useState<SettingsView | null>(null);
  const [repairs, setRepairs] = useState(1);
  const [keepFailed, setKeepFailed] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<SettingsView>("/api/settings")
      .then((view) => {
        setSettings(view);
        setRepairs(view.preferences.repairs);
        setKeepFailed(view.preferences.keep_failed);
      })
      .catch((caught) => setError(caught instanceof Error ? caught.message : "cannot load settings"));
  }, []);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      const view = await post<SettingsView>("/api/settings", {
        repairs,
        keep_failed: keepFailed,
      });
      setSettings(view);
      setNotice("preferences saved");
      props.onChanged();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "cannot save settings");
    } finally {
      setBusy(false);
    }
  };

  const status = props.status;

  return (
    <div className="stack">
      <ErrorNote message={error} onDismiss={() => setError("")} />
      {notice && (
        <div className="notice">
          {notice}
          <button className="link" onClick={() => setNotice("")}>
            dismiss
          </button>
        </div>
      )}

      <div className="stat-grid">
        <Card title="Connection">
          <div className="stat-line">
            <Dot ok={status ? status.ollama.running : null} />
            <strong>{status?.ollama.running ? "Ollama reachable" : "Ollama offline"}</strong>
          </div>
          <dl className="kv">
            <dt>host</dt>
            <dd>{status?.ollama.host ?? settings?.ollama_host ?? "—"}</dd>
            <dt>version</dt>
            <dd>{status?.ollama.version ?? "—"}</dd>
            <dt>installed</dt>
            <dd>{(status?.ollama.models ?? []).join(", ") || "none reported"}</dd>
          </dl>
        </Card>

        <Card title="Model">
          <div className="stat-line">
            <strong className="gold">{status?.model.name ?? settings?.model ?? "—"}</strong>
            <Badge tone={status?.model.installed ? "ok" : "muted"}>
              {status?.model.installed ? "ready" : "not installed"}
            </Badge>
          </div>
          <dl className="kv">
            <dt>context</dt>
            <dd>{status?.model.num_ctx ?? "—"} tokens</dd>
            <dt>threads</dt>
            <dd>{status?.model.num_thread ?? "—"}</dd>
            <dt>estimated peak</dt>
            <dd>
              {status?.model.info?.ram_estimate_mb
                ? `${status.model.info.ram_estimate_mb} MB`
                : "—"}
            </dd>
          </dl>
        </Card>

        <Card title="Resources">
          <dl className="kv">
            <dt>free RAM</dt>
            <dd>{status ? `${status.ram.available_mb} MB` : "—"}</dd>
            <dt>total RAM</dt>
            <dd>{formatMb(status?.ram.total_mb)}</dd>
            <dt>min headroom</dt>
            <dd>{status ? `${status.limits.min_free_ram_mb} MB` : "—"}</dd>
            <dt>check timeout</dt>
            <dd>{status ? `${status.limits.check_timeout}s` : "—"}</dd>
          </dl>
        </Card>
      </div>

      <Card title="Preferences">
        {!settings ? (
          <Empty>Loading settings…</Empty>
        ) : (
          <form className="settings-form" onSubmit={save}>
            <label className="field">
              <span>Repair attempts per task</span>
              <select
                value={repairs}
                onChange={(event) => setRepairs(Number(event.target.value))}
              >
                <option value={0}>0 — single attempt</option>
                <option value={1}>1 — one repair</option>
                <option value={2}>2 — two repairs</option>
                <option value={3}>3 — maximum</option>
              </select>
              <small>The engine re-prompts this many times when verification fails.</small>
            </label>

            <label className="field checkbox">
              <input
                type="checkbox"
                checked={keepFailed}
                onChange={(event) => setKeepFailed(event.target.checked)}
              />
              <span>
                Keep failed edits
                <small>
                  Off means an edit that fails verification is rolled back automatically.
                </small>
              </span>
            </label>

            <div className="field">
              <span>Engine limits (read-only)</span>
              <dl className="kv wide">
                <dt>context budget</dt>
                <dd>{settings.limits.context_budget_tokens} tokens</dd>
                <dt>max output</dt>
                <dd>{settings.limits.max_tokens} tokens</dd>
                <dt>edit budget</dt>
                <dd>{settings.limits.workflow_edit_tokens} tokens</dd>
                <dt>checkpoints kept</dt>
                <dd>{settings.limits.checkpoint_limit}</dd>
              </dl>
              <small>Change these through environment variables or the CLI, not the UI.</small>
            </div>

            <div className="row-actions">
              <button className="primary" type="submit" disabled={busy}>
                {busy ? "saving…" : "Save preferences"}
              </button>
            </div>
          </form>
        )}
      </Card>
    </div>
  );
}
