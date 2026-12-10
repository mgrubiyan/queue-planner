// Окно хода подбора расписания для формы с атрибутом data-plan="<id окна>".
//
// Форма отправляется через fetch с заголовком Accept: text/event-stream,
// и сервер присылает ход подбора по мере расчёта (Server-Sent Events):
// номер шага, текущее расписание и его процентили по часам. Окно рисует
// их на графике, а по событию done открывает страницу результата.
// Без JavaScript или в старом браузере форма отправляется обычным образом
// (тогда работает static/busy.js), и результат будет тем же.

(() => {
  const STEP_TEXT = {
    1: "Считаю начальное расписание по формуле Эрланга…",
    2: "Добавляю сотрудников в часы, где норматив нарушен…",
    3: "Убираю смены, без которых норматив выполняется…",
    4: "Проверяю расписание на второй, независимой выборке клиентов…",
    5: "Расписание найдено. Считаю итоговые показатели и сохраняю " +
       "результат — отменить уже нельзя…",
  };
  const WINDOW_FORMS = ["окно", "окна", "окон"];
  const HOUR_FORMS = ["окно-час", "окно-часа", "окно-часов"];
  const IN_HOURS = ["часе", "часах", "часах"]; // «в 1 часе», «в 5 часах»
  const IN_SLOTS = ["интервале", "интервалах", "интервалах"];
  const NETWORK_ERROR = "Связь с сервером прервалась. Можно подобрать " +
                        "расписание без индикатора хода.";
  // Связь оборвалась на шаге сохранения: сервер мог успеть сохранить
  // результат, а мог и не успеть. Повторный подбор в первом случае создал
  // бы второй такой же сценарий, поэтому сначала -- список сценариев.
  const SAVE_UNKNOWN = "Связь с сервером прервалась во время сохранения: " +
                       "результат мог сохраниться, а мог и нет. " +
                       "Проверьте список сценариев, прежде чем запускать " +
                       "подбор снова.";
  const decimal = new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1, maximumFractionDigits: 1,
  });
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  function setup(form) {
    const dialog = document.getElementById(form.dataset.plan);
    // requestSubmit нужен кнопке «Подобрать без индикатора»
    // (в Safari он появился позже, чем остальное).
    if (!dialog || typeof dialog.showModal !== "function" ||
        typeof form.requestSubmit !== "function" ||
        !window.fetch || !window.TextDecoderStream) {
      return; // остаётся обычная отправка формы
    }
    const $ = (role) => dialog.querySelector(`[data-role="${role}"]`);
    const ui = {
      title: dialog.querySelector(".plan__title"),
      time: $("time"), chart: $("chart"), status: $("status"),
      announce: $("announce"),
      evaluations: $("evaluations"), worst: $("worst"), hours: $("hours"),
      cancel: $("cancel"), actions: dialog.querySelector(".plan__actions"),
      steps: [...dialog.querySelectorAll("[data-step]")],
    };
    // Подписи интервалов: полные («08:30–09:00») для подсказок и
    // короткие («9», «10») под столбцами; slot -- длина интервала, мин
    const labels = JSON.parse(dialog.dataset.labels);
    const ticks = JSON.parse(dialog.dataset.ticks);
    const slot = Number(dialog.dataset.slot) || 60;
    const hourly = slot === 60;
    const was = JSON.parse(dialog.dataset.windows);
    const limit = Number(dialog.dataset.limit);
    const room = Number(dialog.dataset.room);
    const initialTitle = ui.title.textContent;
    const columns = buildChart(ui.chart, ticks);

    let run = null; // текущий запуск подбора

    form.addEventListener("submit", (event) => {
      // data-plan снимается кнопкой «Подобрать без индикатора»:
      // тогда форму отправляет браузер, а кнопку оформляет busy.js.
      if (event.defaultPrevented || !form.dataset.plan) return;
      event.preventDefault();
      if (!run) start();
    });

    // Escape закрывает окно так же, как «Отменить». На шаге 5 результат
    // уже сохраняется, а после done ждём переход -- тогда не закрываем.
    dialog.addEventListener("cancel", (event) => {
      if (run && (run.state === "done" ||
                  (run.state === "working" && run.step === 5))) {
        event.preventDefault();
        return;
      }
      stop();
    });
    ui.cancel.addEventListener("click", () => {
      stop();
      dialog.close();
    });
    // Окно может закрыться и в обход stop(): например, браузер закрывает
    // его по второму Escape подряд, не спрашивая страницу. Запуск тогда
    // сбрасывается, иначе кнопка подбора перестала бы работать.
    dialog.addEventListener("close", () => {
      // На шаге 5 расписание уже сохраняется: обрыв соединения отменил
      // бы сохранение молча, поэтому окно возвращается на место
      if (run && run.state === "working" && run.step === 5) {
        dialog.showModal();
        return;
      }
      if (run && run.state !== "done") stop();
    });
    // Кнопка «Назад» может вернуть страницу из кеша с открытым окном
    // или с запуском, который уже открыл страницу результата.
    window.addEventListener("pageshow", (event) => {
      if (!event.persisted) return;
      form.dataset.plan = dialog.id;
      stop();
      if (dialog.open) dialog.close();
    });

    function start() {
      run = {
        controller: new AbortController(),
        started: performance.now(),
        state: "working", step: 0, visited: new Set(),
        latest: null, frame: 0, timer: 0,
      };
      reset();
      dialog.showModal();
      run.timer = setInterval(tick, 100);
      const current = run;
      stream(current).catch((error) => {
        if (run === current && error.name !== "AbortError") {
          connectionLost(current);
        }
      });
    }

    function connectionLost(current) {
      if (current.step === 5) fail(SAVE_UNKNOWN, "list");
      else fail(NETWORK_ERROR, "plain");
    }

    // Отмена: обрыв соединения останавливает подбор и на сервере.
    function stop() {
      if (!run) return;
      run.controller.abort();
      clearInterval(run.timer);
      cancelAnimationFrame(run.frame);
      run = null;
    }

    function reset() {
      dialog.dataset.state = "working";
      ui.title.textContent = initialTitle;
      ui.time.textContent = format(0) + " с";
      ui.evaluations.textContent = "0";
      ui.worst.textContent = "—";
      ui.worst.className = "";
      ui.cancel.textContent = "Отменить";
      ui.cancel.disabled = false;
      for (const button of ui.actions.querySelectorAll("[data-extra]")) {
        button.remove();
      }
      setStep(1);
      ui.status.textContent = "Запускаю подбор…";
      draw(was, null);
    }

    function tick() {
      const seconds = (performance.now() - run.started) / 1000;
      ui.time.textContent = format(seconds) + " с";
    }

    async function stream(current) {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { Accept: "text/event-stream" },
        signal: current.controller.signal,
      });
      if (!response.ok) {
        await failByStatus(response);
        return;
      }
      const type = response.headers.get("Content-Type") || "";
      if (!type.includes("text/event-stream")) {
        fail(NETWORK_ERROR, "plain");
        return;
      }
      const reader = response.body
        .pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        let end;
        while ((end = buffer.indexOf("\n\n")) >= 0) {
          handle(buffer.slice(0, end));
          buffer = buffer.slice(end + 2);
        }
      }
      // Поток закончился без done или failed: соединение оборвалось.
      if (run === current && current.state === "working") {
        connectionLost(current);
      }
    }

    function handle(chunk) {
      let event = "message";
      let data = "";
      for (const line of chunk.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
        // строки, начинающиеся с ':', -- проверка связи, их пропускаем
      }
      if (!run || !data) return;
      const payload = JSON.parse(data);
      if (event === "progress") progress(payload);
      else if (event === "done") finish(payload.url);
      else if (event === "failed") fail(payload.message);
    }

    // За один кадр может прийти много событий -- рисуем только последнее.
    function progress(state) {
      if (state.windows) run.latest = state;
      if (state.step !== run.step) setStep(state.step);
      if (!state.windows || run.frame) return;
      const current = run;
      run.frame = requestAnimationFrame(() => {
        current.frame = 0;
        if (run !== current) return;
        draw(current.latest.windows, current.latest.p95);
        ui.evaluations.textContent = String(current.latest.evaluations);
        ui.status.textContent = narrate();
      });
    }

    // Что подбор делает сейчас -- в цифрах, чтобы было понятно,
    // почему меняются столбцы. Не озвучивается: меняется слишком часто.
    function narrate() {
      const step = run.step;
      const state = run.latest;
      if (step === 5 || !state || !state.p95) return STEP_TEXT[step] || "";
      const sum = windowHours(state.windows);
      const bad = state.p95.filter((value) => value > limit).length;
      const where = `${bad} ${plural(bad, hourly ? IN_HOURS : IN_SLOTS)}`;
      if (step === 1) {
        return bad
          ? `По Эрлангу — ${sum}, но имитация показывает нарушение в ${where}.`
          : `По Эрлангу — ${sum}, норматив выполнен.`;
      }
      if (step === 2) {
        return bad
          ? `Норматив нарушен в ${where} из ${labels.length}: ` +
            `добавляю сотрудника в худший ${hourly ? "час" : "интервал"}.`
          : `Норматив выполнен во всех ${hourly ? "часах" : "интервалах"}: ${sum}.`;
      }
      if (step === 3) {
        return `Норматив выполнен, ${sum}. Снимаю смены, ` +
               "без которых он сохраняется.";
      }
      return `Проверяю ${sum} на второй, независимой выборке клиентов.`;
    }

    // Окно-часы: целые без «,0», дробные -- до четверти часа
    function hoursText(total) {
      return Number.isInteger(total) ? String(total)
        : total.toLocaleString("ru-RU", { maximumFractionDigits: 2 });
    }

    // «24 окно-часа», «24,5 окно-часа»: сумма окон по интервалам в часах
    function windowHours(windows) {
      const total = windows.reduce((a, b) => a + b, 0) * slot / 60;
      const forms = Number.isInteger(total) ? plural(total, HOUR_FORMS) : HOUR_FORMS[1];
      return `${hoursText(total)} ${forms}`;
    }

    function setStep(step) {
      run.step = step;
      run.visited.add(step);
      for (const item of ui.steps) {
        const number = Number(item.dataset.step);
        let state = "pending";
        if (number === step) {
          state = "active";
        } else if (number < step) {
          // Шаг пропущен, если подбор через него перескочил: например,
          // норматив недостижим, и снимать смены нечего.
          state = run.visited.has(number) ? "done" : "skipped";
        }
        item.dataset.state = state;
      }
      ui.status.textContent = narrate();
      ui.announce.textContent = STEP_TEXT[step] || "";
      // Расписание найдено и сохраняется: отмена оставила бы сценарий
      // в списке, хотя окно закрылось бы, поэтому её больше нет.
      ui.cancel.disabled = step === 5;
    }

    function draw(windows, p95) {
      // Масштаб -- чуть выше самого высокого столбца, но не выше числа
      // окон в помещении: тогда верх графика означает «открыты все окна».
      const top = Math.max(...was, ...windows, 1);
      const scale = Math.max(top, Math.min(room, top + 2));
      if (scale === room) {
        ui.chart.dataset.room = `в помещении ${room} ${plural(room)}`;
      } else {
        delete ui.chart.dataset.room;
      }
      windows.forEach((count, index) => {
        const column = columns[index];
        column.bar.style.transform = `scaleY(${count / scale})`;
        column.was.style.transform =
          `translateY(${(1 - was[index] / scale) * 100}%)`;
        column.count.textContent = String(count);
        let title = `${labels[index]}: ${count} ${plural(count)}`;
        if (p95) {
          column.bar.dataset.state = p95[index] <= limit ? "ok" : "bad";
          title += `, 95 % ждут не дольше ${minutes(p95[index])}`;
        } else {
          delete column.bar.dataset.state;
        }
        column.root.title = title;
      });
      ui.hours.textContent = hoursText(windows.reduce((a, b) => a + b, 0) * slot / 60);
      if (p95) {
        const worst = Math.max(...p95);
        ui.worst.textContent = minutes(worst);
        ui.worst.className = worst <= limit ? "good" : "bad";
      }
    }

    function finish(url) {
      run.state = "done";
      clearInterval(run.timer);
      tick();
      for (const item of ui.steps) item.dataset.state = "done";
      dialog.dataset.state = "done";
      ui.title.textContent = "Расписание подобрано";
      ui.status.textContent = "Готово, открываю результат…";
      ui.announce.textContent = "Расписание подобрано, открываю результат.";
      ui.cancel.disabled = true;
      // Короткая пауза, чтобы было видно итоговый график.
      setTimeout(() => window.location.assign(url),
                 reduceMotion.matches ? 0 : 600);
    }

    // kind: "plain" -- предложить обычную отправку формы,
    // "reload" -- обновить страницу, "list" -- открыть список сценариев;
    // без kind -- только «Закрыть».
    function fail(message, kind) {
      if (!run) return;
      run.state = "error";
      clearInterval(run.timer);
      cancelAnimationFrame(run.frame);
      dialog.dataset.state = "error";
      for (const item of ui.steps) {
        if (item.dataset.state === "active") item.dataset.state = "pending";
      }
      ui.title.textContent = "Подбор не выполнен";
      ui.status.textContent = message;
      ui.announce.textContent = message;
      ui.cancel.textContent = "Закрыть";
      ui.cancel.disabled = false;
      if (kind === "plain") {
        extraButton("Подобрать без индикатора", () => {
          stop();
          dialog.close();
          delete form.dataset.plan;
          form.requestSubmit();
        });
      } else if (kind === "reload") {
        extraButton("Обновить страницу", () => window.location.reload());
      } else if (kind === "list") {
        extraButton("Открыть список сценариев",
                    () => window.location.assign(dialog.dataset.listUrl));
      }
      // На шаге 5 кнопка была отключена и фокус с неё ушёл -- возвращаем,
      // чтобы окно можно было закрыть с клавиатуры
      if (!kind) ui.cancel.focus();
    }

    async function failByStatus(response) {
      if (response.status === 429) {
        // Число запросов в минуту задаёт сервер (OPTIMIZE_LIMIT в app.py),
        // поэтому здесь его не повторяем.
        fail("Слишком много запросов на подбор. Подождите минуту " +
             "и попробуйте снова.");
      } else if (response.status === 400) {
        fail("Страница устарела. Обновите её и запустите подбор ещё раз.",
             "reload");
      } else if (response.status === 409) {
        fail(await response.text());
      } else {
        fail(NETWORK_ERROR, "plain");
      }
    }

    function extraButton(text, onClick) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn--primary";
      button.dataset.extra = "";
      button.textContent = text;
      button.addEventListener("click", onClick);
      ui.actions.append(button);
      button.focus();
    }
  }

  function buildChart(chart, ticks) {
    return ticks.map((tick) => {
      const root = document.createElement("div");
      root.className = "plan__col";
      root.innerHTML =
        '<div class="plan__track"><div class="plan__bar"></div>' +
        '<div class="plan__was"></div></div>' +
        '<span class="plan__n"></span><span class="plan__h"></span>';
      root.querySelector(".plan__h").textContent = tick;
      chart.append(root);
      return {
        root,
        bar: root.querySelector(".plan__bar"),
        was: root.querySelector(".plan__was"),
        count: root.querySelector(".plan__n"),
      };
    });
  }

  function format(value) {
    return decimal.format(value);
  }

  // Перегрузка -- в часах или сутках (longWait из erlang.js)
  function minutes(value) {
    return longWait(value) ?? `${format(value)}\u00a0мин`;
  }

  // Формы слова для 1, 2 и 5: 1 окно, 2 окна, 5 окон, 11 окон, 21 окно
  function plural(n, [one, few, many] = WINDOW_FORMS) {
    const last = n % 10;
    const lastTwo = n % 100;
    if (last === 1 && lastTwo !== 11) return one;
    if (last >= 2 && last <= 4 && (lastTwo < 12 || lastTwo > 14)) return few;
    return many;
  }

  for (const form of document.querySelectorAll("form[data-plan]")) {
    setup(form);
  }
})();
