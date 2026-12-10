// Формула Эрланга C в браузере -- как erlang.py и initial_schedule
// в planner.py, и longWait. Общие для формы (hours.js), ползунков
// (sandbox.js) и подбора (planner.js): подключается раньше них.

// Долгое ожидание (перегрузка) -- в часах или сутках, как макрос
// minutes в _macros.html: от 1000 мин -- «17,8 ч», от 48 ч -- «72 сут».
// Короче -- null: минуты каждый пишет сам (с нормативом или без).
const longWaitFormat = [0, 1].map((d) => new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: d, maximumFractionDigits: d,
}));
function longWait(minutes) {
  if (minutes >= 2880) {
    const days = longWaitFormat[minutes >= 14400 ? 0 : 1];
    return `${days.format(minutes / 1440)}\u00a0сут`;
  }
  if (minutes >= 1000) return `${longWaitFormat[1].format(minutes / 60)}\u00a0ч`;
  return null;
}

// 95-й процентиль ожидания, мин: lam -- клиентов в минуту, s -- среднее
// время обслуживания, c -- окон. Окна не справляются (lam * s >= c) --
// бесконечность: очередь растёт без конца.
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
  const tail = 1 - 0.95;
  if (pWait <= tail) return 0;
  return Math.log(pWait / tail) / (c / s - lam);
}

// Как initial_schedule в planner.py: в каждом интервале наименьшее число
// окон (от 1), при котором 95 % ждут не дольше норматива, но не больше,
// чем мест в зале. arrivals -- клиентов за интервал длиной slot мин.
function erlangSchedule(arrivals, slot, s, limit, maxWindows) {
  return arrivals.map((count) => {
    let w = 1;
    while (w < maxWindows && erlangWait95(count / slot, s, w) > limit) w += 1;
    return w;
  });
}
