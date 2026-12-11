// Редактор потока и окон в форме сценария: день делится на интервалы
// по 60, 30 или 15 мин (поле «Шаг таблицы»).
//
// Сервер читает два текстовых поля -- arrivals и windows (числа через
// запятую). Вместо них редактор показывает таблицу: строка на каждый
// интервал, «клиентов за интервал», «открыто окон» (кнопки − и +, клетки -- места в зале)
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
  const minuteField = field("open_minute");
  const slotField = field("slot_minutes");
  const roomField = field("max_windows");
  const serviceField = field("mean_service");
  const limitField = field("wait_limit");
  const closeWrap = form.querySelector("[data-close-field]");
  const closeField = closeWrap.querySelector("input");
  const midnight = closeWrap.querySelector("[data-role=midnight]");
  const role = (name) => box.querySelector(`[data-role="${name}"]`);
  const rows = role("rows");
  const status = role("status");
  const errors = role("errors");
  const tableWrap = box.querySelector(".hours__wrap");
  const rawButton = role("raw");
  const timeHead = role("time-head");
  const flowHead = role("flow-head");

  const MAX_HOURS = Number(box.dataset.maxHours) || 14;
  // Клиентов в час; за интервал -- пропорционально его длине
  const MAX_ARRIVALS = Number(box.dataset.maxArrivals) || 200;
  const MAX_WINDOWS = Number(box.dataset.maxWindows) || 30;
  // Клетки мест в зале -- как в таблице «По часам» на странице сценария:
  // в большом зале их слишком много
  const MAX_SLOTS = 8;

  // Шаг таблицы, мин: в нём записаны arrivals и windows. Пределы строк
  // и потока -- как forms.max_slots и forms.max_arrivals на сервере.
  const SLOTS = [60, 30, 15];
  function chosenSlot() {
    const v = Number(slotField.value);
    return SLOTS.includes(v) ? v : 60;
  }
  let slotMin = chosenSlot();
  const maxRows = () => (MAX_HOURS * 60) / slotMin;
  const maxFlow = () => (MAX_ARRIVALS * slotMin) / 60;

  let arrivals = [];
  let windows = [];
  let cells = [];
  // Таблица построена (списки прочитаны). До этого -- или если их не
  // удалось прочитать -- обработчики не трогают текстовые поля.
  let active = false;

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
    // Больше MAX_WINDOWS сервер не примет -- и окон в таблице не больше
    return Number.isInteger(v) && v >= 1 ? Math.min(v, MAX_WINDOWS) : null;
  }

  function service() {
    const v = number(serviceField);
    return v !== null && v > 0 ? v : null;
  }

  // ---------- Подписи ----------

  // Минуты от полуночи -> «08:30» (как staffing.clock). За полночью --
  // по модулю суток: «01:00», а не «25:00» (такой день сервер не примет,
  // об этом говорит ошибка у времени закрытия)
  const clock = (t) => {
    const m = t % (24 * 60);
    return `${String(Math.floor(m / 60)).padStart(2, "0")}:` +
      String(m % 60).padStart(2, "0");
  };

  // Начало дня, минуты от полуночи: час и минуты открытия
  function startMinute() {
    const h = openHour();
    return h === null ? null : h * 60 + (Number(minuteField.value) || 0);
  }

  function rowLabel(i) {
    const start = startMinute();
    if (start === null) return `${i + 1}-й ${unit()}`;
    const from = start + i * slotMin;
    return `${clock(from)}–${clock(from + slotMin)}`;
  }

  const unit = () => (slotMin === 60 ? "час" : "интервал");
  // «в час» или «за 30 мин»
  const per = () => (slotMin === 60 ? "в час" : `за ${slotMin} мин`);

  function units(n) {
    return slotMin === 60 ? plural(n, "час", "часа", "часов")
      : plural(n, "интервал", "интервала", "интервалов");
  }

  function plural(n, one, few, many) {
    if (n % 10 === 1 && n % 100 !== 11) return one;
    if (n % 10 >= 2 && n % 10 <= 4 && !(n % 100 >= 12 && n % 100 <= 14)) return few;
    return many;
  }

  const format = (x) => x.toLocaleString("ru-RU", { maximumFractionDigits: 1 });

  // ---------- Нагрузка и формула Эрланга ----------

  // Загрузка окон rho = поток * время обслуживания / (шаг * окна) -- то же
  // правило, что overload_note на сервере: со 100 % очередь растёт.
  function load(i) {
    const rate = arrivals[i];
    const open = windows[i];
    const s = service();
    if (!rate) return { text: "—", state: "none", title: "клиентов нет" };
    if (!open) return { text: "закрыто", state: "bad", title: "клиенты приходят, а окна закрыты" };
    if (s === null) return { text: "—", state: "none", title: "" };
    const work = rate * s;
    const capacity = slotMin * open;
    const pct = Math.round((100 * work) / capacity);
    if (work > capacity) {
      return { text: `${Math.max(pct, 101)} %`, state: "bad",
               title: `окна не справляются: очередь растёт весь ${unit()}` };
    }
    if (work === capacity) {
      return { text: "100 %", state: "bad", title: "на пределе: запаса нет" };
    }
    const shown = Math.min(pct, 99);
    return shown >= 85
      ? { text: `${shown} %`, state: "warn", title: "запас небольшой" }
      : { text: `${shown} %`, state: "ok", title: "окна справляются" };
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
    flow.max = String(maxFlow());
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

  function invalid(input, bad) {
    if (bad) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }

  function refresh() {
    if (!active) return;
    const top = Math.max(1, ...arrivals);
    const r = room();
    const start = startMinute();
    // День за полночью -- ошибка сразу у времени работы, а не только
    // после отправки формы (там она выйдет у таблицы потока)
    const late = start !== null && start + arrivals.length * slotMin > 24 * 60;
    midnight.hidden = !late;
    midnight.textContent = late
      ? "День заходит за полночь: передвиньте открытие или закрытие" : "";
    closeWrap.classList.toggle("field--error", late);
    if (!late) {
      for (const e of [...errors.children]) {
        if (e.textContent.includes("полночь")) e.remove();
      }
    }
    timeHead.textContent = slotMin === 60 ? "Час" : "Интервал";
    flowHead.textContent = `Клиентов ${per()}`.replace(/ /g, "\u00a0");
    cells.forEach((cell, i) => {
      const label = rowLabel(i);
      cell.time.textContent = start === null ? `${i + 1}` : clock(start + i * slotMin);
      cell.flow.setAttribute("aria-label", `Клиентов ${per()}, ${label}`);
      cell.win.setAttribute("aria-label", `Открыто окон, ${label}`);
      cell.minus.setAttribute("aria-label", `Убрать окно, ${label}`);
      cell.plus.setAttribute("aria-label", `Добавить окно, ${label}`);
      show(cell.flow, arrivals[i]);
      show(cell.win, windows[i]);
      cell.win.max = r === null ? "" : String(r);
      invalid(cell.flow, arrivals[i] > maxFlow());
      invalid(cell.win, r !== null && windows[i] > r);
      // aria-disabled, а не disabled: отключённая кнопка теряет фокус, и
      // с клавиатуры пришлось бы искать её заново (клик на границе ничего
      // не меняет -- значение всё равно ограничено)
      cell.minus.setAttribute("aria-disabled", String(windows[i] <= 0));
      cell.plus.setAttribute("aria-disabled", String(r !== null && windows[i] >= r));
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

  // ---------- Оценка по формуле сбоку от формы ----------
  const estimate = form.querySelector("[data-role=erlang-summary]");
  const part = (name) => estimate.querySelector(`[data-role="estimate-${name}"]`);
  const oneDigit = new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1, maximumFractionDigits: 1,
  });
  const waitText = (m) => (Number.isFinite(m)
    ? longWait(m) ?? `${oneDigit.format(m)}\u00a0мин` : "очередь растёт");

  // Худший интервал, сколько интервалов нарушают норматив и загрузка
  // окон за день -- по тем же числам, что таблица
  // (Только по таблице: в режиме «Ввести списком» или без таблицы
  // её числа не те, что на экране, -- оценки нет)
  function summary() {
    estimate.hidden = !active || !raw.hidden;
    if (estimate.hidden) return;
    const s = service();
    const limit = number(limitField);
    if (s === null || limit === null || limit <= 0 || !arrivals.length) {
      showVerdict("Заполните поток, окна, время обслуживания и норматив.", "");
      for (const name of ["worst", "bad", "load"]) part(name).textContent = "—";
      return;
    }
    // Окон больше, чем примет сервер, не бывает: формула шла бы по
    // каждому окну, и огромное число в поле подвесило бы вкладку
    const waits = arrivals.map((a, i) =>
      erlangWait95(a / slotMin, s, Math.min(windows[i], MAX_WINDOWS)));
    const worst = Math.max(...waits);
    const at = waits.indexOf(worst);
    const bad = waits.filter((w) => w > limit).length;
    const work = arrivals.reduce((a, b) => a + b, 0) * s;
    const capacity = windows.reduce((a, b) => a + b, 0) * slotMin;
    part("worst-label").textContent = `Худший ${unit()}, 95 % ждут`;
    part("worst").textContent = `${waitText(worst)} · ${rowLabel(at)}`;
    part("bad").textContent = bad
      ? `${bad} ${plural(bad, "интервал", "интервала", "интервалов")} из ${waits.length}`
      : "нигде";
    part("load").textContent = capacity
      ? `${Math.round((100 * work) / capacity)} %` : "окна закрыты";
    showVerdict(bad ? "Норматив нарушен" : "Норматив выполнен", bad ? "bad" : "good");
  }

  // Вердикт читается экранной читалкой (aria-live): переписывается,
  // только когда изменился, а не на каждое нажатие клавиши
  function showVerdict(text, state) {
    const verdict = part("verdict");
    if (verdict.textContent !== text) verdict.textContent = text;
    verdict.className = `estimate__verdict ${state}`.trim();
  }
  limitField.addEventListener("input", summary);

  function totals() {
    const people = arrivals.reduce((a, b) => a + b, 0);
    // Окна по интервалам, переведённые в часы: 24,5 при шаге 30 мин
    const hours = (windows.reduce((a, b) => a + b, 0) * slotMin) / 60;
    const word = Number.isInteger(hours)
      ? plural(hours, "окно-час", "окно-часа", "окно-часов") : "окно-часа";
    role("totals").textContent =
      `За день в среднем ${people.toLocaleString("ru-RU")} ` +
      `${plural(people, "клиент", "клиента", "клиентов")} · ` +
      `${hours.toLocaleString("ru-RU", { maximumFractionDigits: 2 })} ${word}. ` +
      "Оплаченные часы и затраты со сменами посчитаются после сохранения.";
    summary();
  }

  // Списки для сервера -- из таблицы. В режиме «Ввести списком» поля
  // принадлежат пользователю: таблица их не переписывает.
  function sync() {
    if (!raw.hidden) return;
    arrivalsField.value = arrivals.join(", ");
    windowsField.value = windows.join(", ");
    const start = startMinute();
    // Полночь -- «00:00»: поле времени не знает «24:00»
    closeField.value = start === null ? ""
      : clock((start + arrivals.length * slotMin) % (24 * 60));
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
    // Значения правят -- сообщения сервера о прежних значениях устарели
    errors.replaceChildren();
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
      arrivals[i] = clampInt(v, 0, maxFlow());
      if (v > maxFlow()) say(`Не больше ${maxFlow()} клиентов ${per()}.`);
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

  // Число интервалов меняется временем закрытия. Новые интервалы получают
  // значения последнего, лишние убираются с конца.
  function resize(count) {
    const n = arrivals.length;
    const last = slotMin === 60 ? "часа" : "интервала";
    if (count > n) {
      for (let k = n; k < count; k += 1) {
        arrivals.push(arrivals[n - 1]);
        windows.push(windows[n - 1]);
      }
      say(`Добавлено ${count - n} ${units(count - n)} — значения взяты из последнего ${last}.`);
    } else if (count < n) {
      arrivals.length = count;
      windows.length = count;
      say(`Убрано ${n - count} ${units(n - count)} с конца дня.`);
    } else {
      say("");
    }
    build();
  }

  closeField.addEventListener("change", () => {
    const start = startMinute();
    const m = /^(\d{1,2}):(\d{2})/.exec(closeField.value);
    if (start === null || !m) {
      sync();
      return;
    }
    let close = Number(m[1]) * 60 + Number(m[2]);
    if (close === 0) close = 24 * 60;  // 00:00 -- полночь, конец суток
    const most = Math.max(1, Math.min(maxRows(), Math.floor((24 * 60 - start) / slotMin)));
    const exact = (close - start) / slotMin;
    const count = clampInt(Math.floor(exact), 1, most);
    resize(count);
    if (exact !== count) {
      const why = exact > most
        ? `День — не больше ${MAX_HOURS} ч от открытия и не позже полуночи.`
        : exact < 1 ? "Закрытие должно быть позже открытия."
          : `Закрытие — на границе интервала: шаг ${slotMin} мин.`;
      say(`${why} ${status.textContent}`.trim());
    }
  });

  openField.addEventListener("input", refresh);
  openField.addEventListener("change", refresh);
  minuteField.addEventListener("change", refresh);

  // 45 клиентов на 2 интервала -> 23 и 22: сумма та же
  function split(count, parts) {
    const base = Math.floor(count / parts);
    return Array.from({ length: parts }, (_, k) => base + (k < count % parts ? 1 : 0));
  }

  // Шаг сменился: те же клиенты за день раскладываются по новым
  // интервалам. Мельче -- поток интервала делится поровну, окна те же;
  // крупнее -- поток складывается, окон -- больше из объединяемых.
  slotField.addEventListener("change", () => {
    const next = chosenSlot();
    const before = slotMin;
    if (next === before) return;
    slotMin = next;
    // В режиме «Ввести списком» списки ведёт пользователь: они не
    // пересчитываются, и об этом надо сказать -- числа теперь значат другое
    if (!raw.hidden) {
      say(`Шаг ${next} мин: списки не пересчитаны — каждое число теперь ` +
          `относится к интервалу ${next} мин.`);
      return;
    }
    if (!active) return;
    if (next < before) {
      const f = before / next;
      arrivals = arrivals.flatMap((c) => split(c, f));
      windows = windows.flatMap((w) => Array(f).fill(w));
      say(`Шаг ${next} мин: каждый ${before === 60 ? "час" : "интервал"} разбит ` +
          `на ${f} — клиенты поделены поровну, окна те же.`);
    } else {
      const f = next / before;
      const a = [];
      const w = [];
      for (let i = 0; i < arrivals.length; i += f) {
        a.push(arrivals.slice(i, i + f).reduce((x, y) => x + y, 0));
        w.push(Math.max(...windows.slice(i, i + f)));
      }
      const longer = arrivals.length % f !== 0;
      arrivals = a;
      windows = w;
      say(`Шаг ${next} мин: интервалы объединены по ${f} — клиенты сложены, ` +
          "окон — наибольшее из объединённых." +
          (longer ? " День удлинился до границы нового интервала." : ""));
    }
    build();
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
          `${slotMin === 60 ? plural(cut, "часе", "часах", "часах")
            : plural(cut, "интервале", "интервалах", "интервалах")} окна урезаны до ${r}.`);
    }
    build();
  });

  role("erlang").addEventListener("click", () => {
    if (!ensureTable()) return;
    const s = service();
    const limit = number(limitField);
    const r = room();
    if (s === null || limit === null || limit <= 0 || r === null) {
      say("Сначала заполните время обслуживания, окна в зале и норматив.");
      return;
    }
    windows = erlangSchedule(arrivals, slotMin, s, limit, r);
    const short = windows
      .map((w, i) => (arrivals[i] * s >= slotMin * w && arrivals[i] > 0 ? i : -1))
      .filter((i) => i >= 0);
    say(short.length
      ? `Окна расставлены. Не хватает мест в зале: ${short.map(rowLabel).join(", ")}.`
      : `Окна расставлены по формуле Эрланга для норматива ${format(limit)} мин.`);
    refresh();
  });

  // ---------- Шаблоны формы потока ----------

  // Вес интервала по его середине x (0 -- открытие, 1 -- закрытие): ровный
  // фон и колокол там, где пик.
  const bell = (x, center) => Math.exp(-(((x - center) / 0.16) ** 2) / 2);
  const PRESETS = {
    flat: { name: "ровный", weight: () => 1 },
    morning: { name: "утренний пик", weight: (x) => 0.3 + bell(x, 0.15) },
    lunch: { name: "обеденный пик", weight: (x) => 0.3 + bell(x, 0.5) },
    evening: { name: "вечерний пик", weight: (x) => 0.3 + bell(x, 0.85) },
    two: { name: "два пика", weight: (x) => 0.3 + bell(x, 0.2) + bell(x, 0.8) },
  };

  // Целые числа с заданной суммой, пропорциональные весам (метод
  // наибольших остатков), не больше предела на интервал.
  function distribute(weights, total) {
    const top = maxFlow();
    const sum = weights.reduce((a, b) => a + b, 0);
    const exact = weights.map((w) => Math.min(top, (w / sum) * total));
    const result = exact.map(Math.floor);
    let left = Math.min(total, top * weights.length) -
      result.reduce((a, b) => a + b, 0);
    const order = exact
      .map((v, i) => [v - Math.floor(v), i])
      .sort((a, b) => b[0] - a[0]);
    for (let k = 0; left > 0 && order.length; k = (k + 1) % order.length) {
      const i = order[k][1];
      if (result[i] < top) {
        result[i] += 1;
        left -= 1;
      }
    }
    return result;
  }

  const presetSelect = role("preset");
  presetSelect.addEventListener("change", () => {
    const preset = PRESETS[presetSelect.value];
    presetSelect.value = "";
    if (!preset || !ensureTable()) return;
    const n = arrivals.length;
    const before = arrivals.reduce((a, b) => a + b, 0);
    // Клиентов за день столько же, сколько было (если было ноль -- по 20
    // в час, иначе распределять нечего)
    const total = before || Math.max(1, Math.round((20 * slotMin) / 60)) * n;
    arrivals = distribute(
      arrivals.map((_, i) => preset.weight((i + 0.5) / n)), total);
    const after = arrivals.reduce((a, b) => a + b, 0);
    say(after < total
      ? `Поток: ${preset.name}. Больше ${maxFlow()} ${per()} нельзя, поэтому за день ${after} вместо ${total}.`
      : `Поток: ${preset.name}, за день по-прежнему ${after}. Окна не менялись.`);
    refresh();
  });

  // ---------- Загрузка профиля из CSV ----------

  // Подпись строки: «09:00», «08:30–09:00»
  const TIME = /^(\d{1,2}):(\d{2})/;
  const RANGE = /^(\d{1,2}):(\d{2})\s*[–—-]\s*(\d{1,2}):(\d{2})/;

  // Понимает выгрузку со страницы сценария («Час;Клиентов в час;Окон
  // открыто;…» или «Интервал;Клиентов за 30 мин;…»), столбец или строку
  // чисел, разделители «;», табуляцию и запятую, десятичную запятую.
  // Возвращает и начало дня со шагом, если их видно по подписям строк.
  function readTable(text) {
    const lines = text.replace(/^\ufeff/, "").split(/\r?\n/)
      .map((l) => l.trim()).filter(Boolean);
    if (!lines.length) throw new Error("Файл пустой.");
    const sep = /;/.test(lines[0]) ? ";" : /\t/.test(lines[0]) ? "\t"
      : /,/.test(lines[0]) ? "," : /\s+/;
    const rowsOf = lines.map((l) => l.split(sep).map((c) => c.trim().replace(/^"|"$/g, "")));
    const num = (cell) => {
      // Пробел внутри числа допустим только как разделитель тысяч
      // («1 200»); «5 7» -- это не число 57
      const raw = cell.trim();
      const t = (/^\d{1,3}([ \u00a0]\d{3})+(,\d+)?$/.test(raw)
        ? raw.replace(/[ \u00a0]/g, "") : raw).replace(",", ".");
      return t !== "" && Number.isFinite(Number(t)) ? Number(t) : null;
    };
    let header = null;
    if (rowsOf[0].some((c) => c && num(c) === null && !/^\d{1,2}:\d{2}/.test(c))) {
      header = rowsOf.shift();
    }
    let flow;
    let open = null;
    let wins = null;
    const find = (re) => (header ? header.findIndex((h) => re.test(h)) : -1);
    const flowCol = find(/клиент|поток|чел/i);
    const winCol = find(/окн|окон/i);
    // Без столбца «Клиентов» по заголовку в строках допустимы только
    // числа и подписи часов («09:00…»)
    if (flowCol < 0) {
      rowsOf.forEach((r, k) => {
        const bad = r.find((c) => c && num(c) === null && !/^\d{1,2}:\d{2}/.test(c));
        if (bad !== undefined) {
          throw new Error(`В строке ${k + 1 + (header ? 1 : 0)} не число: «${bad.slice(0, 20)}».`);
        }
      });
    }
    if (flowCol >= 0) {
      flow = rowsOf.map((r) => num(r[flowCol] ?? ""));
      if (winCol >= 0) wins = rowsOf.map((r) => num(r[winCol] ?? ""));
    } else if (rowsOf.length <= 2 && !/^\d{1,2}:\d{2}/.test(rowsOf[0][0]) &&
               rowsOf[0].filter((c) => num(c) !== null).length >
                 (rowsOf.length === 1 ? 1 : 2)) {
      // Строка чисел (как в Excel по горизонтали); вторая -- окна
      flow = rowsOf[0].map(num).filter((v) => v !== null);
      if (rowsOf[1]) wins = rowsOf[1].map(num).filter((v) => v !== null);
    } else {
      // Столбцы: необязательный час, затем клиенты и, может быть, окна
      let numeric = rowsOf.map((r) => r.map(num).filter((v) => v !== null));
      // Разное число значений в строках -- непонятно, что где: лучше
      // сказать, чем молча потерять часть чисел
      if (new Set(numeric.map((r) => r.length)).size > 1) {
        throw new Error("В строках разное число значений.");
      }
      // Первый столбец -- номера часов (9, 10, 11, …), если за ним ещё
      // два числа: клиенты и окна
      const first = numeric.map((r) => r[0]);
      if (numeric.length > 1 && numeric.every((r) => r.length >= 3) &&
          first.every((h, k) => Number.isInteger(h) && h === first[0] + k) &&
          first[0] >= 0 && first[first.length - 1] <= 23) {
        open = first[0];
        numeric = numeric.map((r) => r.slice(1));
      }
      flow = numeric.map((r) => (r.length ? r[0] : null));
      if (numeric.every((r) => r.length >= 2)) wins = numeric.map((r) => r[1]);
    }
    // Номера часов в первом столбце (9, 10, …) -- шаг 60 мин; подписи
    // «08:30–09:00» -- начало дня и шаг по ним
    let start = open === null ? null : open * 60;
    let fileSlot = open === null ? null : 60;
    const minutes = (h, m) => Number(h) * 60 + Number(m);
    const firstTime = open === null && flowCol !== 0 && TIME.exec(rowsOf[0]?.[0] || "");
    if (firstTime) {
      start = minutes(firstTime[1], firstTime[2]);
      const next = TIME.exec(rowsOf[1]?.[0] || "");
      const range = RANGE.exec(rowsOf[0][0]);
      const gap = next ? minutes(next[1], next[2]) - start
        : range ? minutes(range[3], range[4]) - start : null;
      if (SLOTS.includes(gap)) fileSlot = gap;
      // Открыть можно только в :00, :15, :30 или :45
      if (start % 15 !== 0 || start >= 24 * 60) start = null;
    }
    const slot = fileSlot ?? slotMin;
    const rowsMax = (MAX_HOURS * 60) / slot;
    const check = (list, what, high, why) => {
      if (list.some((v) => v === null || v < 0 || !Number.isInteger(v))) {
        throw new Error(`${what}: нужны целые неотрицательные числа.`);
      }
      if (list.some((v) => v > high)) throw new Error(`${what}: не больше ${high} — ${why}.`);
    };
    if (!flow.length) throw new Error("Не нашлось чисел.");
    if (flow.length > rowsMax) {
      throw new Error(`В файле ${flow.length} ${plural(flow.length, "строка", "строки", "строк")}, ` +
                      `а при шаге ${slot} мин можно не больше ${rowsMax}.`);
    }
    check(flow, "Клиенты", (MAX_ARRIVALS * slot) / 60,
          slot === 60 ? "предел модели на час" : `предел модели на ${slot} мин`);
    if (!flow.some((v) => v > 0)) throw new Error("Во всех строках ноль клиентов.");
    if (wins) {
      if (wins.length !== flow.length) wins = null;
      else check(wins, "Окна", room() ?? Infinity, "столько окон в зале");
    }
    return { flow, wins, start, slot: fileSlot };
  }

  function showTable() {
    raw.hidden = true;
    tableWrap.hidden = false;
    closeWrap.hidden = false;
    errors.hidden = false;
    rawButton.textContent = "Ввести списком";
  }

  // Списки из текстовых полей -- в таблицу. false и сообщение, если их
  // не прочитать.
  function applyRaw() {
    const a = parse(arrivalsField.value);
    const w = parse(windowsField.value);
    if (!a || !w || !a.length) {
      say("Не получилось прочитать списки: нужны целые числа через запятую или пробел.");
      return false;
    }
    if (a.length !== w.length) {
      say(`В потоке ${a.length} ${plural(a.length, "число", "числа", "чисел")}, ` +
          `а в окнах ${w.length}: нужно поровну.`);
      return false;
    }
    if (a.length > maxRows()) {
      say(`Не больше ${maxRows()} ${units(maxRows())}: день — до ${MAX_HOURS} ч.`);
      return false;
    }
    arrivals = a;
    windows = w;
    active = true;
    showTable();
    say("");
    build();
    return true;
  }

  // Перед действием над таблицей в режиме «Ввести списком» сначала
  // забираем то, что пользователь ввёл в поля
  function ensureTable() {
    return raw.hidden || applyRaw();
  }

  const fileInput = role("file");
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    fileInput.value = "";  // тот же файл можно загрузить снова
    if (!file) return;
    if (file.size > 100000) {
      say("Файл слишком большой: нужен профиль на один день.");
      return;
    }
    let table;
    try {
      table = readTable(await file.text());
    } catch (error) {
      say(`Не получилось загрузить «${file.name}». ${error.message}`);
      return;
    }
    const n = table.flow.length;
    let note = "";
    if (table.slot !== null && table.slot !== slotMin) {
      slotMin = table.slot;
      slotField.value = String(table.slot);
      note += ` Шаг таблицы — ${table.slot} мин, как в файле.`;
    }
    if (table.start !== null && table.start + n * slotMin <= 24 * 60) {
      openField.value = String(Math.floor(table.start / 60));
      minuteField.value = String(table.start % 60);
    } else if ((startMinute() ?? 0) + n * slotMin > 24 * 60) {
      note += " День заходит за полночь — передвиньте открытие.";
    }
    const last = windows[windows.length - 1] ?? 1;
    windows = table.wins || table.flow.map((_, i) => windows[i] ?? last);
    arrivals = table.flow;
    active = true;
    showTable();
    build();
    const people = arrivals.reduce((a, b) => a + b, 0);
    say(`Загружено из «${file.name}»: ${n} ${units(n)}, ${people} ` +
        `${plural(people, "клиент", "клиента", "клиентов")} за день` +
        (table.wins ? ", окна тоже из файла." : "; окна прежние.") + note);
  });

  // Ввод списком -- для вставки из таблицы Excel и для длинных правок
  rawButton.addEventListener("click", () => {
    if (raw.hidden) {
      raw.hidden = false;
      tableWrap.hidden = true;
      // Время закрытия и ошибки над таблицей относятся к таблице; у полей
      // свои сообщения
      closeWrap.hidden = true;
      errors.hidden = true;
      estimate.hidden = true;
      rawButton.textContent = "Показать таблицей";
      arrivalsField.focus();
      return;
    }
    applyRaw();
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
      startArrivals.length > maxRows()) {
    return;
  }
  arrivals = startArrivals;
  windows = startWindows;
  active = true;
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
