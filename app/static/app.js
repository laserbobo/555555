"use strict";
const state = { market: "", mode: "live", strategy: "", overview: null, autoMode: true };
const $ = (s) => document.querySelector(s);
const TZ = "Asia/Taipei";

function tw(ts, withYear) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const o = { timeZone: TZ, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false };
  if (withYear) o.year = "numeric";
  return d.toLocaleString("zh-TW", o).replace(/\//g, "/");
}
function num(x, d = 2) {
  if (x === null || x === undefined || Number.isNaN(x)) return "—";
  const a = Math.abs(x);
  const dig = a >= 1000 ? 2 : a >= 1 ? Math.max(d, 2) : 5;
  return x.toLocaleString("en-US", { maximumFractionDigits: dig, minimumFractionDigits: Math.min(dig, 2) });
}
function r(x) { return x === null || x === undefined ? "—" : (x > 0 ? "+" : "") + x.toFixed(2) + "R"; }
function pct(x) { return x === null || x === undefined ? "—" : (x * 100).toFixed(1) + "%"; }
function cls(x) { return x > 0 ? "pos" : x < 0 ? "neg" : "mut"; }
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
async function getJSON(url) { const res = await fetch(url); if (!res.ok) throw new Error(res.status); return res.json(); }

function marketName(k) {
  const m = (state.overview?.markets || []).find((x) => x.key === k);
  return m ? m.name : k;
}
function resultTag(s) {
  if (s.mode === "late") return '<span class="tag late">遲到</span>';
  if (s.status === "OPEN") return '<span class="tag open">進行中</span>';
  if (s.exit_reason === "STOP") return '<span class="tag sl">止損</span>';
  if (s.exit_reason === "TIMEOUT") return '<span class="tag to">到期</span>';
  if (s.best_tp >= 3) return '<span class="tag tp3">TP3</span>';
  if (s.best_tp >= 2) return '<span class="tag tp2">TP2</span>';
  if (s.exit_reason === "BE") return '<span class="tag tp1">TP1・保本</span>';
  if (s.tp1_hit) return '<span class="tag tp1">TP1</span>';
  return '<span class="tag be">' + esc(s.exit_reason || "—") + "</span>";
}

function renderTabs() {
  const tabs = [{ key: "", name: "全部" }].concat(state.overview.markets.map((m) => ({ key: m.key, name: m.name })));
  $("#market-tabs").innerHTML = tabs.map((t) =>
    `<button data-m="${t.key}" class="${t.key === state.market ? "on" : ""}">${esc(t.name)}</button>`).join("");
  $("#market-tabs").querySelectorAll("button").forEach((b) => b.onclick = () => { state.market = b.dataset.m; refresh(); });
}

function stateText(st) {
  if (!st) return "等待第一次掃描";
  return { OK: "正常", WARMUP: "資料累積中", STALE: "資料過期，暫停新訊號", NO_DATA: "所有來源都無法取得", ERROR: "錯誤" }[st.state] || st.state;
}
function renderStrip() {
  const list = state.overview.markets.filter((m) => !state.market || m.key === state.market);
  $("#market-strip").innerHTML = list.map((m) => {
    const st = m.status || {};
    const t = st.ticker || {};
    const ch = t.change_24h_pct;
    return `<div class="mkt" data-m="${m.key}">
      <div class="n">${esc(m.name)}</div>
      <div class="p">${num(t.price)} <span class="${cls(ch)}" style="font-size:13px">${ch === undefined || ch === null ? "" : (ch > 0 ? "+" : "") + ch.toFixed(2) + "%"}</span></div>
      <div class="m">資金費率 ${t.funding_rate === null || t.funding_rate === undefined ? "—" : (t.funding_rate * 100).toFixed(4) + "%"}・OI ${t.open_interest_usd ? "$" + (t.open_interest_usd / 1e6).toFixed(1) + "M" : "—"}</div>
      <div class="m">來源 ${esc(st.source || "—")}・${esc(stateText(st))}</div>
      ${st.state === "NO_DATA" && st.errors ? `<div class="m neg">${st.errors.map(esc).join("<br>")}</div>` : ""}
    </div>`;
  }).join("");
  $("#market-strip").querySelectorAll(".mkt").forEach((d) => d.onclick = () => { state.market = d.dataset.m; refresh(); });
}

function card(k, v, d, c) { return `<div class="card"><div class="k">${k}</div><div class="v ${c || ""}">${v}</div><div class="d">${d || ""}</div></div>`; }

function renderSummary(data) {
  const s = data.summary;
  const ov = state.overview;
  $("#perf-title").textContent = state.mode === "live" ? "實盤績效（上線後即時訊號）" : "歷史回測（參考）";
  $("#perf-hint").textContent = state.mode === "live"
    ? `統計起點：${tw(ov.live_since, true)}。只計入 K 線收盤後 15 分鐘內偵測並發布的訊號；遲到的訊號另外標示，不計入（目前 ${data.late_count} 筆）。`
    : "以目前資料倒推過去的結果，規則與成本相同，但不是即時發布，僅供參考。";
  $("#cards").innerHTML = [
    card("訊號數", s.closed, `贏 ${s.wins}・輸 ${s.losses}・進行中 ${s.open}`),
    card("勝率（碰到 TP1）", pct(s.tp1_rate), "曾經碰到第一目標的比例"),
    card("勝率（最終出場）", pct(s.win_rate), "扣成本後最終仍賺錢的比例"),
    card("TP2／TP3", `${s.tp2} / ${s.tp3}`, "碰到第二、第三目標的筆數"),
    card("平均每筆", r(s.avg_r), `未扣成本 ${r(s.avg_gross_r)}`, cls(s.avg_r)),
    card("合計", r(s.total_r), "扣除手續費、滑價、資金費率", cls(s.total_r)),
    card("最大回撤", r(s.max_drawdown_r), "從高點最多回落", s.max_drawdown_r < 0 ? "neg" : "mut"),
    card("同 K 線先後不明", s.ambiguous, "同一根同時碰到止損與目標，一律算止損"),
  ].join("");
  const w = $("#sample-warn");
  w.hidden = !s.small_sample;
  w.textContent = s.closed === 0 ? "目前還沒有已結束的樣本。" : `樣本只有 ${s.closed} 筆（少於 30 筆），統計結果不穩定，請勿過度解讀。`;
  renderEquity(s.equity);
  renderMonthly(s.monthly);
  renderRecent(data.recent);
}

function renderEquity(pts) {
  const svg = $("#equity");
  if (!pts.length) { svg.innerHTML = '<text x="180" y="95" fill="#8b98a5" font-size="12" text-anchor="middle">尚無資料</text>'; return; }
  const W = 360, H = 180, P = 22;
  const xs = [pts[0].ts - 1].concat(pts.map((p) => p.ts));
  const ys = [0].concat(pts.map((p) => p.r));
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(0, ...ys), y1 = Math.max(0, ...ys);
  const X = (v) => P + (W - 2 * P) * (x1 === x0 ? 0.5 : (v - x0) / (x1 - x0));
  const Y = (v) => H - P - (H - 2 * P) * (y1 === y0 ? 0.5 : (v - y0) / (y1 - y0));
  const d = xs.map((x, i) => `${i ? "L" : "M"}${X(x).toFixed(1)},${Y(ys[i]).toFixed(1)}`).join("");
  const last = ys[ys.length - 1];
  svg.innerHTML = `
    <line x1="${P}" x2="${W - P}" y1="${Y(0)}" y2="${Y(0)}" stroke="#2a3644" stroke-dasharray="3 3"/>
    <text x="2" y="${Y(0) + 4}" fill="#8b98a5" font-size="9">0R</text>
    <text x="2" y="${Y(y1) + 8}" fill="#8b98a5" font-size="9">${y1.toFixed(1)}R</text>
    <text x="2" y="${Y(y0) - 2}" fill="#8b98a5" font-size="9">${y0.toFixed(1)}R</text>
    <path d="${d}" fill="none" stroke="#e6edf3" stroke-width="1.6" vector-effect="non-scaling-stroke"/>
    <circle cx="${X(xs[xs.length - 1])}" cy="${Y(last)}" r="3" fill="${last >= 0 ? "#2ecc8f" : "#ff6b6b"}"/>
    <text x="${W - P}" y="${Math.max(12, Y(last) - 6)}" fill="${last >= 0 ? "#2ecc8f" : "#ff6b6b"}" font-size="11" text-anchor="end">${r(last)}</text>
    <text x="${P}" y="${H - 4}" fill="#8b98a5" font-size="9">${tw(xs[0]).slice(0, 5)}</text>
    <text x="${W - P}" y="${H - 4}" fill="#8b98a5" font-size="9" text-anchor="end">${tw(xs[xs.length - 1]).slice(0, 5)}</text>`;
}

function renderMonthly(rows) {
  $("#monthly").innerHTML = "<thead><tr><th>月份</th><th>筆數</th><th>賺／賠</th><th>合計 R</th></tr></thead><tbody>" +
    (rows.length ? rows.map((m) => `<tr><td>${m.month}</td><td>${m.count}</td><td>${m.wins} / ${m.losses}</td><td class="${cls(m.r)}">${r(m.r)}</td></tr>`).join("")
      : '<tr><td colspan="4" class="mut">尚無資料</td></tr>') + "</tbody>";
}

function renderRecent(rows) {
  const t = $("#recent");
  t.innerHTML = "<thead><tr><th>時間</th><th>標的</th><th>方向</th><th>策略</th><th>結果</th><th>R</th></tr></thead><tbody>" +
    (rows.length ? rows.map((s) => `<tr data-id="${s.id}"><td>${tw(s.bar_close_ts)}</td><td>${esc(marketName(s.market))}</td>
      <td class="${s.direction === "LONG" ? "pos" : "neg"}">${s.direction === "LONG" ? "多" : "空"}</td>
      <td>${esc(state.overview.strategies[s.strategy] || s.strategy)}</td><td>${resultTag(s)}</td>
      <td class="${cls(s.net_r)}">${s.net_r === null ? "" : r(s.net_r)}</td></tr>`).join("")
      : '<tr><td colspan="6" class="mut">尚無訊號</td></tr>') + "</tbody>";
  t.querySelectorAll("tbody tr[data-id]").forEach((tr) => tr.onclick = () => openSignal(tr.dataset.id));
}

function miniChart(sig) {
  const cs = sig.candles;
  if (!cs.length) return "";
  const W = 600, H = 220, P = 6;
  const lv = [sig.entry, sig.stop, sig.tp1, sig.tp2, sig.tp3].filter((v) => v);
  const lo = Math.min(...cs.map((c) => c.low), ...lv), hi = Math.max(...cs.map((c) => c.high), ...lv);
  const bw = (W - 2 * P) / cs.length;
  const Y = (v) => P + (H - 2 * P) * (1 - (v - lo) / (hi - lo || 1));
  let out = cs.map((c, i) => {
    const x = P + i * bw + bw / 2, up = c.close >= c.open, col = up ? "#2ecc8f" : "#ff6b6b";
    const hl = c.ts === sig.bar_ts ? `<rect x="${x - bw / 2}" y="0" width="${bw}" height="${H}" fill="#f5b94222"/>` : "";
    return `${hl}<line x1="${x}" x2="${x}" y1="${Y(c.high)}" y2="${Y(c.low)}" stroke="${col}"/>` +
      `<rect x="${x - bw * 0.35}" y="${Y(Math.max(c.open, c.close))}" width="${bw * 0.7}" height="${Math.max(1, Math.abs(Y(c.open) - Y(c.close)))}" fill="${col}"/>`;
  }).join("");
  const line = (v, col, label) => v ? `<line x1="0" x2="${W}" y1="${Y(v)}" y2="${Y(v)}" stroke="${col}" stroke-dasharray="4 3"/><text x="4" y="${Y(v) - 3}" fill="${col}" font-size="11">${label} ${num(v)}</text>` : "";
  out += line(sig.entry, "#e6edf3", "進場") + line(sig.stop, "#ff6b6b", "止損") + line(sig.tp1, "#7fe0b4", "TP1") + line(sig.tp2, "#2ecc8f", "TP2") + line(sig.tp3, "#2ecc8f", "TP3");
  return `<svg class="mini" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${out}</svg>`;
}

async function openSignal(id) {
  const s = await getJSON(`/api/signals/${id}`);
  const modeText = { live: "即時發布", late: "遲到（偵測晚於收盤 15 分鐘，不計入即時績效）", backtest: "歷史回測" }[s.mode];
  const exitText = { STOP: "止損", TP: "達到目標", BE: "保本出場", TIMEOUT: "持有到期", INVALID: "無效" }[s.exit_reason] || "進行中";
  location.hash = `signal-${id}`;
  $("#modal-body").innerHTML = `
    <h2 class="${s.direction === "LONG" ? "pos" : "neg"}">${s.direction === "LONG" ? "做多" : "做空"}｜${esc(s.market_name)}</h2>
    <div class="sub">${esc(s.strategy_name)}（${esc(s.strategy_version)}）・${s.tf.toUpperCase()}・來源 ${esc(s.source)}・${modeText}</div>
    ${miniChart(s)}
    <div class="kv">
      <div>訊號時間</div><div>${tw(s.bar_close_ts, true)}（K 線收盤）</div>
      <div>發布時間</div><div>${s.mode === "backtest" ? "回測（未即時發布）" : tw(s.detected_at, true)}</div>
      <div>進場參考</div><div>${num(s.entry)}</div>
      <div>止損</div><div class="neg">${num(s.stop)}</div>
      <div>TP1</div><div class="pos">${num(s.tp1)}</div>
      ${s.tp2 ? `<div>TP2</div><div class="pos">${num(s.tp2)}</div>` : ""}
      ${s.tp3 ? `<div>TP3</div><div class="pos">${num(s.tp3)}</div>` : ""}
      <div>結果</div><div>${resultTag(s)} ${exitText}${s.exit_ts ? "・" + tw(s.exit_ts) : ""}${s.ambiguous ? "・同 K 線先後不明（算止損）" : ""}</div>
      <div>R（扣成本）</div><div class="${cls(s.net_r)}">${r(s.net_r)}（未扣 ${r(s.gross_r)}，成本 ${s.cost_r === null ? "—" : s.cost_r.toFixed(3) + "R"}）</div>
      <div>持有</div><div>${s.bars_held} 根 K 線</div>
    </div>
    <h3>為什麼</h3><ul>${s.reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
    <p class="hint">進場、止損、目標在發布時就鎖定，之後不會修改。成本假設：手續費 ${(s.costs.fee_rate * 100).toFixed(3)}%、滑價 ${(s.costs.slippage_rate * 100).toFixed(3)}%（單邊），資金費率每 8 小時 ${(s.costs.funding_rate_8h * 100).toFixed(3)}%。</p>
    <p class="warn">${esc(state.overview.disclaimer)}</p>`;
  $("#modal").hidden = false;
}
$("#modal-close").onclick = () => { $("#modal").hidden = true; history.replaceState(null, "", location.pathname); };
$("#modal").onclick = (e) => { if (e.target.id === "modal") $("#modal-close").onclick(); };

function renderStatic() {
  const ov = state.overview;
  $("#demo-banner").hidden = !ov.demo;
  $("#status-line").textContent = `${ov.timeframe.toUpperCase()} K 線・最近掃描 ${tw(ov.last_scan)}（台灣時間）・來源順序 ${ov.sources.join(" → ")}`;
  $("#rules").innerHTML = `
    <h3>策略（每個指標只負責一件事）</h3>
    <ul>
      <li><b>Vegas 隧道回踩</b>：方向看 EMA144/169 隧道與 EMA576/676 的排列；位置是價格回踩隧道後收盤站回；止損依訊號 K 線長度用 1 或 2 倍 ATR（超過 2 ATR 不進場）；1R 出一半、止損移到進場價，其餘在 3R、保本或 60 根 K 線到期出場；同段趨勢最多 2 次。</li>
      <li><b>MACD 柱背離</b>：零軸下柱子波谷一次比一次淺（每次至少縮小 20%）且價格創新低（頂背離相反），波谷後第 2 根縮短的柱子收盤確認；止損為確認 K 線極值外加 1 ATR；1.1R 全部出場。</li>
    </ul>
    <h3>統計口徑</h3>
    <ul>
      <li>只用已收盤 K 線；進場、止損、目標在發布時鎖定。</li>
      <li>同一市場同一策略同時只持有一筆。</li>
      <li>同一根 K 線同時碰到止損與目標時，無法判斷先後，一律算止損。</li>
      <li>R 已扣手續費 ${(ov.costs.fee_rate * 100).toFixed(3)}%、滑價 ${(ov.costs.slippage_rate * 100).toFixed(3)}%（進出各一次）與資金費率每 8 小時 ${(ov.costs.funding_rate_8h * 100).toFixed(3)}%。</li>
      <li>「即時」只計入上線後 K 線收盤 15 分鐘內偵測到的訊號；「歷史回測」僅供參考。</li>
      <li>黃金、原油為交易所 USDT 永續合約，週末與假日流動性較低。</li>
    </ul>`;
  $("#foot").innerHTML = `${esc(ov.disclaimer)}<br>版本 ${esc(ov.version)}・資料來自交易所公開 API${ov.demo ? "（目前為示範資料）" : ""}`;
}

async function refresh() {
  try {
    state.overview = await getJSON("/api/overview");
    renderStatic(); renderTabs(); renderStrip();
    const q = new URLSearchParams({ mode: state.mode });
    if (state.market) q.set("market", state.market);
    if (state.strategy) q.set("strategy", state.strategy);
    let data = await getJSON("/api/summary?" + q);
    if (state.autoMode && state.mode === "live" && data.summary.closed === 0 && data.summary.open === 0 && data.recent.length === 0) {
      state.mode = "backtest"; state.autoMode = false; syncSeg(); return refresh();
    }
    renderSummary(data);
  } catch (e) {
    $("#status-line").textContent = "無法連線到伺服器，稍後自動重試（" + e.message + "）";
  }
}
function syncSeg() {
  document.querySelectorAll("#mode-seg button").forEach((b) => b.classList.toggle("on", b.dataset.mode === state.mode));
  document.querySelectorAll("#strategy-seg button").forEach((b) => b.classList.toggle("on", b.dataset.strategy === state.strategy));
}
document.querySelectorAll("#mode-seg button").forEach((b) => b.onclick = () => { state.mode = b.dataset.mode; state.autoMode = false; syncSeg(); refresh(); });
document.querySelectorAll("#strategy-seg button").forEach((b) => b.onclick = () => { state.strategy = b.dataset.strategy; syncSeg(); refresh(); });

refresh().then(() => { const m = location.hash.match(/^#signal-(\d+)$/); if (m) openSignal(m[1]); });
setInterval(refresh, 60000);
