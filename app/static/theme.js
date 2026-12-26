'use strict';
// Loaded in <head> so the right theme is set before the first paint (no flash).
(() => {
  let saved = null;
  try { saved = localStorage.getItem('theme'); } catch {}
  const dark = saved ? saved === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
})();
