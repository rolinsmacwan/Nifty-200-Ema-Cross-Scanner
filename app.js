const scan = document.querySelector('#scan');
const status = document.querySelector('#status');
const rows = document.querySelector('#rows');
const error = document.querySelector('#error');
const totp = document.querySelector('#totp');
const apiKey = document.querySelector('#api-key');
const clientCode = document.querySelector('#client-code');
const mpin = document.querySelector('#mpin');
const filter = document.querySelector('#filter');
const refresh = document.querySelector('#refresh');
const alerts = document.querySelector('#alerts');
const value = number => `Rs. ${Number(number).toLocaleString('en-IN', {minimumFractionDigits: 2})}`;
let lastResults = [];
let refreshTimer;
let seenSignals = new Map();
let firstScan = true;

function displayRows() {
  const selected = filter.value;
  const visible = selected === 'all' ? lastResults : lastResults.filter(row => row.signal === selected);
  rows.innerHTML = visible.length ? visible.map(row => `<tr class="${row.signal === 'No new cross' ? '' : 'cross'}"><td>${row.symbol}</td><td>${value(row.price)}</td><td>${value(row.ema9)}</td><td>${value(row.ema26)}</td><td>${row.candle}</td><td>${row.signal}</td></tr>`).join('') : '<tr><td colspan="6">No matching signals.</td></tr>';
}

function notifyNewCrosses(results) {
  const current = results.filter(row => row.signal !== 'No new cross');
  const newCrosses = current.filter(row => seenSignals.get(row.symbol) !== row.signal);
  current.forEach(row => seenSignals.set(row.symbol, row.signal));
  if (!firstScan && newCrosses.length && 'Notification' in window && Notification.permission === 'granted') {
    new Notification('Nifty 200 EMA crossover', {body: newCrosses.map(row => `${row.symbol}: ${row.signal}`).join('\n')});
  }
  firstScan = false;
}

async function runScan() {
  scan.disabled = true; error.textContent = '';
  status.textContent = 'Scanning 200 stocks - please wait...';
  rows.innerHTML = '<tr><td colspan="6">Loading Angel One data...</td></tr>';
  try {
    const response = await fetch('/api/scan', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({api_key: apiKey.value, client_code: clientCode.value, mpin: mpin.value, totp: totp.value})});
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || 'Scan failed');
    lastResults = payload.results;
    notifyNewCrosses(lastResults);
    displayRows();
    status.textContent = `${payload.scanned} stocks scanned at ${new Date(payload.updated).toLocaleTimeString()}.`;
    if (payload.errors.length) error.textContent = `${payload.errors.length} sample issue(s): ${payload.errors.join(' | ')}`;
  } catch (err) { rows.innerHTML = '<tr><td colspan="6">No results.</td></tr>'; error.textContent = err.message; status.textContent = ''; }
  finally { scan.disabled = false; }
}

scan.addEventListener('click', runScan);
filter.addEventListener('change', displayRows);
alerts.addEventListener('click', async () => {
  if (!('Notification' in window)) { error.textContent = 'Browser alerts are not supported by this browser.'; return; }
  const permission = await Notification.requestPermission();
  alerts.textContent = permission === 'granted' ? 'Alerts enabled' : 'Alerts blocked';
});
refresh.addEventListener('change', () => {
  clearInterval(refreshTimer);
  const minutes = Number(refresh.value);
  if (minutes) {
    refreshTimer = setInterval(runScan, minutes * 60 * 1000);
    status.textContent = `Auto-refresh is on every ${minutes} minutes.`;
  }
});
