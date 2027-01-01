// Auto, Light or Dark, remembered in this browser. In the <head>, so that the
// page is never drawn in the other colors first. Auto follows the system.
"use strict";
{
  const KEY = "launchpad.theme", root = document.documentElement;
  const saved = () => { try { return localStorage.getItem(KEY); } catch { return null; } };
  const use = (theme) => {
    if (theme === "light" || theme === "dark") root.dataset.theme = theme;
    else delete root.dataset.theme;
    for (const button of document.querySelectorAll(".themes button")) {
      button.setAttribute("aria-pressed", button.dataset.theme === (root.dataset.theme || "auto"));
    }
  };
  use(saved());
  document.addEventListener("DOMContentLoaded", () => {
    const group = document.querySelector(".themes");
    group.hidden = false;       // without JavaScript it couldn't do anything
    use(saved());
    group.addEventListener("click", (e) => {
      const theme = e.target.dataset.theme;
      if (!theme) return;
      try { localStorage.setItem(KEY, theme); } catch { /* a private window: only for this page */ }
      use(theme);
    });
  });
  window.addEventListener("storage", () => use(saved()));       // changed in another tab
}
