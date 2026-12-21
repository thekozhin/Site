function renderDashboardCharts() {
  const status = document.getElementById('dashboardChartStatus');
  if (typeof Chart === 'undefined') {
    status.textContent = 'Не удалось загрузить график.';
    document.querySelector('.dash-plot').hidden = true;
    return;
  }
  const data = JSON.parse(document.getElementById('dashboardChartData').textContent);
  const series = [
    { key: 'opened', color: '#d66515', output: document.getElementById('dashOpened') },
    { key: 'closed', color: '#00968a', output: document.getElementById('dashClosed') },
    { key: 'repair', color: '#7859da', output: document.getElementById('dashRepair') }
  ];
  const canvas = document.getElementById('dashboardChart');
  const interval = document.getElementById('dashInterval');
  const last = data.labels.length - 1;
  const total = data.opened.reduce((sum, value) => sum + value, 0);
  const share = document.getElementById('dashShare');
  const mode = document.querySelector('.dash-mode');
  const initial = data.peak ?? last;
  let selected = initial;
  let onlyOpened = location.hash === '#opened';
  const buttons = mode.querySelectorAll('button');

  function syncMode() {
    buttons.forEach((button, index) => button.setAttribute('aria-pressed', String((index === 1) === onlyOpened)));
    document.querySelectorAll('a.dash-arrow').forEach(link => {
      link.hash = onlyOpened ? 'opened' : '';
    });
    const width = 12 + String(Math.max(...data.opened)).length * 9;
    canvas.parentElement.style.minWidth = onlyOpened ? (width * data.opened.length + 45) + 'px' : '';
  }
  syncMode();

  function dataset({ key, color }, mini = false) {
    const values = data[key];
    if (key === 'opened') {
      return {
        type: 'bar', order: 1, data: values, backgroundColor: mini ? '#f59146' : '#ffbe82',
        borderRadius: mini ? 1 : 5, maxBarThickness: mini ? 5 : 40, barPercentage: 0.82
      };
    }
    return {
      type: 'line', hidden: !mini && onlyOpened, data: values, borderColor: color, backgroundColor: color,
      cubicInterpolationMode: 'monotone', spanGaps: false, borderWidth: mini ? 2 : 3,
      pointRadius: mini ? 0 : values.map((v, i) =>
        v != null && values[i - 1] == null && values[i + 1] == null ? 3 : 0)
    };
  }
  const common = {
    responsive: true, maintainAspectRatio: false, events: [],
    plugins: { legend: { display: false }, tooltip: { enabled: false } },
    animation: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? false : { duration: 450 },
    font: { family: getComputedStyle(document.body).fontFamily }
  };
  const cursor = {
    id: 'intervalCursor',
    beforeDatasetsDraw(chart) {
      const { ctx, chartArea } = chart;
      const bars = chart.getDatasetMeta(0).data;
      const bar = bars[selected];
      const width = Math.min(60, chartArea.width / bars.length);
      ctx.save();
      ctx.fillStyle = '#fff4e7';
      ctx.fillRect(bar.x - width / 2, chartArea.top, width, chartArea.height);
      ctx.restore();
      // Chart.js may share options across bars. Copy before highlighting one.
      bars.forEach((item, i) => {
        item.options = { ...item.options, backgroundColor: i === selected ? '#f58429' : '#ffbe82' };
      });
    },
    afterDatasetsDraw(chart) {
      const { ctx } = chart;
      const bars = chart.getDatasetMeta(0).data;
      ctx.save();
      ctx.font = '600 13px ' + common.font.family;
      ctx.textAlign = 'center';
      ctx.fillStyle = '#ad4700';
      ctx.strokeStyle = 'white';
      ctx.lineWidth = 4;
      bars.forEach((bar, i) => {
        if (!onlyOpened && i !== selected) return;
        ctx.strokeText(data.opened[i], bar.x, bar.y - 9);
        ctx.fillText(data.opened[i], bar.x, bar.y - 9);
      });
      series.forEach(({ color }, index) => {
        if (!index || onlyOpened) return;
        const point = chart.getDatasetMeta(index).data[selected];
        if (point.skip) return;
        ctx.beginPath();
        ctx.arc(point.x, point.y, 5, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.strokeStyle = 'white';
        ctx.lineWidth = 2;
        ctx.stroke();
      });
      ctx.restore();
    }
  };
  const chart = new Chart(canvas, {
    type: 'line', plugins: [cursor],
    data: { labels: data.labels, datasets: series.map(item => dataset(item)) },
    options: {
      ...common,
      // Бар и числовая подпись должны сразу соответствовать одной шкале.
      animation: false,
      layout: { padding: { top: 22 } },
      scales: {
        y: { beginAtZero: true, suggestedMax: 1, ticks: { precision: 0 }, grid: { color: '#e5ebf2' } },
        x: {
          offset: true, grid: { display: false },
          ticks: { autoSkip: false, maxRotation: 0, callback(value) {
            const spacing = data.period === 'day'
              ? Math.max(1, Math.ceil(data.labels.length * 44 / this.chart.width))
              : (data.period === 'week' ? 6 : 10) * (this.chart.width < 520 ? 2 : 1);
            if (value % spacing) return null;
            const [date, time] = data.ticks[value].split(' ');
            if (data.period !== 'day') return [date, time];
            return !value || data.ticks[value - spacing].slice(0, 5) !== date ? [time, date] : time;
          } }
        }
      }
    }
  });
  function readout() {
    interval.textContent = data.labels[selected];
    for (const { key, output } of series) {
      output.textContent = data[key][selected] ?? '—';
      output.parentElement.hidden = onlyOpened && key !== 'opened';
    }
    share.hidden = !onlyOpened;
    share.textContent = total ? 'Доля за период ' +
      (data.opened[selected] / total).toLocaleString('ru-RU', { style: 'percent', maximumFractionDigits: 1 }) : '';
  }
  function select(index) {
    index = Math.max(0, Math.min(last, index));
    if (selected === index) return;
    selected = index;
    readout();
    chart.draw();
  }
  mode.hidden = false;
  buttons.forEach((button, index) => button.addEventListener('click', () => {
    onlyOpened = index === 1;
    syncMode();
    chart.setDatasetVisibility(1, !onlyOpened);
    chart.setDatasetVisibility(2, !onlyOpened);
    readout();
    chart.update('none');
  }));
  readout();
  function inspect(event) {
    const rect = canvas.getBoundingClientRect();
    select(chart.scales.x.getValueForPixel((event.clientX - rect.left) * chart.width / rect.width));
  }
  canvas.addEventListener('pointermove', inspect);
  canvas.addEventListener('pointerdown', inspect);
  canvas.addEventListener('pointerleave', event => {
    if (event.pointerType === 'mouse') select(initial);
  });
  canvas.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft') select(selected - 1);
    if (event.key === 'ArrowRight') select(selected + 1);
    if (event.key === 'End') select(last);
    if (event.key === 'Home') select(0);
  });
  for (const item of series) {
    new Chart(document.getElementById(item.key + 'Mini'), {
      type: 'line',
      data: { labels: data.labels, datasets: [dataset(item, true)] },
      options: { ...common, scales: { x: { display: false }, y: { display: false, beginAtZero: true } } }
    });
  }
  status.textContent = '';
}

(async () => {
  const dashboard = document.querySelector('.fleet-dashboard');
  await document.fonts?.ready;
  renderDashboardCharts();

  let pending;
  async function changeShift(url, link) {
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    dashboard.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(url, { signal: controller.signal, cache: 'no-store' });
      if (!response.ok || response.redirected) throw new Error('Dashboard unavailable');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = page.querySelector('.fleet-dashboard');
      if (!next?.querySelector('#dashboardChartData')) throw new Error('Missing chart');
      if (controller.signal.aborted) return;

      // Keep the graph at the same viewport position even if the header wraps.
      const top = dashboard.querySelector('.dash-chart-row').getBoundingClientRect().top;
      const left = dashboard.querySelector('.dash-scroll').scrollLeft;
      const focused = link && document.activeElement === link;
      const direction = link?.getAttribute('aria-label');
      if (link) history.pushState(null, '', url);
      dashboard.querySelectorAll('canvas').forEach(canvas => window.Chart?.getChart(canvas)?.destroy());
      next.querySelectorAll('script[src]').forEach(script => script.remove());
      dashboard.replaceChildren(...next.childNodes);
      renderDashboardCharts();
      const row = dashboard.querySelector('.dash-chart-row');
      dashboard.querySelector('.dash-scroll').scrollLeft = left;
      window.scrollBy({ top: row.getBoundingClientRect().top - top, behavior: 'instant' });
      if (focused) {
        const arrow = row.querySelector('a[aria-label="' + direction + '"]') || row.querySelector('a');
        arrow?.focus({ preventScroll: true });
      }
    } catch (error) {
      if (!controller.signal.aborted) location.assign(url);
    } finally {
      if (pending === controller) dashboard.removeAttribute('aria-busy');
    }
  }

  dashboard.addEventListener('click', event => {
    const link = event.target.closest('a.dash-arrow');
    if (!link || event.defaultPrevented || event.button !== 0 ||
        event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    changeShift(link.href, link);
  });
  window.addEventListener('popstate', () => changeShift(location.href));
})();
