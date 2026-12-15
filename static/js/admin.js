/**
 * Copyright 2025 Aman
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 */

(function () {
  const key = "admin-theme";
  const btn = document.getElementById("theme-toggle");

  if (!btn) return;

  let theme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  try {
    theme = localStorage.getItem(key) || theme;
  } catch {
    // Storage can be blocked in private browsing.
  }

  function showTheme() {
    document.documentElement.dataset.theme = theme;
    btn.textContent = theme === "dark" ? "Light mode" : "Dark mode";
    btn.hidden = false;
  }
  showTheme();
  btn.onclick = () => {
    theme = theme === "dark" ? "light" : "dark";
    showTheme();
    try {
      localStorage.setItem(key, theme);
    } catch {
      // The selection still applies to this page.
    }
  };

  const status = document.querySelector("footer");
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      event.preventDefault();
      return;
    }
    status.textContent = form.method === "get" ? "Searching…" : "Submitting…";
    form.querySelector("button").disabled = true;
  });
  window.addEventListener("pageshow", () => {
    status.textContent = "";
    document.querySelectorAll("form button:disabled").forEach(button => button.disabled = false);
  });
})();
