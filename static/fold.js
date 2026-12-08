// Сворачиваемые разделы страницы сценария. Заголовок h2 раздела с
// атрибутом data-fold становится кнопкой, части раздела с data-fold-body
// по нажатию прячутся (класс is-folded). Без JS всё раскрыто.
// Ссылка на свёрнутый раздел (оглавление) раскрывает его.

(() => {
  const CHEVRON =
    '<svg class="fold__icon" width="18" height="18" viewBox="0 0 24 24" fill="none" ' +
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
    'stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';

  function setOpen(section, open) {
    section.classList.toggle("is-folded", !open);
    section.querySelector(".fold__btn").setAttribute("aria-expanded", String(open));
  }

  for (const section of document.querySelectorAll("[data-fold]")) {
    const heading = section.querySelector("h2");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "fold__btn";
    button.setAttribute("aria-expanded", "true");
    button.append(...heading.childNodes);
    button.insertAdjacentHTML("beforeend", CHEVRON);
    heading.append(button);
    button.addEventListener("click", () => {
      setOpen(section, section.classList.contains("is-folded"));
    });
  }

  document.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#"]');
    const target = link && document.getElementById(link.hash.slice(1));
    if (!target) return;
    const section = target.closest("[data-fold]") || target.querySelector("[data-fold]");
    if (section) setOpen(section, true);
  });
})();
