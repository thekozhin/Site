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
    { key: 'closed', label: 'Закрыто за интервал', color: '#00968a' },
    { key: 'repair', label: 'Машины в ремонте', color: '#7859da' }
  ];
  function dataset({ key, label, color }, mini = false) {
    return {
      label, data: data[key], borderColor: color, backgroundColor: color,
      cubicInterpolationMode: 'monotone', spanGaps: false,
      borderWidth: mini ? 2 : 3, pointRadius: mini ? 0 : 2, pointHoverRadius: 5
    };
  }
  const common = {
    responsive: true, maintainAspectRatio: false,
    animation: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? false : { duration: 450 },
    font: { family: getComputedStyle(document.body).fontFamily }
  };
  new Chart(document.getElementById('dashboardChart'), {
    type: 'line',
    data: { labels: data.labels, datasets: series.map(item => dataset(item)) },
    options: {
      ...common,
      interaction: { mode: 'index', intersect: false },
      plugins: { legend: { display: false } },
      scales: {
        y: { beginAtZero: true, suggestedMax: 1, ticks: { precision: 0 }, grid: { color: '#e5ebf2' } },
        x: {
          grid: { display: false },
          ticks: { autoSkip: false, maxRotation: 0, callback: function (value) {
            const stride = data.labels.length === 42 ? 6 : data.labels.length === 60 ? 10 : 4;
            return value % (this.width < 460 ? stride * 2 : stride) === 0 ? data.ticks[value] : '';
          } }
        }
      }
    }
  });
  for (const item of series) {
    new Chart(document.getElementById(item.key + 'Mini'), {
      type: 'line',
      data: { labels: data.labels, datasets: [dataset(item, true)] },
      options: {
        ...common, events: [], plugins: { legend: { display: false } },
        scales: { x: { display: false }, y: { display: false, beginAtZero: true } }
      }
    });
  }
  status.textContent = '';
})();
