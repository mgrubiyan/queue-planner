// Печать: таблицы с прокруткой по ширине (по часам, смены, сравнение)
// на бумаге не прокрутить, и правые столбцы обрезались бы краем листа.
// Перед печатью такая таблица уменьшается до ширины листа (zoom), после
// печати -- как была. Ширина листа A4 при обычных полях -- около 680 px.

(() => {
  const PAPER = 680;
  const WRAPS = ".day-wrap, .versus__wrap, .table-wrap, .gantt-wrap";
  const zoomed = [];

  window.addEventListener("beforeprint", () => {
    // Свёрнутый раздел на экране скрыт, и ширина его таблицы -- 0; на
    // бумаге он раскрыт. Мерить -- раскрытым (до отрисовки он снова
    // свёрнут, на экране ничего не мелькнёт)
    const folded = [...document.querySelectorAll(".is-folded")];
    for (const section of folded) section.classList.remove("is-folded");
    for (const wrap of document.querySelectorAll(WRAPS)) {
      // Наименьшая ширина таблицы, а не нынешняя: на широком экране она
      // растянута и без нужды ужалась бы
      const inner = wrap.firstElementChild;
      if (!inner) continue;
      const saved = inner.style.width;
      inner.style.width = "min-content";
      const width = inner.offsetWidth;
      inner.style.width = saved;
      if (width <= PAPER) continue;
      wrap.style.zoom = String(PAPER / width);
      zoomed.push(wrap);
    }
    for (const section of folded) section.classList.add("is-folded");
  });
  window.addEventListener("afterprint", () => {
    for (const wrap of zoomed.splice(0)) wrap.style.zoom = "";
  });
})();
