// Переключатель темы в меню: «Авто» (как в системе), «Светлая», «Тёмная».
// Выбор -- data-theme на <html> и в localStorage; после смены -- событие
// theme:change (холст «живого дня» перечитывает цвета).

(() => {
  const KEY = "theme";
  const root = document.documentElement;
  const box = document.querySelector("[data-theme-switch]");
  if (!box) return;
  const buttons = box.querySelectorAll("button[data-theme-value]");

  // Графики -- SVG в <img> с тёмными цветами под @media (charts.DARK_STYLE).
  // Safari решает это условие по системе, а не по странице, поэтому при
  // выбранной вручную теме условие в самом SVG заменяется на «всегда»
  // или «никогда»; в «Авто» -- исходная картинка.
  const PREFIX = "data:image/svg+xml;base64,";
  const MEDIA = "@media (prefers-color-scheme: dark)";
  const originals = new Map();

  // Картинка графика для темы value (auto -- исходная)
  function variant(img, value) {
    if (!originals.has(img)) originals.set(img, img.src);
    const src = originals.get(img);
    if (value === "auto") return src;
    const svg = atob(src.slice(PREFIX.length));
    if (!svg.includes(MEDIA)) return src;
    const media = value === "dark" ? "@media all" : "@media not all";
    return PREFIX + btoa(svg.replace(MEDIA, media));
  }

  function charts() {
    return document.querySelectorAll(`img[src^="${PREFIX}"]`);
  }

  function recolorCharts(value) {
    for (const img of charts()) img.src = variant(img, value);
  }

  function stored() {
    try {
      const value = localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : "auto";
    } catch (e) {
      return "auto";
    }
  }

  function show(value) {
    for (const b of buttons) {
      b.setAttribute("aria-pressed", String(b.dataset.themeValue === value));
    }
  }

  function set(value) {
    // Новые цвета -- сразу, без переходов (theme-switching в style.css):
    // иначе кнопки ещё мгновение светлые на тёмной странице
    root.classList.add("theme-switching");
    if (value === "auto") delete root.dataset.theme;
    else root.dataset.theme = value;
    recolorCharts(value);
    show(value);
    document.dispatchEvent(new Event("theme:change"));
    void document.body.offsetHeight;  // применить стили, пока класс стоит
    requestAnimationFrame(() => root.classList.remove("theme-switching"));
  }

  for (const b of buttons) {
    b.addEventListener("click", () => {
      const value = b.dataset.themeValue;
      try {
        if (value === "auto") localStorage.removeItem(KEY);
        else localStorage.setItem(KEY, value);
      } catch (e) {
        // Хранилище запрещено (приватный режим): тема держится до перехода
      }
      set(value);
    });
  }
  // Тему сменили в другой вкладке или страница вернулась кнопкой «Назад»
  // из кэша (скрипт в <head> тогда не выполнялся)
  window.addEventListener("storage", (e) => {
    if (e.key === KEY || e.key === null) set(stored());
  });
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) set(stored());
  });

  // Статус-бар телефона (meta theme-color): у выбранной темы -- её цвет
  // шапки при любой теме системы, в «Авто» -- по системе
  const BAR = { light: "#ffffff", dark: "#161a20" };
  function paintBar(value) {
    for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
      const side = meta.media.includes("dark") ? "dark" : "light";
      meta.content = BAR[value === "auto" ? side : value];
    }
  }
  document.addEventListener("theme:change", () => paintBar(root.dataset.theme || "auto"));

  // На бумаге графики всегда светлые, как и страница (@media print в
  // style.css): тёмные подписи на белом листе почти не видны. SVG в
  // <img> печать не замечает (его @media видит экран), поэтому перед
  // печатью картинка подменяется. Светлые варианты загружены заранее:
  // картинку, уже загруженную страницей, браузер подставляет сразу, а не
  // после печати (HTML, «list of available images»).
  const preloaded = [];
  setTimeout(() => {
    for (const img of charts()) {
      const light = new Image();
      light.src = variant(img, "light");
      preloaded.push(light);
    }
  }, 0);
  window.addEventListener("beforeprint", () => recolorCharts("light"));
  window.addEventListener("afterprint",
    () => recolorCharts(root.dataset.theme || "auto"));

  const initial = root.dataset.theme || "auto";
  if (initial !== "auto") recolorCharts(initial);
  paintBar(initial);
  show(initial);
  box.hidden = false;
})();
