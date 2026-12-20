(function () {
  var STORAGE_KEY = "theme";
  var mq = window.matchMedia("(prefers-color-scheme: dark)");

  function savedTheme() {
    try {
      var saved = localStorage.getItem(STORAGE_KEY);
      return saved === "light" || saved === "dark" ? saved : null;
    } catch (e) {
      return null;
    }
  }

  function systemTheme() {
    return mq.matches ? "dark" : "light";
  }

  function apply(theme) {
    document.documentElement.classList.toggle("dark", theme === "dark");
  }

  function syncToggle() {
    var dark = document.documentElement.classList.contains("dark");
    var toggle = document.getElementById("theme-toggle");
    if (toggle) toggle.setAttribute("aria-checked", dark ? "true" : "false");
    var icon = document.querySelector("#theme-icon use");
    if (icon) icon.setAttribute("href", dark ? "#i-moon" : "#i-sun");
  }

  function toggleTheme() {
    var next = document.documentElement.classList.contains("dark") ? "light" : "dark";
    try {
      localStorage.setItem(STORAGE_KEY, next);
    } catch (e) {
      /* localStorage indisponível: tema vale só para a sessão */
    }
    apply(next);
    syncToggle();
  }

  // Primeira visita: respeita o sistema (sem gravar em localStorage).
  apply(savedTheme() || systemTheme());

  function onReady() {
    syncToggle();
    var toggle = document.getElementById("theme-toggle");
    if (toggle) toggle.addEventListener("click", toggleTheme);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", onReady);
  } else {
    onReady();
  }

  // Se o SO mudar de tema e o usuário não escolheu explicitamente, acompanha.
  function onSystemChange() {
    if (savedTheme()) return;
    apply(systemTheme());
    syncToggle();
  }

  if (typeof mq.addEventListener === "function") {
    mq.addEventListener("change", onSystemChange);
  } else if (typeof mq.addListener === "function") {
    mq.addListener(onSystemChange);
  }
})();
