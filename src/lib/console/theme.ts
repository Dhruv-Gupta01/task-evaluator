import { useEffect, useState } from "react";

const THEME_KEY = "console-theme";

/** Dark by default; the reader's choice is kept in localStorage for every console page. */
export function useConsoleTheme() {
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  useEffect(() => {
    if (localStorage.getItem(THEME_KEY) === "light") setTheme("light");
  }, []);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    localStorage.setItem(THEME_KEY, next);
    setTheme(next);
  };
  return { theme, toggle };
}
