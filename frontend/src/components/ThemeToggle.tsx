import { useEffect, useState } from "react";
import { IconMoon, IconSun } from "./icons";

const STORAGE_KEY = "paytrace-theme";

export function ThemeToggle() {
  const [dark, setDark] = useState(() =>
    document.documentElement.classList.contains("dark"),
  );

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute("content", dark ? "#0f171b" : "#f2ecdd");
    try {
      localStorage.setItem(STORAGE_KEY, dark ? "dark" : "light");
    } catch {
      /* storage can be unavailable; the toggle still works for this tab */
    }
  }, [dark]);

  return (
    <button
      type="button"
      className="btn btn-ghost btn-small"
      aria-pressed={dark}
      aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
      onClick={() => setDark((value) => !value)}
    >
      {dark ? <IconSun size={14} /> : <IconMoon size={14} />}
      <span>{dark ? "Day" : "Night"}</span>
    </button>
  );
}
