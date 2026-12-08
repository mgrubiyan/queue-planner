// Переключатель темы в меню: «Авто» (как в системе), «Светлая», «Тёмная».
// Выбор хранится в localStorage и ставится атрибутом data-theme на <html>;
// цвета страницы берутся из light-dark() в style.css по color-scheme.
// Сохранённую тему до отрисовки ставит маленький скрипт в <head>
// base.html, иначе страница мигнула бы чужой темой. После смены темы --
// событие theme:change: холст «живого дня» перечитывает цвета.

(() => {
  const KEY = "theme";
  const root = document.documentElement;
  const box = document.querySelector("[data-theme-switch]");
  if (!box) return;
  const buttons = box.querySelectorAll("button[data-theme-value]");

  function show(value) {
    for (const b of buttons) {
      b.setAttribute("aria-pressed", String(b.dataset.themeValue === value));
    }
  }

  function apply(value) {
    if (value === "auto") delete root.dataset.theme;
    else root.dataset.theme = value;
    try {
      if (value === "auto") localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, value);
    } catch (e) {
      // Хранилище запрещено (приватный режим): тема держится до перехода
    }
    show(value);
    window.dispatchEvent(new Event("theme:change"));
  }

  for (const b of buttons) {
    b.addEventListener("click", () => apply(b.dataset.themeValue));
  }
  show(root.dataset.theme || "auto");
  box.hidden = false;
})();
