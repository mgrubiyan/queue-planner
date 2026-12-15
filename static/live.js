// «Живой день»: анимация одного смоделированного рабочего дня.
//
// Сервер присылает клиентов дня (/scenarios/<id>/day.json): приход, начало
// обслуживания, уход и номер окна, в минутах от открытия. Здесь ничего не
// моделируется -- только проигрывается готовый день. У подобранного
// расписания залов два: исходное и подобранное расписание на одних и тех же
// клиентах (метод общих случайных чисел), поэтому разница на экране вызвана
// только расписанием.
//
// Клиенты обслуживаются по очереди (FIFO), поэтому в массиве они идут
// по порядку и прихода, и начала обслуживания: очередь в момент t --
// непрерывный отрезок массива, его границы находятся двоичным поиском.

(() => {
  const SPEEDS = [5, 12, 30];   // минут модели за секунду
  const DEFAULT_SPEED = 12;     // день 9:00-17:00 -- за 40 с
  const LEAVE_SECONDS = 0.35;   // сколько уходит обслуженный клиент
  const MAX_DT = 0.1;           // после неактивной вкладки -- без скачка
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const darkScheme = window.matchMedia("(prefers-color-scheme: dark)");

  // Первый индекс, где key(i) > value (массив упорядочен по key)
  function upperBound(length, key, value) {
    let lo = 0;
    let hi = length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (key(mid) <= value) lo = mid + 1; else hi = mid;
    }
    return lo;
  }

  function clock(minutes) {
    const m = Math.floor(minutes) % (24 * 60);
    return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
  }

  function plural(n, forms) {
    const tens = n % 100;
    const ones = n % 10;
    if (ones === 1 && tens !== 11) return forms[0];
    if (ones >= 2 && ones <= 4 && (tens < 12 || tens > 14)) return forms[1];
    return forms[2];
  }

  // Цвета темы для холста. В переменной лежит текст «light-dark(a, b)»,
  // холст его не поймёт: готовый цвет браузер вычисляет на пробном
  // элементе (с учётом выбранной темы).
  function readColors() {
    const probe = document.createElement("i");
    probe.hidden = true;
    document.body.append(probe);
    const v = (name) => {
      probe.style.color = `var(${name})`;
      return getComputedStyle(probe).color;
    };
    const colors = {
      text: v("--text"), muted: v("--muted"), line: v("--line"),
      lineSoft: v("--line-soft"), surface: v("--surface"),
      ok: v("--ok-fill"), okSoft: v("--ok-soft"), okLine: v("--ok-line"),
      bad: v("--bad-fill"), track: v("--track"),
      font: getComputedStyle(document.body).fontFamily,
    };
    probe.remove();
    return colors;
  }

  // Один зал: данные дня, заранее посчитанные ряды и рисование
  class Hall {
    constructor(data, day, root) {
      this.title = data.title;
      this.windows = data.windows;
      this.customers = data.customers;
      this.day = day;
      const n = this.customers.length;
      this.x = new Float32Array(n).fill(NaN);
      this.y = new Float32Array(n).fill(NaN);
      // Когда клиент стал «ждущим дольше норматива» -- для счётчика
      this.lateAt = this.customers
        .filter(([arrived, start]) => start - arrived > day.limit)
        .map(([arrived]) => arrived + day.limit);
      this.ends = this.customers.map((c) => c[2]).sort((a, b) => a - b);
      this.element = root;
      this.canvas = root.querySelector("canvas");
      this.stats = root.querySelector("[data-role=stats]");
      root.querySelector("[data-role=title]").textContent = this.title;
    }

    // Длина очереди по минутам (для полоски внизу)
    queueByMinute(minutes) {
      const diff = new Float32Array(minutes + 2);
      for (const [arrived, start] of this.customers) {
        if (start > arrived) {
          diff[Math.min(Math.ceil(arrived), minutes + 1)] += 1;
          diff[Math.min(Math.ceil(start), minutes + 1)] -= 1;
        }
      }
      const queue = new Float32Array(minutes + 1);
      let level = 0;
      for (let m = 0; m <= minutes; m++) {
        level += diff[m];
        queue[m] = level;
      }
      return queue;
    }

    openAt(t) {
      // После закрытия окна последнего интервала дослуживают очередь;
      // когда она разошлась, окна закрыты (окно с клиентом draw рисует
      // пунктиром: дослуживает своего)
      if (t >= this.day.length) {
        const c = this.customers;
        const waiting = upperBound(c.length, (i) => c[i][0], t) -
          upperBound(c.length, (i) => c[i][1], t);
        if (waiting === 0) return 0;
      }
      const k = Math.min(Math.floor(t / this.day.slot),
                         this.windows.length - 1);
      return this.windows[Math.max(k, 0)];
    }

    // Зал -- колонка не шире 560 px по центру: окна сверху, под ними
    // очередь; полоска очереди за день -- на всю ширину. Высота -- под
    // самую длинную очередь этого дня в обоих залах (от 2 до 10 рядов).
    // Возвращает высоту в CSS-пикселях.
    layout(width) {
      const pad = 14;
      const room = Math.max(this.day.room, Math.max(...this.windows), 1);
      const gap = room > 12 ? 3 : 8;
      const inner = Math.min(width - 2 * pad, 560);
      const boxW = Math.max(8, Math.min(64, (inner - (room - 1) * gap) / room));
      const boxH = Math.min(38, Math.max(18, boxW * 0.65));
      const rowW = room * boxW + (room - 1) * gap;
      const left = (width - Math.max(rowW, inner)) / 2;
      const stripH = 46;
      const step = 13;
      const queueTop = 14 + boxH + 26;
      const cols = Math.max(1, Math.floor(Math.max(rowW, inner) / step));
      const rows = Math.min(10, Math.max(2,
        Math.ceil(this.day.maxQueue / cols)));
      const height = queueTop + (rows - 1) * step + 30 + stripH;
      this.geo = { width, height, pad, room, gap, boxW, boxH, stripH, step,
                   queueTop, cols, rows, boxTop: 14, left,
                   rowLeft: (width - rowW) / 2 };
      return height;
    }

    windowCenter(i) {
      const g = this.geo;
      return [g.rowLeft + i * (g.boxW + g.gap) + g.boxW / 2,
              g.boxTop + g.boxH / 2];
    }

    // Место k в очереди: змейка от окон вниз, голова -- слева сверху
    queueSpot(k) {
      const g = this.geo;
      const row = Math.floor(k / g.cols);
      const col = k % g.cols;
      const right = g.left + g.cols * g.step;
      const x = row % 2 === 0
        ? g.left + col * g.step + g.step / 2
        : right - col * g.step - g.step / 2;
      return [x, g.queueTop + row * g.step];
    }

    // Состояние в момент t: кто стоит, кто у окна, кто уходит
    state(t, leaveMinutes) {
      const c = this.customers;
      const started = upperBound(c.length, (i) => c[i][1], t);
      const arrived = upperBound(c.length, (i) => c[i][0], t);
      const serving = [];
      const leaving = [];
      // Обслуживаемые и уходящие -- среди недавно начавших
      for (let i = started - 1; i >= 0 && i >= started - 800; i--) {
        const end = c[i][2];
        if (end > t) serving.push(i);
        else if (t - end < leaveMinutes) leaving.push(i);
      }
      return {
        started, arrived, serving, leaving,
        queue: arrived - started,
        late: upperBound(this.lateAt.length, (i) => this.lateAt[i], t),
        served: upperBound(this.ends.length, (i) => this.ends[i], t),
      };
    }

    draw(t, s, colors, dpr, snap, smoothing) {
      const ctx = this.canvas.getContext("2d");
      const g = this.geo;
      const c = this.customers;
      const limit = this.day.limit;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, g.width, g.height);

      // Окна: открытые, закрытые и закрывающиеся (дослуживают клиента).
      // После закрытия очередь дослуживают окна последнего интервала.
      const open = this.openAt(t);
      const busy = new Set(s.serving.map((i) => c[i][3]));
      for (let w = 0; w < g.room; w++) {
        const x = g.rowLeft + w * (g.boxW + g.gap);
        const isOpen = w < open;
        const closing = !isOpen && busy.has(w);
        ctx.beginPath();
        // roundRect нет в Safari до 16 и Firefox до 112
        if (ctx.roundRect) ctx.roundRect(x, g.boxTop, g.boxW, g.boxH, 6);
        else ctx.rect(x, g.boxTop, g.boxW, g.boxH);
        ctx.fillStyle = isOpen || closing ? colors.okSoft : colors.lineSoft;
        ctx.fill();
        ctx.setLineDash(closing ? [4, 3] : []);
        ctx.lineWidth = isOpen ? 1.5 : 1;
        ctx.strokeStyle = isOpen ? colors.okLine : colors.line;
        ctx.stroke();
        ctx.setLineDash([]);
      }

      const move = (i, tx, ty) => {
        if (snap || Number.isNaN(this.x[i])) {
          this.x[i] = tx;
          this.y[i] = ty;
        } else {
          this.x[i] += (tx - this.x[i]) * smoothing;
          this.y[i] += (ty - this.y[i]) * smoothing;
        }
      };
      const dot = (i, color, alpha = 1, radius = 4.5) => {
        ctx.globalAlpha = alpha;
        ctx.beginPath();
        ctx.arc(this.x[i], this.y[i], radius, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.globalAlpha = 1;
      };

      // Уходящие: вверх из окна и тают
      for (const i of s.leaving) {
        const [wx, wy] = this.windowCenter(c[i][3]);
        const gone = (t - c[i][2]) / s.leaveMinutes;
        this.x[i] = wx;
        // «Меньше движения»: уходящий только тает, не уплывает вверх
        this.y[i] = reduceMotion.matches ? wy : wy - gone * (g.boxH / 2 + 10);
        const late = c[i][1] - c[i][0] > limit;
        dot(i, late ? colors.bad : colors.ok, 1 - gone);
      }

      // У окна: точка и дуга -- сколько обслуживания прошло
      for (const i of s.serving) {
        const [wx, wy] = this.windowCenter(c[i][3]);
        move(i, wx, wy);
        const late = c[i][1] - c[i][0] > limit;
        dot(i, late ? colors.bad : colors.ok);
        const done = (t - c[i][1]) / (c[i][2] - c[i][1]);
        ctx.beginPath();
        ctx.arc(wx, wy, 9, -Math.PI / 2, -Math.PI / 2 + done * Math.PI * 2);
        ctx.strokeStyle = colors.muted;
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }

      // Очередь. Новый клиент проявляется на своём месте, дальше
      // очередь продвигается плавно; не поместившиеся -- числом
      const capacity = g.cols * g.rows;
      const shown = Math.min(s.queue, capacity);
      for (let k = 0; k < shown; k++) {
        const i = s.started + k;
        const [qx, qy] = this.queueSpot(k);
        if (Number.isNaN(this.x[i]) && !snap) {
          this.x[i] = qx;
          this.y[i] = qy + 10;
        }
        move(i, qx, qy);
        const late = t - c[i][0] > limit;
        const appear = Math.min(1, (t - c[i][0]) / s.leaveMinutes);
        dot(i, late ? colors.bad : colors.ok,
            (late ? 1 : 0.7) * (snap ? 1 : appear));
      }
      ctx.font = `600 12px ${colors.font}`;
      if (s.queue > shown) {
        ctx.fillStyle = colors.text;
        ctx.textAlign = "right";
        ctx.fillText(`+${s.queue - shown}`, g.left + g.cols * g.step,
                     g.queueTop + g.rows * g.step + 2);
      }
      // Позже пришедшие в следующий раз начнут со входа
      for (let i = s.started + shown; i < s.arrived; i++) this.x[i] = NaN;

      this.drawStrip(ctx, t, colors);
    }

    // Полоска: длина очереди за день до момента t, масштаб общий у залов
    drawStrip(ctx, t, colors) {
      const g = this.geo;
      const top = g.height - g.stripH;
      const bottom = g.height - 16;
      const left = g.pad;
      const right = g.width - g.pad;
      const span = this.day.end;
      const xAt = (m) => left + (right - left) * (m / span);
      const yAt = (q) => bottom - (bottom - top) * (q / this.day.maxQueue);

      ctx.fillStyle = colors.track;
      ctx.fillRect(left, bottom, right - left, 1);
      // Закрытие -- пунктир
      ctx.strokeStyle = colors.muted;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(xAt(this.day.length), top);
      ctx.lineTo(xAt(this.day.length), bottom);
      ctx.stroke();
      ctx.setLineDash([]);

      const now = Math.min(Math.floor(t), this.queue.length - 1);
      ctx.beginPath();
      ctx.moveTo(xAt(0), bottom);
      for (let m = 0; m <= now; m++) ctx.lineTo(xAt(m), yAt(this.queue[m]));
      ctx.lineTo(xAt(now), bottom);
      ctx.closePath();
      ctx.globalAlpha = 0.35;
      ctx.fillStyle = colors.ok;
      ctx.fill();
      ctx.globalAlpha = 1;

      // Подписи часов
      ctx.fillStyle = colors.muted;
      ctx.font = `11px ${colors.font}`;
      ctx.textAlign = "center";
      const first = Math.ceil(this.day.start / 60) * 60 - this.day.start;
      const every = span > 14 * 60 ? 120 : 60;
      for (let m = first; m <= this.day.length; m += every) {
        ctx.fillText(clock(this.day.start + m).replace(/:00$/, ""),
                     xAt(m), g.height - 3);
      }
      ctx.textAlign = "left";
      ctx.fillText("очередь", left, top - 4);
    }
  }

  function setup(section) {
    const url = section.dataset.dayUrl;
    const hallsBox = section.querySelector("[data-role=halls]");
    const template = section.querySelector("[data-role=hall-template]");
    const play = section.querySelector("[data-role=play]");
    const seek = section.querySelector("[data-role=seek]");
    const clockLabel = section.querySelector("[data-role=clock]");
    const speedSelect = section.querySelector("[data-role=speed]");
    const nextDay = section.querySelector("[data-role=next-day]");
    const note = section.querySelector("[data-role=note]");

    let day = null;
    let halls = [];
    let t = 0;
    let playing = false;
    let speed = DEFAULT_SPEED;
    let last = null;
    let snap = true;
    let colors = readColors();
    let dpr = 1;
    let started = false;
    let trial = null;  // окна с ползунков «По часам» или null
    let loads = 0;     // номер последней загрузки дня
    let raf = 0;
    let width = 0;
    let autoPaused = false;  // паузу поставила прокрутка, а не человек

    function resize() {
      width = hallsBox.clientWidth;
      dpr = window.devicePixelRatio || 1;
      // У обоих залов одна высота -- по большему
      const heights = halls.map((hall) => hall.layout(hall.canvas.clientWidth));
      const height = Math.max(...heights);
      for (const hall of halls) {
        hall.geo.height = height;
        hall.canvas.style.height = `${height}px`;
        hall.canvas.width = Math.round(hall.geo.width * dpr);
        hall.canvas.height = Math.round(height * dpr);
      }
      snap = true;
      render();
    }

    // dt -- секунды с прошлого кадра: точки догоняют цель с одной
    // скоростью и на 60, и на 120 Гц
    function render(dt = 1 / 60) {
      if (!day) return;
      const leaveMinutes = LEAVE_SECONDS * speed;
      const jump = snap || reduceMotion.matches;
      const smoothing = jump ? 1 : 1 - Math.pow(0.78, dt * 60);
      for (const hall of halls) {
        // После перемотки точки встают на места заново, а не летят
        // с позиций другого момента дня
        if (snap) {
          hall.x.fill(NaN);
          hall.y.fill(NaN);
        }
        const s = hall.state(t, leaveMinutes);
        s.leaveMinutes = leaveMinutes;
        hall.draw(t, s, colors, dpr, jump, smoothing);
        // В innerHTML -- только числа; название зала -- через textContent
        const open = hall.openAt(t);
        const html =
          `<span>открыто окон <b class="live__n-open">${open}</b></span>` +
          `<span>в очереди <b class="live__n-queue">${s.queue}</b></span>` +
          `<span class="${s.late ? "is-bad" : ""}">ждали дольше ` +
          `${day.limitText}&nbsp;мин <b class="live__n-count">${s.late}</b>` +
          `</span><span>обслужено <b class="live__n-count">${s.served}</b>` +
          "</span>";
        if (html !== hall.statsHtml) {
          hall.stats.innerHTML = html;
          hall.statsHtml = html;
        }
      }
      snap = false;
      const time = clock(day.start + t);
      const after = t > day.length ? "после закрытия" : "";
      seek.value = String(Math.round(t));
      // Часы меняются раз в несколько кадров: текст -- только при изменении
      if (clockLabel.textContent !== time || clockLabel.dataset.after !== after) {
        clockLabel.textContent = time;
        clockLabel.dataset.after = after;
        seek.setAttribute("aria-valuetext", after ? `${time}, ${after}` : time);
      }
    }

    function frame(now) {
      if (!playing) return;
      if (!hallsBox.clientWidth) {  // раздел свернули -- пауза
        stop();
        return;
      }
      const dt = last === null ? 0 : Math.min((now - last) / 1000, MAX_DT);
      last = now;
      t = Math.min(t + dt * speed, day.end);
      render(dt);
      if (t >= day.end) {
        stop();
        play.textContent = "↺ Сначала";
        return;
      }
      raf = requestAnimationFrame(frame);
    }

    function start() {
      autoPaused = false;
      if (!day || playing) return;
      if (t >= day.end) {
        t = 0;
        snap = true;
      }
      playing = true;
      last = null;
      play.textContent = "❚❚ Пауза";
      raf = requestAnimationFrame(frame);
    }

    function stop() {
      playing = false;
      cancelAnimationFrame(raf);
      play.textContent = "▶ Пуск";
    }

    // true -- день показан, false -- ошибка, null -- пока грузился, начали
    // другую загрузку (её ответ и покажется, этот отброшен)
    async function load(number) {
      const id = ++loads;
      nextDay.disabled = true;
      try {
        const windows = trial ? `&windows=${trial.join(",")}` : "";
        const response = await fetch(`${url}?day=${number}${windows}`);
        if (!response.ok) throw new Error(response.status);
        const data = await response.json();
        if (id !== loads) return null;
        // Всё собирается в локальных переменных и подменяется в конце:
        // при ошибке остаётся прежний день целиком
        const length = data.halls[0].windows.length * data.slot;
        const end = Math.max(length, ...data.halls.map((h) =>
          h.customers.reduce((m, c) => Math.max(m, c[2]), 0)));
        const next = {
          ...data, length, end: Math.ceil(end),
          limitText: String(data.limit).replace(".", ","),
        };
        const elements = data.halls.map(
          () => template.content.firstElementChild.cloneNode(true));
        const nextHalls = data.halls.map(
          (h, k) => new Hall(h, next, elements[k]));
        for (const hall of nextHalls) {
          hall.queue = hall.queueByMinute(next.end);
        }
        next.maxQueue = Math.max(1, ...nextHalls.map((h) =>
          h.queue.reduce((m, q) => Math.max(m, q), 0)));
        // Каждому числу -- место под самое длинное значение дня: строка
        // не переносится заново, когда 9 сменяется на 10, и график под
        // ней не прыгает
        const digits = (n) => `${String(n).length}ch`;
        hallsBox.style.setProperty("--live-open", digits(Math.max(
          data.room, ...data.halls.flatMap((h) => h.windows))));
        hallsBox.style.setProperty("--live-queue", digits(next.maxQueue));
        hallsBox.style.setProperty("--live-count", digits(Math.max(
          ...data.halls.map((h) => h.customers.length))));
        day = next;
        halls = nextHalls;
        hallsBox.replaceChildren(...elements);
        // Другой день или вариант -- залы проявляются, а не подменяются
        for (const element of elements) {
          element.animate({ opacity: [0, 1] },
                          { duration: 200, easing: "cubic-bezier(0.23, 1, 0.32, 1)" });
        }
        seek.max = String(day.end);
        t = 0;
        note.textContent = `День ${day.day + 1} из ${day.days}. ` +
          `Показатели страницы посчитаны по всем ${day.days} ` +
          `${plural(day.days, ["дню", "дням", "дням"])}.`;
        section.hidden = false;
        resize();
        return true;
      } catch (error) {
        if (id !== loads) return null;
        // Без загруженного дня блок ещё скрыт: показать хотя бы ошибку
        // (первая загрузка молчит -- её никто не просил)
        if (day || trial) {
          note.textContent = "Не удалось загрузить день. " +
                             "Попробуйте ещё раз.";
          section.hidden = false;
        }
        return false;
      } finally {
        if (id === loads) nextDay.disabled = false;
      }
    }

    play.addEventListener("click", () => (playing ? stop() : start()));
    seek.addEventListener("input", () => {
      t = Number(seek.value);
      snap = true;
      if (!playing) {
        play.textContent = t >= day.end ? "↺ Сначала" : "▶ Пуск";
        render();
      }
    });
    speedSelect.addEventListener("change", () => {
      speed = Number(speedSelect.value);
    });
    nextDay.addEventListener("click", async () => {
      const wasPlaying = playing;
      stop();
      const ok = await load((day.day + 1) % day.days);
      if (ok !== null && wasPlaying) start();
    });
    // Ушёл с экрана -- пауза, вернулся -- дальше. Ручную паузу и
    // свёрнутый раздел (там пауза из frame) не трогает.
    new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) {
        if (playing && hallsBox.clientWidth) {
          stop();
          autoPaused = true;
        }
      } else if (autoPaused) {
        start();
      }
    }).observe(hallsBox);
    // Высота блока меняется и от переноса строки счётчиков; заново
    // раскладывать зал нужно только при другой ширине
    new ResizeObserver(() => {
      // 0 -- раздел свёрнут: раскладка подождёт, пока его откроют
      if (hallsBox.clientWidth && hallsBox.clientWidth !== width) resize();
    }).observe(hallsBox);
    const recolor = () => {
      colors = readColors();
      render();
    };
    darkScheme.addEventListener("change", recolor);
    document.addEventListener("theme:change", recolor);

    // Запуск, когда блок показался на экране (кроме «меньше движения»)
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting) && !started) {
        started = true;
        observer.disconnect();
        if (!reduceMotion.matches) start();
      }
    }, { threshold: 0.4 });

    // Расписание с ползунков (static/sandbox.js): залы «Сейчас» и «Ваш
    // вариант» на тех же клиентах; windows: null -- обычный показ
    const leadDefault = section.querySelector("[data-role=lead-default]");
    const leadTrial = section.querySelector("[data-role=lead-trial]");
    document.addEventListener("live:trial", async (event) => {
      const previous = trial;
      const wasPlaying = playing;
      trial = event.detail.windows;
      stop();
      const ok = await load(day ? day.day : 0);
      if (ok === null) return;  // уже грузится более новый вариант
      if (!ok) {
        trial = previous;
        if (wasPlaying) start();
        return;
      }
      leadDefault.hidden = Boolean(trial);
      leadTrial.hidden = !trial;
      started = true;
      observer.disconnect();
      // Раздел «Почему так» мог быть свёрнут (fold.js)
      section.dispatchEvent(new Event("fold:open", { bubbles: true }));
      section.scrollIntoView({
        behavior: reduceMotion.matches ? "auto" : "smooth", block: "start",
      });
      if (!reduceMotion.matches) start();
    });

    for (const value of SPEEDS) {
      const option = new Option(`${value} мин/с`, String(value));
      option.selected = value === DEFAULT_SPEED;
      speedSelect.append(option);
    }
    load(0).then((ok) => {
      if (ok) observer.observe(section);
    });
  }

  document.querySelectorAll("[data-day-url]").forEach(setup);
})();
