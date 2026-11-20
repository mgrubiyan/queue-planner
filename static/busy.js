// Индикатор ожидания для форм с атрибутом data-busy="<текст>".
// Расчёт идёт на сервере до нескольких секунд (подбор расписания -- до
// 15 с). Пока он идёт, кнопка показывает, что работа началась, и форма
// не отправляется второй раз (иначе повторный клик запустил бы расчёт
// заново и быстрее упёрся бы в лимит запросов).

function setLabel(button, text) {
  if (button.tagName === "INPUT") {
    button.value = text;
  } else {
    button.textContent = text;
  }
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  // defaultPrevented: например, пользователь отменил confirm().
  if (!form.dataset.busy || event.defaultPrevented) return;
  if (form.classList.contains("is-busy")) {
    event.preventDefault();
    return;
  }
  form.classList.add("is-busy");
  const button = form.querySelector("[type=submit]");
  if (button) {
    button.dataset.label = button.value || button.textContent;
    button.setAttribute("aria-disabled", "true");
    setLabel(button, form.dataset.busy);
  }
});

// Кнопка «Назад» может вернуть страницу из кеша вместе с состоянием
// «идёт расчёт» -- возвращаем кнопкам обычный вид.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  for (const form of document.querySelectorAll("form.is-busy")) {
    form.classList.remove("is-busy");
    const button = form.querySelector("[type=submit]");
    if (button && button.dataset.label) {
      button.removeAttribute("aria-disabled");
      setLabel(button, button.dataset.label);
    }
  }
});
