import { CloudAlert } from "lucide-react";

import * as api from "../api/endpoints";
import { useAsync } from "../lib/useAsync";

/** What each development-only cloud provider is called in the badge (CLAUDE.md rule 1). */
export const CLOUD_LABELS: Record<string, string> = {
  claude_cli: "Claude (cloud) – dev only",
  sarvam: "Sarvam (cloud) – dev only",
};

/** Shown while a cloud provider processes approved recordings (development only). */
export function CloudBadge() {
  const { data } = useAsync(api.getUiSettings, []);
  const active = Array.isArray(data?.cloud_providers) ? data.cloud_providers : [];
  if (!active.length) return null;
  return (
    <div className="cloud-badges" role="status" aria-label="Cloud providers in use">
      {active.map((p) => (
        <span
          key={p}
          className="cloud-badge"
          title="Development only: approved recordings are sent to this cloud provider. Pilot and production stay on premises."
        >
          <CloudAlert size={14} strokeWidth={2.4} /> {CLOUD_LABELS[p] ?? `${p} (cloud) – dev only`}
        </span>
      ))}
    </div>
  );
}
