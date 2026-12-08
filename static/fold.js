// Сворачиваемые разделы страницы сценария. Заголовок h2.sec раздела с
// атрибутом data-fold становится кнопкой, по нажатию остальное
// содержимое раздела прячется (класс is-folded). Без JS всё раскрыто.
// Раздел раскрывается сам, если на него ведёт ссылка (оглавление,
// «Назад») или скрипт внутри отправил событие fold:open.

(() => {
  const CHEVRON =
    '<svg class="fold__icon" width="18" height="18" viewBox="0 0 24 24" fill="none" ' +
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
    'stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';

  function setOpen(section, open) {
    // Раскрытый раздел проявляется (style.css); до первого раскрытия
    // класса нет, и при загрузке страницы ничего не мигает
    if (open) document.documentElement.classList.add("fold-ready");
    section.classList.toggle("is-folded", !open);
    section.querySelector(".fold__btn").setAttribute("aria-expanded", String(open));
  }

  for (const section of document.querySelectorAll("[data-fold]")) {
    const heading = section.querySelector("h2.sec");
    if (!heading) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "fold__btn";
    button.setAttribute("aria-expanded", "true");
    button.append(...heading.childNodes);
    button.insertAdjacentHTML("beforeend", CHEVRON);
    heading.append(button);
    // Весь заголовок, вместе с номером раздела перед кнопкой
    heading.addEventListener("click", () => {
      setOpen(section, section.classList.contains("is-folded"));
    });
  }

  function reveal(id) {
    const target = id && document.getElementById(id);
    if (!target) return;
    const section = target.closest("[data-fold]") || target.querySelector("[data-fold]");
    if (section && section.querySelector(".fold__btn")) setOpen(section, true);
  }

  // click -- и повторный переход по той же ссылке, hashchange -- «Назад»
  document.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#"]');
    if (link) reveal(link.hash.slice(1));
  });
  window.addEventListener("hashchange", () => reveal(location.hash.slice(1)));
  document.addEventListener("fold:open", (event) => {
    const section = event.target.closest("[data-fold]");
    if (section && section.querySelector(".fold__btn")) setOpen(section, true);
  });
})();
