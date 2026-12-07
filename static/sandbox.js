// «Попробуйте сами»: окна по интервалам -- столбики клеток, как в таблице
// «По часам» (клетка -- место в зале, закрашена -- окно открыто).
//
// Пока столбик тянут, оценка по формуле Эрланга C считается здесь же,
// мгновенно (контур). Когда отпустили, сервер прогоняет имитацию на той же
// выборке клиентов, что и вся страница (/scenarios/<id>/try.json), --
// заливка с погрешностью. Одновременно идёт не больше одного запроса:
// пока он считается, изменения копятся, и следом уходит один запрос
// с последними окнами. Готовые ответы запоминаются по окнам.

(() => {
  const KEY_DELAY = 350;    // мс после нажатия стрелки -- и считаем
  const RETRY_DELAY = 1500; // мс: сервер занят или лимит запросов
  // Шкала столбиков -- до трёх нормативов, поэтому пунктир норматива
  // всегда на трети высоты (рисует CSS, .sandbox__bars::after)
  const SCALE = 3;
  const one = new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1, maximumFractionDigits: 1,
  });
  const whole = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  const signed = (value, format) =>
    (value > 0 ? "+" : value < 0 ? "−" : "") + format.format(Math.abs(value));

  // 95-й процентиль ожидания по Эрлангу C -- как wait_quantile в erlang.py.
  // Окна не справляются (поток * обслуживание >= окон) -- бесконечность.
  function erlangWait95(lam, s, c) {
    if (lam <= 0) return 0;
    const offered = lam * s;
    if (c <= 0 || offered >= c) return Infinity;
    let term = 1;
    let sum = 1;
    for (let k = 1; k < c; k += 1) {
      term *= offered / k;
      sum += term;
    }
    const top = (term * offered) / (c - offered);
    const pWait = top / (sum + top);
    if (pWait <= 0.05) return 0;
    return Math.log(pWait / 0.05) / (c / s - lam);
  }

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
    const ticks = JSON.parse(data.ticks);
    const slot = Number(data.slot);
    const service = Number(data.service);
    const room = Number(data.room);
    const limit = Number(data.limit);
    const pageDays = Number(data.days);
    const pageCost = Number(data.cost);
    const unit = slot === 60 ? "час" : "интервал";
    const role = (name) => section.querySelector(`[data-role=${name}]`);
    const chart = role("chart");
    const summary = role("summary");
    const status = role("status");
    const save = role("save");

    let windows = current.slice();
    const results = new Map();  // "3,4,4" -> ответ сервера
    let shown = null;           // последний полученный ответ
    let inFlight = false;
    let keyTimer = 0;

    const key = (list) => list.join(",");
    const top = limit * SCALE;
    const height = (minutes) =>
      `${(100 * Math.min(minutes, top)) / top}%`;
    const erlang = () => windows.map((w, k) =>
      erlangWait95(arrivals[k] / slot, service, w));

    // ---------- Столбики ----------
    const cell = Math.max(5, Math.min(14, Math.floor(150 / room) - 3));
    chart.style.setProperty("--cell", `${cell}px`);
    const columns = windows.map((_, k) => {
      const column = document.createElement("div");
      column.className = "sandbox__col";
      column.innerHTML =
        '<div class="sandbox__bars" aria-hidden="true">' +
        '<i class="sandbox__sim"></i><i class="sandbox__erl"></i>' +
        '<span class="sandbox__val"></span></div>' +
        '<div class="sandbox__slider" role="slider" tabindex="0">' +
        '<span class="slots">' + '<i class="slot"></i>'.repeat(room) +
        "</span></div>" +
        '<span class="sandbox__count"></span>' +
        '<span class="sandbox__tick"></span>';
      const slider = column.querySelector("[role=slider]");
      slider.setAttribute("aria-label", `Окон, ${labels[k]}`);
      slider.setAttribute("aria-valuemin", k === windows.length - 1 ? 1 : 0);
      slider.setAttribute("aria-valuemax", room);
      column.querySelector(".sandbox__tick").textContent = ticks[k];
      chart.append(column);
      return {
        slider,
        slots: column.querySelector(".slots"),
        cells: column.querySelectorAll(".slot"),
        sim: column.querySelector(".sandbox__sim"),
        erl: column.querySelector(".sandbox__erl"),
        value: column.querySelector(".sandbox__val"),
        count: column.querySelector(".sandbox__count"),
        bars: column.querySelector(".sandbox__bars"),
      };
    });

    // ---------- Отрисовка ----------
    function render() {
      const estimate = erlang();
      const fresh = results.get(key(windows)) || null;
      const result = fresh || shown;
      columns.forEach((c, k) => {
        const w = windows[k];
        c.cells.forEach((cellElement, i) =>
          cellElement.classList.toggle("slot--on", i < w));
        c.slider.setAttribute("aria-valuenow", w);
        c.slider.setAttribute("aria-valuetext",
          `${w} ${plural(w, ["окно", "окна", "окон"])}, ${labels[k]}`);
        c.count.textContent = w;
        c.count.classList.toggle("is-changed", w !== current[k]);
        const e = estimate[k];
        c.erl.style.height = height(Number.isFinite(e) ? e : top);
        c.erl.classList.toggle("is-bad", e > limit);
        c.erl.classList.toggle("is-inf", !Number.isFinite(e));
        if (result) {
          const p95 = result.hourly_p95[k];
          c.sim.style.height = height(p95);
          c.sim.classList.toggle("is-bad", p95 > limit);
          c.value.textContent = p95 > top ? "↑" : one.format(p95);
        }
        c.bars.classList.toggle("is-stale", !fresh);
      });
      renderSummary(estimate, fresh);
      save.href = `${data.copyUrl}&windows=${key(windows)}`;
    }

    function renderSummary(estimate, fresh) {
      const hours = (windows.reduce((a, b) => a + b, 0) * slot) / 60;
      const before = (current.reduce((a, b) => a + b, 0) * slot) / 60;
      const parts = [];
      if (fresh) {
        const worst = Math.max(...fresh.hourly_p95);
        const at = fresh.hourly_p95.indexOf(worst);
        const ok = worst <= limit;
        parts.push(
          `<div class="card${ok ? "" : " is-bad"}"><span class="card__value">` +
          `${one.format(worst)}&nbsp;мин</span>худший ${unit} ` +
          `(${labels[at]}): норматив ${ok ? "выполнен" : "нарушен"}</div>`,
          `<div class="card"><span class="card__value">` +
          `${whole.format(fresh.cost)}&nbsp;₽</span>затраты в день, ` +
          `${signed(fresh.cost - pageCost, whole)}&nbsp;₽ к текущему</div>`);
      } else {
        const worst = Math.max(...estimate);
        const text = Number.isFinite(worst)
          ? `≈&nbsp;${one.format(worst)}&nbsp;мин` : "очередь растёт";
        parts.push(
          `<div class="card is-estimate"><span class="card__value">${text}` +
          `</span>худший ${unit} по формуле Эрланга (без переноса ` +
          "очереди)</div>",
          '<div class="card is-estimate"><span class="card__value">…' +
          "</span>затраты в день — после имитации</div>");
      }
      parts.push(
        `<div class="card"><span class="card__value">${one.format(hours)}` +
        `</span>окно-часов (сейчас ${one.format(before)})</div>`);
      summary.innerHTML = parts.join("");
    }

    // ---------- Расчёт на сервере ----------
    async function request() {
      const wanted = key(windows);
      if (inFlight || results.has(wanted)) {
        render();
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
          retry = true;
          status.textContent = "Сервер занят другим расчётом — повторю…";
        } else if (!response.ok) {
          status.textContent = `Не удалось посчитать (ошибка ${response.status}).`;
        } else {
          const result = await response.json();
          results.set(wanted, result);
          shown = result;
          const days = result.days < pageDays
            ? `на ${result.days} днях (страница — на ${pageDays}: сценарий большой)`
            : `на тех же ${result.days} днях, что и вся страница`;
          status.textContent = `Имитация посчитана ${days}.`;
        }
      } catch (error) {
        status.textContent = "Связь с сервером прервалась.";
      } finally {
        inFlight = false;
      }
      render();
      if (retry) setTimeout(request, RETRY_DELAY);
      else if (key(windows) !== wanted) request();
    }

    // ---------- Управление ----------
    function set(k, value) {
      const min = k === windows.length - 1 ? 1 : 0;
      const v = Math.max(min, Math.min(room, value));
      if (windows[k] === v) return false;
      windows[k] = v;
      return true;
    }

    // Значение по высоте указателя над столбиком клеток
    function valueAt(c, y) {
      const rect = c.slots.getBoundingClientRect();
      return Math.ceil(((rect.bottom - y) / rect.height) * room);
    }

    // Протянуть по нескольким столбикам -- нарисовать окна одним движением
    let dragging = false;
    chart.addEventListener("pointerdown", (event) => {
      const k = columns.findIndex((c) => c.slider.contains(event.target));
      if (k < 0) return;
      dragging = true;
      chart.setPointerCapture(event.pointerId);
      columns[k].slider.focus({ preventScroll: true });
      if (set(k, valueAt(columns[k], event.clientY))) render();
      event.preventDefault();
    });
    chart.addEventListener("pointermove", (event) => {
      if (!dragging) return;
      const k = columns.findIndex((c) => {
        const rect = c.slider.getBoundingClientRect();
        return event.clientX >= rect.left - 2 && event.clientX <= rect.right + 2;
      });
      if (k >= 0 && set(k, valueAt(columns[k], event.clientY))) render();
    });
    const release = () => {
      if (!dragging) return;
      dragging = false;
      request();
    };
    chart.addEventListener("pointerup", release);
    chart.addEventListener("pointercancel", release);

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
      render();
      clearTimeout(keyTimer);
      keyTimer = setTimeout(request, KEY_DELAY);
    });

    function apply(list) {
      windows = list.slice();
      render();
      request();
    }
    role("reset").addEventListener("click", () => apply(current));
    // Как initial_schedule в planner.py: наименьшее число окон (от 1),
    // при котором 95 % ждут не дольше норматива, но не больше мест в зале
    role("erlang").addEventListener("click", () => apply(arrivals.map((n) => {
      let w = 1;
      while (w < room && erlangWait95(n / slot, service, w) > limit) w += 1;
      return w;
    })));
    role("live").addEventListener("click", () => {
      const same = key(windows) === key(current);
      document.dispatchEvent(new CustomEvent("live:trial", {
        detail: { windows: same ? null : windows.slice() },
      }));
    });

    section.hidden = false;
    render();
    request();  // окна не трогали -- сервер вернёт сохранённый расчёт
  }

  document.querySelectorAll("section.sandbox[data-try-url]").forEach(setup);
})();
