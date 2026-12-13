/* Ставит тему до первой отрисовки, чтобы не было вспышки. */
(function () {
  try {
    var t = localStorage.getItem("ts-theme");
    if (!t) t = window.matchMedia && matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
    document.documentElement.dataset.theme = t;
  } catch (e) { document.documentElement.dataset.theme = "dark"; }
})();
