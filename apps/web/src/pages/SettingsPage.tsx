import { useEffect, useState } from "react";
import { fetchCapabilities, fetchMembers } from "../api";
import { ErrorBanner, PageHeader, StatusBadge } from "../components/UI";
import type { AuthUser, CapabilitiesResponse, WorkspaceSummary } from "../types";

export function SettingsPage({
  user,
  workspaces,
  activeWs,
  token,
  onSwitchWorkspace,
  onLogout,
}: {
  user: AuthUser;
  workspaces: WorkspaceSummary[];
  activeWs: string;
  token: string;
  onSwitchWorkspace: (id: string) => void;
  onLogout: () => void;
}) {
  const [members, setMembers] = useState<Array<{ user_id: string; email: string; display_name: string; role: string }>>([]);
  const [caps, setCaps] = useState<CapabilitiesResponse | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([fetchMembers(activeWs, token), fetchCapabilities()])
      .then(([m, c]) => {
        setMembers(m.data);
        setCaps(c);
      })
      .catch((err) => setError(err instanceof Error ? err.message : "Failed to load settings."));
  }, [activeWs, token]);

  return (
    <>
      <PageHeader
        title="Settings"
        subtitle="Account identity, workspace RBAC membership, and runtime feature flags."
        actions={<button className="btn danger" onClick={onLogout}>Sign Out</button>}
      />
      {error && <ErrorBanner message={error} />}

      <div className="grid-2">
        <section className="card">
          <h2>Profile &amp; Workspace</h2>
          <p><strong>{user.display_name}</strong> ({user.email})</p>
          <label className="field">
            <span>Active Workspace</span>
            <select value={activeWs} onChange={(e) => onSwitchWorkspace(e.target.value)}>
              {workspaces.map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name} ({w.role})
                </option>
              ))}
            </select>
          </label>
        </section>

        <section className="card">
          <h2>Platform Feature Flags</h2>
          {caps ? (
            <table>
              <tbody>
                <tr><td>Environment</td><td className="mono">{caps.env}</td></tr>
                <tr><td>Safety Fail-Closed</td><td><StatusBadge status={String(caps.features.safety_fail_closed)} /></td></tr>
                <tr><td>Grounding Verification</td><td><StatusBadge status={String(caps.features.grounding_verification)} /></td></tr>
                <tr><td>Web HITL Gate</td><td><StatusBadge status={String(caps.features.web_hitl)} /></td></tr>
                <tr><td>Embedding Backend</td><td className="mono">{caps.uploads.embedding_backend}</td></tr>
              </tbody>
            </table>
          ) : (
            <p className="hint-muted">Loading capabilities...</p>
          )}
        </section>
      </div>

      <section className="card">
        <h2>Workspace Members ({members.length})</h2>
        <table>
          <thead><tr><th>Name</th><th>Email</th><th>Role</th></tr></thead>
          <tbody>
            {members.map((m) => (
              <tr key={m.user_id}>
                <td>{m.display_name}</td>
                <td className="mono">{m.email}</td>
                <td><StatusBadge status={m.role} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
