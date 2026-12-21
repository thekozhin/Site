(async () => {
  const status = document.getElementById('dashboardChartStatus');
  if (typeof Chart === 'undefined') {
    status.textContent = 'Не удалось загрузить график.';
    document.querySelector('.dash-plot').hidden = true;
    return;
  }
  const data = JSON.parse(document.getElementById('dashboardChartData').textContent);
  await document.fonts?.ready;
  const series = [
    { key: 'opened', color: '#d66515', output: document.getElementById('dashOpened') },
    { key: 'closed', color: '#00968a', output: document.getElementById('dashClosed') },
    { key: 'repair', color: '#7859da', output: document.getElementById('dashRepair') }
  ];
  const canvas = document.getElementById('dashboardChart');
  const interval = document.getElementById('dashInterval');
  const last = data.labels.length;
  // Значение интервала рисуем у его правой границы.
  let selected = last;
  function dataset({ key, color }, mini = false) {
    const values = data[key];
    return {
      data: mini ? values : [null, ...values], borderColor: color, backgroundColor: color,
      cubicInterpolationMode: 'monotone', spanGaps: false, borderWidth: mini ? 2 : 3,
      pointRadius: mini ? 0 : [0, ...values.map((v, i) =>
        v != null && values[i - 1] == null && values[i + 1] == null ? 3 : 0)]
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
    afterDatasetsDraw(chart) {
      const { ctx, scales, chartArea } = chart;
      const x = scales.x.getPixelForValue(selected);
      ctx.save();
      ctx.strokeStyle = '#8394ad';
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(x, chartArea.top);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      series.forEach(({ color }, index) => {
        const point = chart.getDatasetMeta(index).data[selected];
        if (point.skip) return;
        ctx.beginPath();
        ctx.arc(x, point.y, 5, 0, Math.PI * 2);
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
    data: { labels: data.ticks, datasets: series.map(item => dataset(item)) },
    options: {
      ...common,
      scales: {
        y: { beginAtZero: true, suggestedMax: 1, ticks: { precision: 0 }, grid: { color: '#e5ebf2' } },
        x: {
          grid: { display: false },
          ticks: { autoSkip: false, maxRotation: 0, callback(value) {
            const stride = { day: 3, week: 6, month: 10 }[data.period];
            const narrow = this.chart.width < 520;
            const spacing = narrow ? stride * 2 : stride;
            if (value && value !== last && (value % spacing || last - value < spacing / 2)) return null;
            const [date, time] = data.ticks[value].split(' ');
            if (data.period !== 'day') return [date, time];
            return value === 0 || data.ticks[value - 1].slice(0, 5) !== date ||
              data.ticks[Math.max(0, value - stride * (narrow ? 2 : 1))].slice(0, 5) !== date
              ? [time, date] : time;
          } }
        }
      }
    }
  });
  function select(index) {
    index = Math.max(1, Math.min(last, index));
    if (selected === index) return;
    selected = index;
    interval.textContent = data.labels[index - 1];
    for (const { key, output } of series) output.textContent = data[key][index - 1] ?? '—';
    chart.draw();
  }
  function inspect(event) {
    const rect = canvas.getBoundingClientRect();
    select(chart.scales.x.getValueForPixel((event.clientX - rect.left) * chart.width / rect.width));
  }
  canvas.addEventListener('pointermove', inspect);
  canvas.addEventListener('pointerdown', inspect);
  canvas.addEventListener('pointerleave', event => {
    if (event.pointerType === 'mouse') select(last);
  });
  canvas.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft') select(selected - 1);
    if (event.key === 'ArrowRight') select(selected + 1);
    if (event.key === 'End') select(last);
    if (event.key === 'Home') select(1);
  });
  for (const item of series) {
    new Chart(document.getElementById(item.key + 'Mini'), {
      type: 'line',
      data: { labels: data.labels, datasets: [dataset(item, true)] },
      options: { ...common, scales: { x: { display: false }, y: { display: false, beginAtZero: true } } }
    });
  }
  status.textContent = '';
})();
