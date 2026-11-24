// Редактор потока и окон по часам в форме сценария.
//
// Сервер читает два текстовых поля -- arrivals и windows (числа через
// запятую). Вместо них редактор показывает таблицу: строка на каждый час,
// «клиентов в час», «открыто окон» (кнопки − и +, клетки -- места в зале)
// и нагрузка окон. Текстовые поля заполняются из таблицы при каждом
// изменении, поэтому длины списков всегда совпадают. Без JavaScript
// работают сами текстовые поля.
(() => {
  "use strict";

  const box = document.querySelector("[data-hours]");
  if (!box) return;
  const form = box.closest("form");
  const raw = form.querySelector("[data-hours-raw]");
  const field = (name) => form.elements.namedItem(name);
  const arrivalsField = field("arrivals");
  const windowsField = field("windows");
  const openField = field("open_hour");
  const roomField = field("max_windows");
  const serviceField = field("mean_service");
  const limitField = field("wait_limit");
  const closeWrap = form.querySelector("[data-close-field]");
  const closeField = closeWrap.querySelector("input");
  const role = (name) => box.querySelector(`[data-role="${name}"]`);
  const rows = role("rows");
  const status = role("status");
  const errors = role("errors");
  const tableWrap = box.querySelector(".hours__wrap");
  const rawButton = role("raw");

  const MAX_HOURS = Number(box.dataset.maxHours) || 14;
  const MAX_ARRIVALS = Number(box.dataset.maxArrivals) || 200;
  // Клетки мест в зале -- как в таблице «По часам» на странице сценария:
  // в большом зале их слишком много
  const MAX_SLOTS = 8;

  let arrivals = [];
  let windows = [];
  let cells = [];

  // ---------- Чтение полей ----------

  // Тот же разбор, что parse_int_list на сервере
  function parse(text) {
    const parts = (text || "").split(/[,;\s]+/).filter(Boolean);
    if (!parts.every((p) => /^\d+$/.test(p))) return null;
    return parts.map(Number);
  }

  function number(input) {
    const text = input.value.trim().replace(",", ".");
    const value = Number(text);
    return text !== "" && Number.isFinite(value) ? value : null;
  }

  function openHour() {
    const v = number(openField);
    return Number.isInteger(v) && v >= 0 && v <= 23 ? v : null;
  }

  function room() {
    const v = number(roomField);
    return Number.isInteger(v) && v >= 1 ? v : null;
  }

  function service() {
    const v = number(serviceField);
    return v !== null && v > 0 ? v : null;
  }

  // ---------- Подписи ----------

  const pad = (h) => String(h).padStart(2, "0") + ":00";

  function hourLabel(i) {
    const open = openHour();
    return open === null ? `${i + 1}-й час` : `${pad(open + i)}–${pad(open + i + 1)}`;
  }

  function plural(n, one, few, many) {
    if (n % 10 === 1 && n % 100 !== 11) return one;
    if (n % 10 >= 2 && n % 10 <= 4 && !(n % 100 >= 12 && n % 100 <= 14)) return few;
    return many;
  }

  const format = (x) => x.toLocaleString("ru-RU", { maximumFractionDigits: 1 });

  // ---------- Нагрузка и формула Эрланга ----------

  // Загрузка окон rho = поток * время обслуживания / (60 * окна) -- то же
  // правило, что overload_note на сервере: со 100 % очередь растёт.
  function load(i) {
    const rate = arrivals[i];
    const open = windows[i];
    const s = service();
    if (!rate) return { text: "—", state: "none", title: "клиентов нет" };
    if (!open) return { text: "закрыто", state: "bad", title: "клиенты приходят, а окна закрыты" };
    if (s === null) return { text: "—", state: "none", title: "" };
    const work = rate * s;
    const capacity = 60 * open;
    const pct = Math.round((100 * work) / capacity);
    if (work > capacity) {
      return { text: `${Math.max(pct, 101)} %`, state: "bad",
               title: "окна не справляются: очередь растёт весь час" };
    }
    if (work === capacity) {
      return { text: "100 %", state: "bad", title: "на пределе: запаса нет" };
    }
    const shown = Math.min(pct, 99);
    return shown >= 85
      ? { text: `${shown} %`, state: "warn", title: "запас небольшой" }
      : { text: `${shown} %`, state: "ok", title: "окна справляются" };
  }

  // 95-й процентиль ожидания по Эрлангу C -- как wait_quantile в erlang.py
  // (окна устойчивы: поток * время обслуживания < окон).
  function erlangWait95(lam, s, c) {
    const offered = lam * s;
    let term = 1;
    let sum = 1;
    for (let k = 1; k < c; k += 1) {
      term *= offered / k;
      sum += term;
    }
    const top = (term * offered) / (c - offered);
    const pWait = top / (sum + top);
    const tail = 1 - 0.95;
    if (pWait <= tail) return 0;
    return Math.log(pWait / tail) / (c / s - lam);
  }

  // Как initial_schedule в planner.py: в каждом часе наименьшее число
  // окон (от 1), при котором 95 % ждут не дольше норматива, но не больше,
  // чем мест в зале.
  function erlangSchedule(limit, s, maxWindows) {
    return arrivals.map((perHour) => {
      const lam = perHour / 60.0;
      let w = 1;
      while (w < maxWindows) {
        const stable = lam * s < w;
        if (stable && erlangWait95(lam, s, w) <= limit) break;
        w += 1;
      }
      return w;
    });
  }

  // ---------- Таблица ----------

  function make(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "class") node.className = value;
      else if (key.startsWith("data-") || key.startsWith("aria-")) node.setAttribute(key, value);
      else node[key] = value;
    }
    node.append(...children);
    return node;
  }

  function numberInput(cls) {
    return make("input", { class: cls, type: "number", inputMode: "numeric",
                           min: "0", step: "1" });
  }

  function makeRow(i, slotsCount) {
    const time = make("th", { scope: "row", class: "hours__time" });
    const flow = numberInput("hours__input");
    flow.max = String(MAX_ARRIVALS);
    flow.dataset.kind = "flow";
    const bar = make("i", { class: "hours__bar" });
    const minus = make("button", { type: "button", class: "stepper__btn", "data-step": "-1" }, "−");
    const plus = make("button", { type: "button", class: "stepper__btn", "data-step": "1" }, "+");
    const win = numberInput("stepper__input");
    win.dataset.kind = "windows";
    const slots = make("span", { class: "hours__slots", "aria-hidden": "true" });
    for (let k = 0; k < slotsCount; k += 1) {
      slots.append(make("i", { class: "hslot", "data-slot": String(k) }));
    }
    const loadChip = make("span", { class: "load" });
    const tr = make("tr", { "data-i": String(i) },
      time,
      make("td", {}, make("span", { class: "hours__flow" }, flow,
        make("span", { class: "hours__track", "aria-hidden": "true" }, bar))),
      make("td", {}, make("span", { class: "hours__win" },
        make("span", { class: "stepper" }, minus, win, plus), slots)),
      make("td", {}, loadChip));
    return { tr, time, flow, bar, minus, plus, win, slots, loadChip };
  }

  function build() {
    const r = room();
    const slotsCount = r !== null && r <= MAX_SLOTS ? r : 0;
    cells = arrivals.map((_, i) => makeRow(i, slotsCount));
    rows.replaceChildren(...cells.map((c) => c.tr));
    refresh();
  }

  // Значение поля обновляется, только если пользователь не набирает в нём
  // прямо сейчас: иначе курсор прыгал бы, а пустое поле заполнялось нулём.
  function show(input, value) {
    if (document.activeElement === input && number(input) === value) return;
    if (input.value !== String(value)) input.value = String(value);
  }

  function refresh() {
    const top = Math.max(1, ...arrivals);
    const r = room();
    cells.forEach((cell, i) => {
      const label = hourLabel(i);
      const open = openHour();
      cell.time.textContent = open === null ? `${i + 1}` : pad(open + i);
      cell.flow.setAttribute("aria-label", `Клиентов в час, ${label}`);
      cell.win.setAttribute("aria-label", `Открыто окон, ${label}`);
      cell.minus.setAttribute("aria-label", `Убрать окно, ${label}`);
      cell.plus.setAttribute("aria-label", `Добавить окно, ${label}`);
      show(cell.flow, arrivals[i]);
      show(cell.win, windows[i]);
      cell.win.max = r === null ? "" : String(r);
      cell.flow.toggleAttribute("aria-invalid", arrivals[i] > MAX_ARRIVALS);
      cell.win.toggleAttribute("aria-invalid", r !== null && windows[i] > r);
      cell.minus.disabled = windows[i] <= 0;
      cell.plus.disabled = r !== null && windows[i] >= r;
      cell.bar.style.width = `${(100 * arrivals[i]) / top}%`;
      cell.slots.querySelectorAll(".hslot").forEach((slot, k) => {
        slot.classList.toggle("hslot--on", k < windows[i]);
      });
      const l = load(i);
      cell.loadChip.textContent = l.text;
      cell.loadChip.className = `load load--${l.state}`;
      cell.loadChip.title = l.title;
    });
    totals();
    sync();
  }

  function totals() {
    const people = arrivals.reduce((a, b) => a + b, 0);
    const hours = windows.reduce((a, b) => a + b, 0);
    role("totals").textContent =
      `За день в среднем ${people.toLocaleString("ru-RU")} ` +
      `${plural(people, "клиент", "клиента", "клиентов")} · ${hours} ` +
      `${plural(hours, "окно-час", "окно-часа", "окно-часов")}. ` +
      "Оплаченные часы и затраты со сменами посчитаются после сохранения.";
  }

  // Списки для сервера -- из таблицы
  function sync() {
    arrivalsField.value = arrivals.join(", ");
    windowsField.value = windows.join(", ");
    const open = openHour();
    closeField.value = open === null ? "" : String(open + arrivals.length);
  }

  function say(text) {
    status.textContent = text;
  }

  // ---------- Изменения ----------

  function clampInt(value, low, high) {
    const v = Math.round(value);
    return Math.min(Math.max(v, low), high);
  }

  // Пока набирают -- принимаем любое целое (проверит сервер); по уходу
  // из поля -- приводим к допустимому.
  rows.addEventListener("input", (event) => {
    const input = event.target;
    const i = Number(input.closest("tr").dataset.i);
    const v = number(input);
    if (v === null || v < 0 || !Number.isInteger(v)) return;
    if (input.dataset.kind === "flow") arrivals[i] = v;
    else windows[i] = v;
    refresh();
  });

  rows.addEventListener("change", (event) => {
    const input = event.target;
    const i = Number(input.closest("tr").dataset.i);
    const v = number(input) ?? 0;
    if (input.dataset.kind === "flow") {
      arrivals[i] = clampInt(v, 0, MAX_ARRIVALS);
      if (v > MAX_ARRIVALS) say(`Не больше ${MAX_ARRIVALS} клиентов в час.`);
    } else {
      const r = room() ?? Infinity;
      windows[i] = clampInt(v, 0, r);
      if (v > r) say(`В зале ${r} ${plural(r, "окно", "окна", "окон")} — больше не открыть.`);
    }
    input.value = "";  // show() запишет приведённое значение
    refresh();
  });

  rows.addEventListener("click", (event) => {
    const tr = event.target.closest("tr");
    if (!tr) return;
    const i = Number(tr.dataset.i);
    const r = room() ?? Infinity;
    const step = event.target.closest("[data-step]");
    const slot = event.target.closest("[data-slot]");
    if (step) {
      windows[i] = clampInt(windows[i] + Number(step.dataset.step), 0, r);
    } else if (slot) {
      // Клик по клетке открывает окна до неё; по последней открытой --
      // закрывает её
      const k = Number(slot.dataset.slot) + 1;
      windows[i] = windows[i] === k ? k - 1 : k;
    } else {
      return;
    }
    refresh();
  });

  // Число часов меняется часом закрытия. Новые часы получают значения
  // последнего часа, лишние убираются с конца.
  function resize(count) {
    const n = arrivals.length;
    if (count > n) {
      for (let k = n; k < count; k += 1) {
        arrivals.push(arrivals[n - 1]);
        windows.push(windows[n - 1]);
      }
      say(`Добавлено ${count - n} ч — значения взяты из последнего часа.`);
    } else if (count < n) {
      arrivals.length = count;
      windows.length = count;
      say(`Убрано ${n - count} ч с конца дня.`);
    } else {
      say("");
    }
    build();
  }

  closeField.addEventListener("change", () => {
    const open = openHour();
    const close = number(closeField);
    if (open === null || close === null) {
      sync();
      return;
    }
    const most = Math.min(MAX_HOURS, 24 - open);
    const count = clampInt(close - open, 1, most);
    resize(count);
    if (close - open !== count) {
      const why = count === most
        ? `День — не больше ${most} ч от открытия и не позже полуночи.`
        : "Закрытие должно быть позже открытия.";
      say(`${why} ${status.textContent}`.trim());
    }
  });

  openField.addEventListener("input", refresh);
  openField.addEventListener("change", () => {
    const open = openHour();
    if (open !== null && open + arrivals.length > 24) {
      say("День заходит за полночь: передвиньте открытие или уменьшите час закрытия.");
    }
    refresh();
  });

  serviceField.addEventListener("input", refresh);

  // Зал стал меньше -- окна сверх мест урезаются (по уходу из поля, иначе
  // набор «12» на миг дал бы «1» и урезал всё)
  roomField.addEventListener("change", () => {
    const r = room();
    if (r === null) return;
    const cut = windows.filter((w) => w > r).length;
    windows = windows.map((w) => Math.min(w, r));
    if (cut) {
      say(`В зале ${r} ${plural(r, "окно", "окна", "окон")}: в ${cut} ` +
          `${plural(cut, "часе", "часах", "часах")} окна урезаны до ${r}.`);
    }
    build();
  });

  role("erlang").addEventListener("click", () => {
    const s = service();
    const limit = number(limitField);
    const r = room();
    if (s === null || limit === null || limit <= 0 || r === null) {
      say("Сначала заполните время обслуживания, окна в зале и норматив.");
      return;
    }
    windows = erlangSchedule(limit, s, r);
    const short = windows
      .map((w, i) => (arrivals[i] * s >= 60 * w && arrivals[i] > 0 ? i : -1))
      .filter((i) => i >= 0);
    say(short.length
      ? `Окна расставлены. Не хватает мест в зале: ${short.map(hourLabel).join(", ")}.`
      : `Окна расставлены по формуле Эрланга для норматива ${format(limit)} мин.`);
    refresh();
  });

  // Ввод списком -- для вставки из таблицы Excel и для длинных правок
  rawButton.addEventListener("click", () => {
    if (raw.hidden) {
      raw.hidden = false;
      tableWrap.hidden = true;
      rawButton.textContent = "Показать таблицей";
      arrivalsField.focus();
      return;
    }
    const a = parse(arrivalsField.value);
    const w = parse(windowsField.value);
    if (!a || !w || !a.length) {
      say("Не получилось прочитать списки: нужны целые числа через запятую или пробел.");
      return;
    }
    if (a.length !== w.length) {
      say(`В потоке ${a.length} ${plural(a.length, "число", "числа", "чисел")}, ` +
          `а в окнах ${w.length}: нужно поровну.`);
      return;
    }
    if (a.length > MAX_HOURS) {
      say(`Не больше ${MAX_HOURS} часов.`);
      return;
    }
    arrivals = a;
    windows = w;
    raw.hidden = true;
    tableWrap.hidden = false;
    rawButton.textContent = "Ввести списком";
    say("");
    build();
  });

  // На всякий случай -- свежие списки перед отправкой (в режиме таблицы)
  form.addEventListener("submit", () => {
    if (raw.hidden) sync();
  });

  // ---------- Запуск ----------

  const startArrivals = parse(arrivalsField.value);
  const startWindows = parse(windowsField.value);
  // Списки не читаются или разной длины (сервер уже показал ошибку у
  // поля) -- остаются текстовые поля: таблица из них не строится.
  if (!startArrivals || !startWindows || !startArrivals.length ||
      startArrivals.length !== startWindows.length ||
      startArrivals.length > MAX_HOURS) {
    return;
  }
  arrivals = startArrivals;
  windows = startWindows;
  // Ошибки сервера у скрытых полей-списков -- над таблицей
  const messages = [...raw.querySelectorAll(".error")].map((e) => e.textContent.trim());
  for (const text of messages) {
    errors.append(make("small", { class: "error" }, text));
  }
  raw.hidden = true;
  box.hidden = false;
  closeWrap.hidden = false;
  build();
})();
