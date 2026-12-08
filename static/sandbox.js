// «По часам»: таблицу со столбиками и клетками окон рисует сервер
// (templates/scenario_detail.html), здесь клетки становятся ползунками
// (клетка -- место в зале, закрашена -- окно открыто).
//
// Пока столбик тянут, оценка по формуле Эрланга C считается здесь же,
// мгновенно (контур; erlang.js). Когда отпустили, сервер прогоняет
// имитацию на той же выборке клиентов, что и вся страница
// (/scenarios/<id>/try.json), -- заливка. Цифры текущих окон уже есть на
// странице, их сервер не пересчитывает. Одновременно идёт не больше одного
// запроса: пока он считается, изменения копятся, и следом уходит один
// запрос с последними окнами. Готовые ответы запоминаются по окнам.

(() => {
  const KEY_DELAY = 350;    // мс после нажатия стрелки -- и считаем
  const RETRY_DELAY = 1500; // мс: сервер занят или лимит запросов;
  const MAX_RETRIES = 5;    // пауза растёт с каждой попыткой
  // Шкала столбиков -- до SCALE нормативов, как в шаблоне (top); пунктир
  // норматива рисует CSS на высоте --limit-at из шаблона
  const SCALE = 3;
  const one = new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1, maximumFractionDigits: 1,
  });
  const whole = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  // Окно-часы при шаге 15 мин кратны четверти: «27», «2,25»
  const hoursFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
  const signed = (value, format) =>
    (value > 0 ? "+" : value < 0 ? "−" : "") + format.format(Math.abs(value));
  const sum = (list) => list.reduce((a, b) => a + b, 0);

  function plural(n, forms) {
    const tens = n % 100;
    const ones = n % 10;
    if (ones === 1 && tens !== 11) return forms[0];
    if (ones >= 2 && ones <= 4 && (tens < 12 || tens > 14)) return forms[1];
    return forms[2];
  }

  function setup(section) {
    const data = section.dataset;
    const arrivals = JSON.parse(data.arrivals);
    const current = JSON.parse(data.windows);
    const labels = JSON.parse(data.labels);
    const slot = Number(data.slot);
    const service = Number(data.service);
    const room = Number(data.room);
    const limit = Number(data.limit);
    const pageDays = Number(data.days);
    const role = (name) => section.querySelector(`[data-role=${name}]`);
    const chart = role("chart");
    const mode = role("mode");
    const status = role("status");
    const save = role("save");

    const key = (list) => list.join(",");
    const cost = Number(data.cost);
    // "3,4,4" -> ответ сервера; для текущих окон -- цифры самой страницы
    const base = {
      days: pageDays, hourly_p95: JSON.parse(data.p95), cost, base_cost: cost,
    };
    const results = new Map([[key(current), base]]);
    let windows = current.slice();
    let shown = base;                       // последний полученный ответ
    let drawn = null;                       // по нему нарисованы заливки
    let inFlight = false;
    let keyTimer = 0;
    let retries = 0;

    const minOf = (k) => (k === windows.length - 1 ? 1 : 0);
    const top = limit * SCALE;
    const height = (minutes) =>
      `${(100 * Math.min(minutes, top)) / top}%`;
    const estimateAt = (k) =>
      erlangWait95(arrivals[k] / slot, service, windows[k]);

    // ---------- Столбики ----------
    // Числа под столбиками и среднее ожидание -- из шаблона: для текущих
    // окон они возвращаются как были, для других -- только 95 %
    // (среднего try.json не считает, вместо него прочерк)
    const bars = section.querySelectorAll(".daychart__bars");
    const counts = section.querySelectorAll(".daychart__count");
    const means = section.querySelectorAll(".daychart__mean");
    const columns = [...section.querySelectorAll(".daychart__slider")]
      .map((slider, k) => {
        slider.setAttribute("role", "slider");
        slider.tabIndex = 0;
        slider.setAttribute("aria-label", `Окон, ${labels[k]}`);
        slider.setAttribute("aria-valuemin", minOf(k));
        slider.setAttribute("aria-valuemax", room);
        const value = bars[k].querySelector(".daychart__val");
        return {
          slider,
          slots: slider.querySelector(".slots"),
          cells: slider.querySelectorAll(".slot"),
          sim: bars[k].querySelector(".daychart__sim"),
          erl: bars[k].querySelector(".daychart__erl"),
          value,
          valueText: value.textContent,
          count: counts[k],
          mean: means[k],
          meanText: means[k].textContent,
        };
      });

    // ---------- Отрисовка ----------
    // Клетки, число окон и контур Эрланга одного столбика
    function renderColumn(k) {
      const c = columns[k];
      const w = windows[k];
      c.cells.forEach((cellElement, i) =>
        cellElement.classList.toggle("slot--on", i < w));
      c.slider.setAttribute("aria-valuenow", w);
      c.slider.setAttribute("aria-valuetext",
        `${w} ${plural(w, ["окно", "окна", "окон"])}, ${labels[k]}`);
      c.count.textContent = w;
      c.count.classList.toggle("is-changed", w !== current[k]);
      const e = estimateAt(k);
      c.erl.style.height = height(Number.isFinite(e) ? e : top);
      c.erl.classList.toggle("is-bad", e > limit);
      c.erl.classList.toggle("is-inf", !Number.isFinite(e));
    }

    // Заливки по ответу сервера (бледные, пока эти окна не посчитаны),
    // итоги и ссылка «Сохранить»
    function update() {
      const fresh = results.get(key(windows));
      // Вернулись к уже посчитанным окнам («Как сейчас») -- их и рисуем
      if (fresh) shown = fresh;
      chart.classList.toggle("is-stale", !fresh);
      if (shown !== drawn) {
        drawn = shown;
        const page = shown === base;
        section.classList.toggle("is-trial", !page);
        columns.forEach((c, k) => {
          const p95 = shown.hourly_p95[k];
          c.sim.style.height = height(p95);
          c.sim.classList.toggle("is-bad", p95 > limit);
          c.value.classList.toggle("is-bad", p95 > limit);
          c.value.textContent = page ? c.valueText : one.format(p95);
          c.mean.textContent = page ? c.meanText : "—";
        });
      }
      if (fresh) {
        const days = fresh.days < pageDays
          ? `на ${fresh.days} днях (страница — на ${pageDays}: сценарий большой)`
          : `на тех же ${fresh.days} днях, что и вся страница`;
        status.textContent = `Имитация посчитана ${days}.`;
      }
      renderSummary(fresh);
      save.href = `${data.copyUrl}&windows=${key(windows)}`;
    }

    function render() {
      columns.forEach((_, k) => renderColumn(k));
      update();
    }

    // Итоги в шапке: худший интервал, окно-часы, затраты
    function renderSummary(fresh) {
      const same = key(windows) === key(current);
      mode.textContent = same ? "текущее расписание" : "ваш вариант";
      mode.classList.toggle("is-trial", !same);
      let worst;
      let price = "…";
      if (fresh) {
        worst = Math.max(...fresh.hourly_p95);
        const at = fresh.hourly_p95.indexOf(worst);
        worst = `${one.format(worst)}&nbsp;мин <small>${labels[at]}</small>`;
        price = `${whole.format(fresh.cost)}&nbsp;₽`;
        if (!same) {
          price += ` <small>${signed(fresh.cost - fresh.base_cost, whole)}</small>`;
        }
      } else {
        const estimate = Math.max(...windows.map((_, k) => estimateAt(k)));
        worst = Number.isFinite(estimate)
          ? `≈&nbsp;${one.format(estimate)}&nbsp;мин` : "очередь растёт";
      }
      const worstBox = role("worst");
      const bad = fresh ? Math.max(...fresh.hourly_p95) > limit : false;
      worstBox.innerHTML = worst;
      worstBox.classList.toggle("is-bad", bad);
      worstBox.classList.toggle("is-estimate", !fresh);
      role("cost").innerHTML = price;
      role("cost").classList.toggle("is-estimate", !fresh);
      role("hours").textContent = hoursFormat.format((sum(windows) * slot) / 60);
    }

    // ---------- Расчёт на сервере ----------
    async function request() {
      const wanted = key(windows);
      if (inFlight || results.has(wanted)) {
        update();
        return;
      }
      inFlight = true;
      status.textContent = "Считаю имитацию…";
      let retry = false;
      try {
        const response = await fetch(
          `${data.tryUrl}?windows=${wanted}`,
          { headers: { Accept: "application/json" } });
        if (response.status === 503 || response.status === 429) {
          retry = retries < MAX_RETRIES;
          status.textContent = retry
            ? "Сервер занят другим расчётом — повторю…"
            : "Сервер занят. Подвиньте окна ещё раз чуть позже.";
        } else if (!response.ok) {
          status.textContent = `Не удалось посчитать (ошибка ${response.status}).`;
        } else {
          const result = await response.json();
          retries = 0;
          results.set(wanted, result);
          shown = result;
        }
      } catch (error) {
        status.textContent = "Связь с сервером прервалась.";
      } finally {
        inFlight = false;
      }
      update();
      if (retry) {
        retries += 1;
        setTimeout(retryWhenVisible, RETRY_DELAY * retries);
      } else if (key(windows) !== wanted) {
        request();
      }
    }

    // Скрытая вкладка сервер не дёргает: повтор -- когда её откроют
    function retryWhenVisible() {
      if (!document.hidden) {
        request();
        return;
      }
      document.addEventListener("visibilitychange", retryWhenVisible,
                                { once: true });
    }

    // ---------- Управление ----------
    function set(k, value) {
      const v = Math.max(minOf(k), Math.min(room, value));
      if (windows[k] === v) return false;
      windows[k] = v;
      renderColumn(k);
      return true;
    }

    // Протянуть по нескольким столбикам -- нарисовать окна одним движением.
    // Положение столбиков меряется один раз, при нажатии.
    let boxes = null;  // прямоугольники столбиков, пока тянут
    let cellsBox = null;
    function drag(event) {
      const x = event.clientX;
      const k = boxes.findIndex((b) => x >= b.left - 2 && x <= b.right + 2);
      if (k < 0) return;
      const fromBottom = (cellsBox.bottom - event.clientY) / cellsBox.height;
      if (set(k, Math.ceil(fromBottom * room))) update();
    }
    chart.addEventListener("pointerdown", (event) => {
      // Только основная кнопка: правый клик -- контекстное меню
      if (event.button !== 0 || !event.isPrimary) return;
      const slider = event.target.closest(".daychart__slider");
      if (!slider) return;
      boxes = columns.map((c) => c.slider.getBoundingClientRect());
      cellsBox = columns[0].slots.getBoundingClientRect();
      chart.setPointerCapture(event.pointerId);
      slider.focus({ preventScroll: true });
      drag(event);
      event.preventDefault();
    });
    chart.addEventListener("pointermove", (event) => {
      if (boxes) drag(event);
    });
    // Захват снимается сам: кнопку отпустили или касание отменено
    chart.addEventListener("lostpointercapture", () => {
      if (!boxes) return;
      boxes = null;
      request();
    });

    chart.addEventListener("keydown", (event) => {
      const k = columns.findIndex((c) => c.slider === event.target);
      if (k < 0) return;
      const steps = { ArrowUp: 1, ArrowRight: 1, ArrowDown: -1, ArrowLeft: -1,
                      PageUp: 2, PageDown: -2 };
      let value = null;
      if (event.key in steps) value = windows[k] + steps[event.key];
      else if (event.key === "Home") value = 0;
      else if (event.key === "End") value = room;
      if (value === null) return;
      event.preventDefault();
      if (!set(k, value)) return;
      update();
      clearTimeout(keyTimer);
      keyTimer = setTimeout(request, KEY_DELAY);
    });

    function apply(list) {
      windows = list.slice();
      render();
      request();
    }
    role("reset").addEventListener("click", () => apply(current));
    role("erlang").addEventListener("click", () =>
      apply(erlangSchedule(arrivals, slot, service, limit, room)));
    role("live").addEventListener("click", () => {
      const same = key(windows) === key(current);
      document.dispatchEvent(new CustomEvent("live:trial", {
        detail: { windows: same ? null : windows.slice() },
      }));
    });

    section.querySelectorAll("[data-js]").forEach((element) => {
      element.hidden = false;
    });
    section.classList.add("is-live");
    render();
  }

  document.querySelectorAll("section.daychart[data-try-url]").forEach(setup);
})();
