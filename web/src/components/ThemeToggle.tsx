import { Monitor, Moon, Sun } from "lucide-react";
import { useState } from "react";

import * as api from "../api/endpoints";
import { useAuth, useUser } from "../auth/AuthContext";
import { applyTheme, type ThemeChoice } from "../lib/theme";
import { toast } from "../lib/toast";

const OPTIONS: { value: ThemeChoice; label: string; icon: typeof Sun }[] = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
];

/** Light / Dark / System, saved to the signed-in user's account. */
export function ThemeToggle() {
  const user = useUser();
  const { updateUser } = useAuth();
  const [error, setError] = useState<string>();
  const choice = user.ui_theme ?? "system";

  async function choose(next: ThemeChoice) {
    if (next === choice) return;
    setError(undefined);
    applyTheme(next);
    updateUser({ ...user, ui_theme: next });
    try {
      updateUser(await api.savePreferences({ ui_theme: next }));
    } catch {
      applyTheme(choice);
      updateUser({ ...user, ui_theme: choice });
      setError("Couldn't save the theme.");
      toast("Couldn't save the theme.", "error");
    }
  }

  return (
    <div className="theme-toggle">
      <div className="theme-toggle-options clay-sunken" role="radiogroup" aria-label="Theme">
        {OPTIONS.map(({ value, label, icon: Icon }) => (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={choice === value}
            className={choice === value ? "is-on" : undefined}
            onClick={() => choose(value)}
            title={value === "system" ? "Follow the operating system" : `${label} theme`}
          >
            <Icon size={14} strokeWidth={2.4} aria-hidden /> {label}
          </button>
        ))}
      </div>
      {error && (
        <div role="alert" className="theme-toggle-error">
          {error}
        </div>
      )}
    </div>
  );
}
