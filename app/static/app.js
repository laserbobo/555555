"use strict";
const state = { market: "", mode: "live", strategy: "", overview: null, bt: null, floats: {}, recent: null };
const $ = (s) => document.querySelector(s);
const TZ = "Asia/Taipei";

// 現價時間到秒（台灣時間），看得出價格有沒有在跳
function twSec(ts) { return ts ? new Date(ts * 1000).toLocaleTimeString("en-GB", { timeZone: TZ, hour12: false }) : ""; }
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
  // 使用者 2026-12-15：小價幣（< 1）保留 4 位有效數字，避免 0.0003485 被捨成 0.00035／0.0003
  const dig = a >= 1000 ? 2 : a >= 1 ? Math.max(d, 2) : a === 0 ? 2 : Math.min(12, Math.max(5, 3 - Math.floor(Math.log10(a))));
  return x.toLocaleString("en-US", { maximumFractionDigits: dig, minimumFractionDigits: Math.min(dig, 2) });
}
// 使用者 2026-12-15：進場／止損／TP 照幣安最小跳動單位顯示（SOL 0.01 → 2 位），方便直接照著下單；沒有資料就用 num()
function px(x, m) {
  const t = state.overview && state.overview.ticks && state.overview.ticks[m];
  if (x === null || x === undefined || !t || !(+t > 0)) return num(x);
  const dec = (t.replace(/0+$/, "").split(".")[1] || "").length;
  const v = Math.round(x / +t) * +t;
  return v.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec });
}
function r(x) { return x === null || x === undefined ? "—" : (x > 0 ? "+" : "") + x.toFixed(2) + "R"; }
// 金額（USDT）：使用者 2026-12-09 → 每筆交易固定倉位（預設 15000 U，名目、不加槓桿）。
// 主機傳來的金額欄位是「占倉位的報酬率」（R × 止損距離 ÷ 進場價），這裡乘上每筆倉位。
["acctU", "riskPct"].forEach((k) => localStorage.removeItem(k));   // 舊的風險 % 設定不再使用
function posU() { return +(localStorage.getItem("posU") || state.overview?.account?.position_u || 15000); }
function money(x) { return x === null || x === undefined ? "—" : (x > 0 ? "+" : "") + (x * posU()).toLocaleString("en-US", { maximumFractionDigits: 2, minimumFractionDigits: 2 }) + " U"; }
function uR(x) { return money(x); }
function rr(v) { return v ? "1 : " + v.toFixed(1) : "—"; }
function pct(x) { return x === null || x === undefined ? "—" : (x * 100).toFixed(1) + "%"; }
function cls(x) { return x > 0 ? "pos" : x < 0 ? "neg" : "mut"; }
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
async function getJSON(url) { const res = await fetch(url); if (!res.ok) throw new Error(res.status); return res.json(); }

function marketName(k) {
  if (k.startsWith("radar:")) return k.slice(6) + "（雷達）";
  const m = (state.overview?.markets || []).find((x) => x.key === k);
  return m ? m.name : k;
}
function resultTag(s) {
  if (s.mode === "late") return `<span class="tag late" title="收盤後超過 15 分鐘才偵測到${s.paper ? "" : "，沒開模擬單"}">遲到${s.paper ? "" : "・沒開單"}</span>`;
  if (s.status === "OPEN") return '<span class="tag open">進行中</span>';
  if (s.exit_reason === "STOP") return '<span class="tag sl">止損</span>';
  if (s.exit_reason === "TIMEOUT") return '<span class="tag to">到期</span>';
  if (s.exit_reason === "RULE" && !s.tp1_hit) return `<span class="tag ${s.net_r > 0 ? "tp1" : "be"}">規則出場</span>`;
  if (s.best_tp >= 2) return '<span class="tag tp2">TP2</span>';  // 第二目標（MACD 類存在 tp3）一律叫 TP2
  if (s.exit_reason === "BE") return '<span class="tag tp1">TP1・保本</span>';
  if (s.tp1_hit) return '<span class="tag tp1">TP1</span>';
  return '<span class="tag be">' + esc(s.exit_reason || "—") + "</span>";
}

function renderTabs() {
  const tabs = [{ key: "", name: "全部" }].concat(state.overview.markets.filter((m) => m.kind !== "chart" && (m.kind !== "radar" || m.key === state.market)).map((m) => ({ key: m.key, name: m.name })), state.overview.show_radar_tab ? [{ key: "RADAR", name: "小幣雷達" }] : []);
  $("#market-tabs").innerHTML = tabs.map((t) =>
    `<button data-m="${t.key}" class="${t.key === state.market ? "on" : ""}">${esc(t.name)}</button>`).join("");
  $("#market-tabs").querySelectorAll("button").forEach((b) => b.onclick = () => { state.market = b.dataset.m; refresh(); });
}

function stateText(st) {
  if (!st) return "等待第一次掃描";
  return { OK: "正常", WARMUP: "資料累積中", STALE: "資料過期，暫停新訊號", NO_DATA: "所有來源都無法取得", ERROR: "錯誤" }[st.state] || st.state;
}
function shownMarkets() {
  return state.overview.markets.filter((m) => state.market ? m.key === state.market : m.kind !== "radar");
}
function quoteHtml(p, ch) {
  return `${num(p)} <span class="${cls(ch)}" style="font-size:13px">${ch === undefined || ch === null ? "" : (ch > 0 ? "+" : "") + ch.toFixed(2) + "%"}</span>`;
}
// v0.4.126（JIM 2026-12-21「現價沒有即時更新」）：報價列原本跟排程掃描（每 5 分鐘）走，現在每 5 秒要一次最新成交價
async function refreshQuotes() {
  const d = await getJSON("/api/quotes");
  const q = d.quotes || {};
  (state.overview ? state.overview.markets : []).forEach((m) => {
    const x = q[m.key];
    if (!x || !x.price) return;
    m.status = m.status || {};
    m.status.ticker = { ...(m.status.ticker || {}), price: x.price, change_24h_pct: x.change_24h_pct };
    const el = document.querySelector(`#market-strip .mkt[data-m="${m.key}"] .p`);
    if (el) el.innerHTML = quoteHtml(x.price, x.change_24h_pct);
  });
}
function renderStrip() {
  const list = shownMarkets();
  $("#market-strip").innerHTML = list.map((m) => {
    const st = m.status || {};
    const t = st.ticker || {};
    const ch = t.change_24h_pct;
    return `<div class="mkt" data-m="${m.key}">
      <div class="n">${esc(m.name)}${chartBtn(m.key)}</div>
      <div class="p">${quoteHtml(t.price, ch)}</div>
      <div class="m">資金費率 ${t.funding_rate === null || t.funding_rate === undefined ? "—" : (t.funding_rate * 100).toFixed(4) + "%"}・OI ${t.open_interest_usd ? "$" + (t.open_interest_usd / 1e6).toFixed(1) + "M" : "—"}</div>
      <div class="m">來源 ${esc(st.source || "—")}・${esc(stateText(st))}</div>
      ${st.state === "NO_DATA" && st.errors ? `<div class="m neg">${st.errors.map(esc).join("<br>")}</div>` : ""}
    </div>`;
  }).join("");
  // 只看圖表的標的（黃金、原油，2026-12-13）沒有分析頁，點卡片直接開圖表
  $("#market-strip").querySelectorAll(".mkt").forEach((d) => d.onclick = () => {
    const mk = state.overview.markets.find((x) => x.key === d.dataset.m);
    if (mk && mk.kind === "chart") { openChart(mk.key); return; }
    state.market = d.dataset.m; refresh();
  });
  bindChartBtns($("#market-strip"));
}

function card(k, v, d, c) { return `<div class="card"><div class="k">${k}</div><div class="v ${c || ""}">${v}</div><div class="d">${d || ""}</div></div>`; }

function renderSummary(data) {
  const s = data.summary;
  const ov = state.overview;
  const pr = ov.paper_rule || {};
  $("#perf-title").textContent = "即時模擬單績效（上線後自動開的模擬單，非真實下單）";
  $("#perf-hint").textContent = `只計入 ${tw(ov.paper_since, true)} 之後、符合模擬單規則的訊號：${(ov.paper_strategies || []).length ? "策略為使用者採用的 " + ov.paper_strategies.map((k) => ov.strategies[k] || k).join("、") + "（主幣不做 Vegas＋量能出場，已結束的舊單不顯示也不計入）、" : ""}${pr.any_grade ? "不限四道門等級" : "等級 " + (pr.grades || []).join("、")}、止損 ≤ 10%${pr.radar ? "（雷達小幣的模擬單另計，見下方）" : "、只算主幣"}。不符合的標「不開模擬單」（目前 ${data.watch_count || 0} 筆），不算進損益。下面卡片的勝率、損益、曲線只算主幣「已結束」的單；進行中的單不算在內。回測結果在下方「回測與驗證」。`;
  renderTrial(data.trial || {}, data.radar_paper);
  const show = data.available && (s.closed > 0 || s.open > 0);
  $("#perf-body").hidden = !show;
  $("#perf-empty").hidden = show;
  if (!show) {
    $("#perf-empty").textContent = "還沒有符合規則的模擬單，所以沒有績效數字。採用的策略出現新訊號（止損 ≤ 10%）後就會開單。";
    renderRecent(data.recent);
    return;
  }
  const rpS = data.radar_paper && data.radar_paper.summary;
  $("#cards").innerHTML = [
    // v0.4.110（JIM 2026-12-20「怎算起來超過 12 筆」）：這格只數主幣「已結束」的單；進行中、雷達小幣另列，寫明白
    card("已結束單數（主幣）", s.closed, `贏 ${s.wins}・輸 ${s.losses}<br>未計入：進行中 ${s.open} 筆${rpS ? `、雷達小幣 ${rpS.closed + (rpS.open || 0)} 筆（已結束 ${rpS.closed}・進行中 ${rpS.open || 0}）` : ""}<br>全部模擬單合計 ${s.closed + s.open + (rpS ? rpS.closed + (rpS.open || 0) : 0)} 筆`),
    card("勝率（碰到 TP1）", pct(s.tp1_rate), "曾經碰到第一目標的比例"),
    card("勝率（最終出場）", pct(s.win_rate), "扣成本後最終仍賺錢的比例"),
    card("平均每筆", uR(s.avg_r), `未扣成本 ${money(s.avg_gross_r)}`, cls(s.avg_r)),
    card("合計損益", uR(s.total_r), `每筆倉位 ${posU()} U・已扣成本`, cls(s.total_r)),
    card("最大回撤", uR(s.max_drawdown_r), "從高點最多回落", s.max_drawdown_r < 0 ? "neg" : "mut"),
  ].join("");
  const w = $("#sample-warn");
  w.hidden = !s.small_sample;
  w.textContent = s.closed === 0 ? "目前還沒有已結束的樣本。" : `樣本只有 ${s.closed} 筆（少於 30 筆），統計結果不穩定，請勿過度解讀。`;
  renderEquity(s.equity);
  renderByStrategy(data.by_strategy || {});
  renderRecent(data.recent);
}

async function pollBt() {
  try { state.bt = await getJSON("/api/backtest/status"); } catch (e) { return; }
  renderRunBox();
  if (state.bt.status === "running") setTimeout(() => pollBt().then(() => { if (state.bt.status !== "running") refresh(); }), 2000);
}
// 使用者 2026-12-13：回測幣種可勾選（記在瀏覽器）；預設全部固定＋自選幣
function btPicked(b) {
  const ch = b.choices || [];
  let v = null;
  try { v = JSON.parse(localStorage.getItem("btMarkets") || "null"); } catch (e) { v = null; }
  const ok = Array.isArray(v) ? ch.filter((k) => v.includes(k)) : [];
  return ok.length ? ok : (b.default_markets || ch).filter((k) => ch.includes(k));
}
function spanText(lr) {
  // 各幣 4H 歷史長度：上市晚的幣（如 HYPE）樣本較短，如實標示
  const keys = lr.scope && lr.scope.length ? lr.scope : lr.markets;
  return keys.map((k) => {
    const d = lr.data.find((x) => x.market === k && x.tf === "4h" && x.from);
    if (!d) return `${esc(k)}（無資料）`;
    const y = (d.to - d.from) / (365.25 * 86400);
    const len = y >= 1 ? y.toFixed(1) + " 年" : Math.max(1, Math.round(y * 12)) + " 個月";
    return y < 2 ? `<span class="warn" title="歷史較短，樣本少，結果參考性較低">${esc(k)} ${len}</span>` : `${esc(k)} ${len}`;
  }).join("、");
}
function renderRunBox() {
  const b = state.bt;
  const html = !b ? "" : (() => {
    const lr = b.last_run;
    let st;
    const el = b.started_at ? Math.max(0, b.now - b.started_at) : 0;
    const elapsed = `已用 ${Math.floor(el / 60)} 分 ${el % 60} 秒`;
    if (b.status === "running") st = `<b>${b.cancelling ? "中止中…" : "回測執行中…"}</b> ${esc(b.progress || "")}・${elapsed}`;
    else if (b.status === "error") st = `<b class="neg">上次執行失敗：</b>${esc(b.error || "")}（結果已丟棄${lr ? "，下面仍是上一次完成的結果" : ""}）`;
    else if (b.status === "cancelled") st = `<b class="warn">已中止</b>，這次的半途結果已丟棄，不會用於驗證。${lr ? "下面仍是上一次完成的結果：" + tw(lr.finished_at, true) + "（" + esc(lr.run_id) + "）" : ""}`;
    else if (lr) st = `目前顯示：執行編號 <b>${esc(lr.run_id)}</b>・完成於 ${tw(lr.finished_at, true)}・${esc(lr.trigger)}・規則版本 ${esc(lr.code_version || "")}（5 段滾動檢驗）`;
    else st = b.stale_report ? "驗證規則已更新，舊規則的結果不當作目前的驗證。請按「執行回測」用新規則跑一次。" : "還沒執行過回測。";
    let info = "";
    if (lr) {
      const srcs = [...new Set(lr.data.map((d) => d.source).filter(Boolean))].join("、");
      const d4 = lr.data.filter((d) => d.tf === "4h" && d.from);
      const from = d4.length ? Math.min(...d4.map((d) => d.from)) : null, to = d4.length ? Math.max(...d4.map((d) => d.to)) : null;
      info = `<div class="sm">資料：${lr.synthetic ? "<b class='warn'>合成示範資料</b>" : "交易所真實歷史 K 線（" + esc(srcs) + "）"}・4H 期間 ${tw(from, true)} ～ ${tw(to, true)}・回測幣種與歷史長度：${spanText(lr)}・成本 手續費 ${(lr.costs.fee_rate * 100).toFixed(3)}%＋滑價 ${(lr.costs.slippage_rate * 100).toFixed(3)}%（單邊）、資金費率每 8 小時 ${(lr.costs.funding_rate_8h * 100).toFixed(3)}%・切 5 段滾動檢驗</div>`;
    }
    const btn = b.status === "running"
      ? `<button class="btn" id="__STOP__" ${b.cancelling ? "disabled" : ""}>中止回測</button><span class="sm"> 中止後這次結果整份丟棄，上一次完成的結果保留</span>`
      : `<div class="sm bt-pick">這次要回測的幣：${(b.choices || []).map((k) => `<label style="margin-right:10px;white-space:nowrap"><input type="checkbox" class="btm" value="${esc(k)}" ${btPicked(b).includes(k) ? "checked" : ""}> ${esc(k)}</label>`).join("")}
        <a href="#" class="bt-all">全選</a>・<a href="#" class="bt-core">只 BTC/ETH/SOL</a>（黃金、原油只看圖表，不回測）</div>
        <button class="btn" id="__RUN__">執行回測</button><span class="sm"> 約需幾分鐘，幣越多越久，會從交易所下載歷史 K 線；可隨時中止</span>`;
    return `<div>${st}</div>${info}${btn}`;
  })();
  ["#run-box2"].forEach((sel, i) => {
    const el = $(sel); if (!el) return;
    el.innerHTML = html.replace("__RUN__", "run-btn" + i).replace("__STOP__", "stop-btn" + i);
    const stop = $("#stop-btn" + i);
    if (stop) stop.onclick = async () => {
      stop.disabled = true;
      await fetch("/api/backtest/cancel", { method: "POST" });
      pollBt();
    };
    const save = () => localStorage.setItem("btMarkets", JSON.stringify([...el.querySelectorAll(".btm:checked")].map((x) => x.value)));
    el.querySelectorAll(".btm").forEach((x) => x.onchange = save);
    const setAll = (f) => (e) => { e.preventDefault(); el.querySelectorAll(".btm").forEach((x) => x.checked = f(x.value)); save(); };
    const a1 = el.querySelector(".bt-all"), a2 = el.querySelector(".bt-core");
    if (a1) a1.onclick = setAll(() => true);
    if (a2) a2.onclick = setAll((k) => ["BTC", "ETH", "SOL"].includes(k));
    const btn = $("#run-btn" + i);
    if (btn) btn.onclick = async () => {
      const markets = [...el.querySelectorAll(".btm:checked")].map((x) => x.value);
      if (!markets.length) { el.insertAdjacentHTML("beforeend", `<div class="neg sm">請至少勾選一個幣</div>`); return; }
      btn.disabled = true;
      const res = await fetch("/api/backtest/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ markets }) });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        el.insertAdjacentHTML("beforeend", `<div class="neg sm">沒有開始：${esc(j.detail || ("錯誤 " + res.status))}</div>`);
        btn.disabled = false; return;
      }
      pollBt();
    };
  });
}
function renderRuns(runs) {
  $("#runs").innerHTML = "<thead><tr><th>執行</th><th>資料與期間</th><th>通過的策略</th><th>各策略合計（扣成本）</th></tr></thead><tbody>" +
    (runs.length ? runs.map((x) => {
      if (x.status && x.status !== "完成") return `<tr><td>${tw(x.finished_at, true)}<div class="sm">${esc(x.run_id)}・${esc(x.trigger || "")}</div></td>
        <td class="sm" colspan="3"><b class="warn">${esc(x.status)}</b>：沒有結果，不用於驗證</td></tr>`;
      const main = x.summary.filter((y) => (y.strategy === "adx_stochrsi" ? "1h" : "4h") === y.tf);
      const passed = main.filter((y) => y.verdict === "通過").map((y) => esc(y.strategy_name));
      return `<tr><td>${tw(x.finished_at, true)}<div class="sm">${esc(x.run_id)}・${esc(x.trigger || "")}${x.current ? "" : "・<span class='warn'>舊版程式</span>"}</div></td>
        <td class="sm">${x.synthetic ? "<b class='warn'>合成示範資料</b>" : "交易所真實歷史（" + esc(x.sources.join("、")) + "）"}<br>${tw(x.from, true)}～${tw(x.to, true)}<br>${x.spans ? Object.entries(x.spans).map(([k, v]) => v.years < 2 ? `<span class="warn">${esc(k)} ${v.years} 年</span>` : `${esc(k)} ${v.years} 年`).join("、") : esc((x.scope && x.scope.length ? x.scope : x.markets).join("、"))}</td>
        <td class="sm">${passed.length ? passed.join("、") : "沒有策略通過"}</td>
        <td class="sm">${main.map((y) => `${esc(y.strategy_name)} <span class="${cls(y.total_r)}">${money(y.total_r)}</span>（${y.n} 筆）`).join("<br>")}</td></tr>`;
    }).join("") : '<tr><td colspan="4" class="mut">還沒有執行過回測</td></tr>') + "</tbody>";
}
function pct(x) { return x === null || x === undefined ? "—" : Math.round(x * 100) + "%"; }
let LOADED_VER = null;
function renderDeploy(ov) {
  const d = ov.deploy || {};
  // 主機自動更新後，開著的舊頁面自己重新載入，避免新資料配舊程式（表格空白）
  const ver = `${ov.version}|${d.commit || ""}`;
  if (LOADED_VER && LOADED_VER !== ver) { location.reload(); return; }
  LOADED_VER = ver;
  let t = `版本 ${esc(ov.version)}${d.commit ? "（" + esc(d.commit) + "）" : ""}`;
  if (d.auto) t += `・自動更新開啟（${esc(d.branch || "")}）・上次更新 ${d.updated_at ? tw(d.updated_at, true) : "—"}`;
  else if (d.built_at) t += `・建置於 ${tw(d.built_at, true)}`;
  const rb = d.last_rollback;
  if (rb && (!d.updated_at || rb.time > d.updated_at))
    t += `・<b class="neg">最近一次更新失敗已退回：${tw(rb.time, true)}，${esc(rb.note)}（新版 ${esc(rb.to)} 未上線）</b>`;
  $("#deploy").innerHTML = t;
}
function alertBox(t) { const el = $("#perf-empty"); el.hidden = false; el.textContent = t; }

function tpList(x) {
  const risk = Math.abs(x.entry - x.stop);
  return [x.tp1, x.tp2, x.tp3].filter((v) => v).map((v, i) => ({ label: "TP" + (i + 1), price: v, rr: risk ? Math.abs(v - x.entry) / risk : null }));
}
function sizeText(x) {
  const risk = Math.abs(x.entry - x.stop);
  if (!risk) return "—";
  const qty = posU() / x.entry;
  return `數量 ${num(qty)}・名目 ${posU().toLocaleString("en-US")} U・打到止損約虧 ${(posU() * risk / x.entry).toFixed(2)} U`;
}
// 使用者 2026-12-10：括號內 % 一律用「盈虧方向」，不是價格漲跌。目標（TP）顯示 +、止損顯示 −，做多做空一致。
// 只改顯示，價位本身與計算不變。x 需有 entry、direction。
// 現價顏色：依這筆單的損益方向（做多漲＝賺、做空跌＝賺），賺綠、虧紅
function pxSide(x, p) { if (!p || !x.entry) return 0; const v = (p - x.entry) * (x.direction === "SHORT" ? -1 : 1); return v > 0 ? 1 : v < 0 ? -1 : 0; }
function pxCls(x, p) { const d = pxSide(x, p); return "pxnow " + (d > 0 ? "pos" : d < 0 ? "neg" : ""); }
function pctFrom(x, p) {
  const v = (p / x.entry - 1) * 100 * (x.direction === "SHORT" ? -1 : 1);
  return (v > 0 ? "+" : v < 0 ? "-" : "") + Math.abs(v).toFixed(Math.abs(v) < 10 ? 2 : 1) + "%";
}
function targets(x) {  // 第二目標：模型、MACD 類放在 tp3，其他策略放在 tp2；兩個都有（舊 Vegas）就三個都列
  if (x.tp2 && x.tp3) return [["TP1", x.tp1], ["TP2", x.tp2], ["TP3", x.tp3]].filter(([, v]) => v);
  const t2 = x.tp2 || x.tp3;
  return [["TP1", x.tp1], ["TP2", t2]].filter(([, v]) => v);
}
// 使用者 2026-12-10：每個顯示計畫價位的地方都要看得出 TP1 之後怎麼出場。
// 有 TP2 → 照列價位；沒有 TP2 的策略不編造價位，改寫出實際出場規則（與 app/grading.py 一致）。
function holdText(x) {
  const h = { "1h": 1, "4h": 4, "1d": 24 }[x.tf || "4h"];
  if (!x.max_hold_bars || !h) return "";
  const hrs = x.max_hold_bars * h;
  return hrs >= 24 ? `最多持有 ${+(hrs / 24).toFixed(1)} 天` : `最多持有 ${hrs} 小時`;
}
function trailRule(x) {
  const L = x.direction !== "SHORT";
  if (x.strategy === "vegas_vol") return L ? "收盤跌破 Vegas 隧道下緣（爆量 3 倍當根出，否則 6 根 K 線內收不回隧道上方就出）" : "收盤站上 Vegas 隧道上緣（爆量 3 倍當根出，否則 6 根 K 線內跌不回隧道下方就出）";
  if (x.strategy === "supertrend") return L ? "超級趨勢翻空的那根收盤" : "超級趨勢翻多的那根收盤";
  return "出場條件觸發的那根收盤";
}
function exitRule(x, short) {
  const p = x.exit_plan, hold = holdText(x);
  if (!p) return "";
  if (p === "half_tp1_trail" || p === "tp1_70_trail") {
    if (short) return `無 TP2・其餘${x.strategy === "vegas_vol" ? "破隧道" : x.strategy === "supertrend" ? "超級趨勢翻向" : "規則"}出場`;
    return `沒有 TP2：TP1 出${p === "tp1_70_trail" ? " 70%" : "一半"}、止損移到進場價，其餘在${trailRule(x)}出場（還沒到 TP1 就觸發則全部出場）${hold ? "，" + hold : ""}`;
  }
  if (p === "full_at_tp1") return short ? "無 TP2・TP1 全部出場" : `沒有 TP2：到 TP1 全部出場${hold ? "，" + hold + "（到期按收盤出場）" : ""}`;
  const last = targets(x).slice(-1)[0];
  if (p === "half_tp1_be_tp3") return short ? "" : `TP1 出 70%、止損移到進場價，其餘 30% 到 ${last ? last[0] : "最後目標"}${hold ? "，" + hold : ""}`;
  if (p === "full_at_tp2") return short ? "" : `TP1 只提示，到 TP2 全部出場${hold ? "，" + hold : ""}`;
  return "";
}
function planText(x) {
  // 使用者 2026-12-14：出場規則、為什麼太繁瑣，不顯示
  return `進場 ${px(x.entry, x.market)}・SL ${px(x.stop, x.market)}（${pctFrom(x, x.stop)}）・` +
    targets(x).map(([k, v]) => `${k} ${px(v, x.market)}（${pctFrom(x, v)}）`).join("・");
}
function adopted(k) { return ((state.overview && state.overview.paper_strategies) || []).includes(k); }
function evidenceTag(v, k) {
  if (v === "通過") return '<span class="tag tp2">驗證通過</span>';
  return '<span class="tag to">可觀察</span>';
}
const GRADE_WORD = { A: "A", B: "B", B1: "B1・順勢未到位", B2: "B2・到位逆勢", C: "C", "空間不足": "空間不足" };
function gradeTag(g, x) {
  if (!g) return "";
  if (g === "B" || (g === "A" && x && x.checks_n === 8)) return `<span class="tag late" title="切換新規則前產生的訊號">舊規則・${g}</span>`;
  if (x && stopPct(x) > MAX_STOP_PCT) return `<span class="tag sl" title="止損距離超過 ${MAX_STOP_PCT}%，不通知、不開模擬單">不通知・止損 ${stopPct(x).toFixed(1)}%</span>`;
  return `<span class="tag ${NOTIFY_GRADES.has(g) ? "tp2" : "be"}" title="四道門等級（只當參考標籤）">四道門 ${GRADE_WORD[g] || g}</span>`;
}

// v0.4.122（JIM 2026-12-21「四道門標題可以砍」）：最近訊號表不顯示一般的「四道門 A／C／空間不足」標籤；
// 只留例外（舊規則、止損超過上限）。等級後端照算，詳情與規則都不動。
function gradeNote(g, x) {
  const t = gradeTag(g, x);
  return t.includes("四道門") ? "" : t;
}

// 浮動損益：U 金額＋占倉位百分比（賺 +、虧 -，已扣手續費、滑價、資金費率）
function fpct(x) { return x === null || x === undefined ? "—" : (x > 0 ? "+" : "") + (x * 100).toFixed(2) + "%"; }
function floatCell(f, compact) {
  if (!f || f.float_r === null || f.float_r === undefined) return '<span class="mut">等待報價</span>';
  const tip = `毛損益 ${money(f.float_gross)}，成本 -${(f.float_cost * posU()).toFixed(2)} U（手續費＋滑價＋資金費率）${f.price_ts ? "，價格時間 " + tw(f.price_ts) : ""}`;
  return `<span class="${cls(f.float_r)}" title="${esc(tip)}">${money(f.float_r)}</span> <span class="tag open">浮動</span>` +
    `<div class="sm"><span class="${cls(f.float_r)}">${fpct(f.float_r)}</span>${f.realized !== null && f.realized !== undefined ? `・含 TP1 已實現 <span class="${cls(f.realized)}">${money(f.realized)}</span>` : ""}${compact ? "" : "・已扣成本"}</div>`;
}
function renderOpen(rows) {
  const list = rows.filter((x) => !state.market || state.market === "RADAR" ? true : x.market === state.market);
  $("#open").innerHTML = "<thead><tr><th>開單</th><th>標的／策略</th><th>計畫（進場・止損・目標）</th><th>現價</th><th>浮動損益（U／%）</th></tr></thead><tbody>" +
    (list.length ? list.map((x) => `<tr data-id="${x.id}"><td>${tw(x.detected_at)}</td>
      <td><span class="${x.direction === "LONG" ? "pos" : "neg"}">${x.direction === "LONG" ? "多" : "空"}</span> ${esc(x.market_name)}<div class="sm">${esc(x.strategy_name)} ${gradeTag(x.grade, x)}${x.trial ? ' <span class="tag to">試驗組</span>' : ""}${x.mtf ? " " + mtfTag(x.mtf, x.direction) : ""}${x.cvd ? " " + cvdTag(x.cvd) : ""}${x.realized !== null && x.realized !== undefined ? ` <span class="tag tp1">TP1 已出 ${x.tp1_frac ? Math.round(x.tp1_frac * 100) + "%" : "一半"}</span>` : ""}</div></td>
      <td class="sm">${planText(x)}</td><td><span class="${pxCls(x, x.price)}">${num(x.price)}</span>${x.price_ts ? `<div class="sm">${twSec(x.price_ts)}</div>` : ""}</td><td>${floatCell(x)}</td></tr>`).join("")
      : '<tr><td colspan="5" class="mut">目前沒有持倉中的模擬單（符合模擬單規則的即時訊號才會自動開單）</td></tr>') + "</tbody>";
  $("#open").querySelectorAll("tr[data-id]").forEach((tr) => { tr.style.cursor = "pointer"; tr.onclick = () => openSignal(tr.dataset.id); });
}
async function refreshOpen() {
  const d = await getJSON("/api/open");
  state.floats = d.floats || {};
  renderOpen(d.positions);
  if (state.recent) renderRecent(state.recent);
  renderRadarPaper();   // 雷達小幣的浮動損益跟著現價更新
  const mini = document.getElementById("mini-sig");   // 訊號詳情開著：小圖的現價線跟著更新
  if (mini && state.modalSig && livePx(state.modalSig)) mini.outerHTML = miniChart(state.modalSig);
  const nowEl = document.getElementById("sig-now");
  if (nowEl && state.modalSig) nowEl.innerHTML = nowCell(state.modalSig);
}

// 信心檢查表／信心標籤：使用者 2026-12-17「感覺沒啥用」→ 網頁不再顯示（後端照算，不影響通知與開單）
function confTag() { return ""; }
// 多周期共振（I-048）：30m／1h／2h／4h 有幾個和訊號同向；只顯示，不影響通知與開單
function mtfText(m) {
  if (!m) return "";
  const c = Object.entries(m.chg || {}).map(([k, v]) => `${k} ${v > 0 ? "+" : ""}${(v * 100).toFixed(2)}%`).join("・");
  return `${c}；主導 ${m.lead}${m.tag ? "・" + m.tag + (m.oi_chg !== undefined ? `（OI ${m.oi_chg > 0 ? "+" : ""}${(m.oi_chg * 100).toFixed(1)}%）` : "") : ""}`;
}
// 持倉變化對訊號方向的意思：[短備註, 說明]
const MTF_MEAN = {
  "新多增倉": ["上漲有新多單推動，漲勢較有力", "LONG"],
  "空頭平倉": ["上漲主要靠空單回補，漲勢較虛", null],
  "新空增倉": ["下跌有新空單推動，跌勢較有力", "SHORT"],
  "多頭平倉": ["下跌主要靠多單出場，跌勢較虛、可能接近尾聲", null],
};
function mtfNote(m, dir) {
  if (!m || !m.tag || !MTF_MEAN[m.tag]) return null;
  const [why, side] = MTF_MEAN[m.tag];
  const up = m.tag === "新多增倉" || m.tag === "空頭平倉";
  const withDir = (dir === "LONG") === up;
  const word = side ? (side === dir ? "有利" : "不利") : (withDir ? "順向但較虛" : "逆向但較虛");
  return { word, why, good: side === dir };
}
function mtfTag(m, dir) {
  if (!m) return "";
  const c = m.n >= 3 ? "tp2" : m.n === 2 ? "to" : "be";
  const nt = mtfNote(m, dir);
  const tip = "多周期共振（只顯示，不影響判斷）：" + mtfText(m) + (nt ? "。" + m.tag + "：" + nt.why : "");
  return `<span class="tag ${c}" title="${esc(tip)}">共振 ${m.n}/${m.of}${m.tag ? "・" + m.tag : ""}</span>` +
    (nt ? ` <span class="sm ${nt.good ? "pos" : nt.word === "不利" ? "neg" : "mut"}">${nt.word}</span>` : "");
}
// 資金流（CVD）：訊號收盤前 24 小時幣安合約主動買賣差，和價格方向比；只顯示，不影響通知與開單
function cvdTag(c) {
  if (!c || !c.word) return "";
  const cl = c.word === "有利" ? "pos" : c.word === "不利" ? "neg" : "mut";
  const tip = `資金流（只顯示，不影響判斷）：${c.text}。主動買賣差 ${c.ratio > 0 ? "+" : ""}${(c.ratio * 100).toFixed(1)}% 成交量，價格 ${c.price > 0 ? "+" : ""}${(c.price * 100).toFixed(2)}%`;
  return `<span class="tag be" title="${esc(tip)}">資金流</span> <span class="sm ${cl}">${c.word}</span>`;
}
function paperTag(x) {
  if (x.archived) return '<span class="tag late">舊規則・封存</span>';
  if (x.paper === undefined || x.confidence === undefined) return "";
  if (x.trial) return '<span class="tag to">試驗組模擬單</span>';
  // v0.4.122（JIM 2026-12-21）：「雷達模擬單」「模擬單」標籤拿掉；只留例外的「不開模擬單」
  return x.paper ? "" : `<span class="tag be" title="${esc((x.paper_reason || "").replace(/^觀察：/, ""))}">不開模擬單</span>`;
}

function renderByStrategy(by) {
  const rows = Object.entries(by).filter(([, v]) => v.closed || v.open);
  $("#by-strategy").innerHTML = "<thead><tr><th>策略／模型</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計損益</th><th>驗證</th></tr></thead><tbody>" +
    (rows.length ? rows.map(([k, v]) => `<tr><td>${esc(state.overview.strategies[k] || k)}</td><td>已結束 ${v.closed} 筆${v.open ? `<div class="sm mut">進行中 ${v.open} 筆（不算勝率）</div>` : ""}</td>
      <td>${pct(v.win_rate)}</td><td class="${cls(v.avg_r)}">${uR(v.avg_r)}</td><td class="${cls(v.total_r)}">${uR(v.total_r)}</td><td>${verdictTag(k)}</td></tr>`).join("")
      : '<tr><td colspan="6" class="mut">尚無資料</td></tr>') + "</tbody>";
}

// 雷達小幣模擬單（另計）。v0.4.117（JIM 2026-12-21）：損益拆成「已實現（已結束的單）／浮動（進行中的單用現價算）／合計（含浮動）」；
// JIM 補充：進行中已碰 TP1 的單，TP1 已出場那段算進已實現。浮動只算剩餘倉位，5 秒跟著持倉一起更新。勝負仍是「碰到 TP1 算勝」。
function renderRadarPaper() {
  const rp = state.radar;
  const el = $("#radar-paper");
  if (!rp) { el.innerHTML = ""; return; }
  const rr = Object.values(rp.by_strategy || {});
  const rs = rp.summary || {};
  // 剩餘倉位的浮動：/api/open 的 float_r 含 TP1 已出場那段（realized），這裡扣掉，避免和「TP1 已落袋」重複算
  const flt = (s) => {
    const ids = s.open_ids || [];
    let sum = 0, got = 0;
    ids.forEach((id) => { const f = state.floats && state.floats[id]; if (f && f.float_r !== null && f.float_r !== undefined) { sum += f.float_r - (f.realized || 0); got++; } });
    return { v: got ? sum : (ids.length ? null : 0), miss: ids.length - got };
  };
  const rrow = (name, s, b) => {
    const closed = s.closed ? s.total_r : 0;
    const bank = s.tp1_banked || 0;
    const real = closed + bank;
    const f = flt(s);
    const tot = f.v === null ? null : real + f.v;
    const rcell = !s.closed && !bank ? '<span class="mut">—</span>'
      : `<span class="${cls(real)}">${b ? "<b>" + uR(real) + "</b>" : uR(real)}</span>${bank ? `<div class="sm mut">已結束 ${s.closed ? uR(closed) : "0"}・TP1 已落袋 ${uR(bank)}</div>` : ""}`;
    const fcell = !(s.open || 0) ? '<span class="mut">—</span>' : f.v === null ? '<span class="mut">取價中</span>'
      : `<span class="${cls(f.v)}">${uR(f.v)}</span>${f.miss ? `<div class="sm mut">${f.miss} 筆取不到現價</div>` : ""}`;
    return `<tr${b ? ' class="b"' : ""}><td>${b ? "<b>" + esc(name) + "</b>" : esc(name)}</td><td>${s.closed} 筆</td><td>${s.open || 0} 筆</td><td>${pct(s.tp1_win_rate)}<div class="sm">勝 ${s.tp1_wins || 0}・負 ${s.tp1_losses || 0}${s.tp1_open_hit ? `（含進行中已碰 TP1 ${s.tp1_open_hit}）` : ""}</div></td>
      <td>${rcell}</td><td>${fcell}</td><td class="${cls(tot)}">${tot === null ? "—" : b ? "<b>" + uR(tot) + "</b>" : uR(tot)}</td></tr>`;
  };
  el.innerHTML = `<h3 class="h3">雷達小幣模擬單（另計） <small class="mut">（v0.4.165 起的新規則：只做 Vegas＋量能、只做空、共振 4/4，且資金費率、資金流、價格精度都通過、止損 ≤ 10%；到 TP1 出 70%，其餘 30% 止損移到進場價；更早的小幣單不計入。這是另一批單，不算進上面的卡片與曲線。勝率：碰到 TP1 就算勝，之後回保本或止損也算勝，進行中但已碰 TP1 的也算；沒碰 TP1 就結束的算負。已實現損益＝已結束的單（照實際出場價）＋進行中單在 TP1 已出場的那一段，都已扣成本；剩餘倉位浮動＝進行中單還沒出場的部分用現價假設平倉，5 秒更新；合計＝已實現＋浮動）</small></h3>
    <div class="panel"><table class="tbl"><thead><tr><th>策略</th><th>已結束</th><th>進行中</th><th>勝率（碰 TP1 算勝）</th><th>已實現損益（含 TP1 已落袋）</th><th>剩餘倉位浮動</th><th>合計（含浮動）</th></tr></thead><tbody>` +
    (rr.length ? rr.map((t) => rrow(t.name, t.summary)).join("") + (rr.length > 1 ? rrow("雷達合計", rs, true) : "")
      : '<tr><td colspan="7" class="mut">新規則上線後還沒有小幣單</td></tr>') + "</tbody></table></div>";
}

function renderTrial(tr, rp) {
  const rows = Object.values(tr);
  state.radar = rp || null;
  renderRadarPaper();
  $("#trial").innerHTML = (!rows.length ? "" : `<h3 class="h3">試驗組・樣本不足 <small class="mut">（你指定照開模擬單；損益另計，不算進上面的績效，也不跳通知）</small></h3>
    <div class="panel"><table class="tbl"><thead><tr><th>策略</th><th>模擬單</th><th>勝率</th><th>合計損益</th><th>回測樣本</th></tr></thead><tbody>` +
    rows.map((t) => { const s = t.summary; return `<tr><td>${esc(t.name)}<div class="sm">驗證：${esc(t.verdict)}</div></td><td>${s.closed} 筆${s.open ? `（進行中 ${s.open}）` : ""}</td><td>${pct(s.win_rate)}</td>
      <td class="${cls(s.total_r)}">${s.closed ? uR(s.total_r) : "—"}</td><td>${t.backtest_n ?? "—"}／${t.need} 筆${t.backtest_n !== null && t.backtest_n !== undefined ? `（還差 ${Math.max(0, t.need - t.backtest_n)} 筆）` : ""}</td></tr>`; }).join("") + "</tbody></table></div>");
}

function renderEquity(pts, sel = "#equity") {
  const svg = $(sel);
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
    <text x="2" y="${Y(0) + 4}" fill="#8b98a5" font-size="9">0U</text>
    <text x="2" y="${Y(y1) + 8}" fill="#8b98a5" font-size="9">${(y1 * posU()).toFixed(0)}U</text>
    <text x="2" y="${Y(y0) - 2}" fill="#8b98a5" font-size="9">${(y0 * posU()).toFixed(0)}U</text>
    <path d="${d}" fill="none" stroke="#e6edf3" stroke-width="1.6" vector-effect="non-scaling-stroke"/>
    <circle cx="${X(xs[xs.length - 1])}" cy="${Y(last)}" r="3" fill="${last >= 0 ? "#2ecc8f" : "#ff6b6b"}"/>
    <text x="${W - P}" y="${Math.max(12, Y(last) - 6)}" fill="${last >= 0 ? "#2ecc8f" : "#ff6b6b"}" font-size="11" text-anchor="end">${money(last)}</text>
    <text x="${P}" y="${H - 4}" fill="#8b98a5" font-size="9">${tw(xs[0]).slice(0, 5)}</text>
    <text x="${W - P}" y="${H - 4}" fill="#8b98a5" font-size="9" text-anchor="end">${tw(xs[xs.length - 1]).slice(0, 5)}</text>`;
}


function renderRecent(rows) {
  state.recent = rows;
  const t = $("#recent");
  t.innerHTML = "<thead><tr><th>時間</th><th>標的</th><th>方向</th><th>策略</th><th>SL／TP</th><th>結果</th><th>損益</th></tr></thead><tbody>" +
    (rows.length ? rows.map((s) => `<tr data-id="${s.id}"><td>${tw(s.bar_close_ts)}</td><td>${esc(marketName(s.market))}</td>
      <td class="${s.direction === "LONG" ? "pos" : "neg"}">${s.direction === "LONG" ? "多" : "空"}</td>
      <td class="strat">${esc(state.overview.strategies[s.strategy] || s.strategy)}${s.grade ? " " + gradeNote(s.grade, s) : ""} ${confTag(s)} ${paperTag(s)}${s.mtf ? " " + mtfTag(s.mtf, s.direction) : ""}${s.cvd ? " " + cvdTag(s.cvd) : ""}</td><td class="sm">進場 ${px(s.entry, s.market)}<br><span class="neg">SL ${pctFrom(s, s.stop)}</span>・${targets(s).map(([k, v]) => `<span class="pos">${k} ${pctFrom(s, v)}</span>`).join("・")}</td><td>${resultTag(s)}</td>
      <td class="${cls(s.net_r)}">${s.status === "OPEN" && state.floats[s.id] ? floatCell(state.floats[s.id], true) : s.net_r === null ? "" : uR(s.net_r)}</td></tr>`).join("")
      : '<tr><td colspan="7" class="mut">尚無訊號</td></tr>') + "</tbody>";
  t.querySelectorAll("tbody tr[data-id]").forEach((tr) => tr.onclick = () => openSignal(tr.dataset.id));
}

// 訊號詳情小圖；進行中的單多畫一條「現價」線（跟持倉表同一個即時價，5 秒更新一次）
function livePx(sig) {
  const f = sig && sig.status === "OPEN" && state.floats ? state.floats[sig.id] : null;
  return f && f.price ? f.price : null;
}
// 訊號詳情「現價」欄：價格、浮動損益 %（已扣成本）、抓價時間（台灣時間）
function nowCell(sig) {
  const f = state.floats && state.floats[sig.id];
  if (!f || !f.price) return '<span class="mut">更新中…</span>';
  // 百分比＝浮動損益（已扣手續費、滑價、資金費，含 TP1 已實現），和模擬持倉表同一個數字（使用者 2026-12-18）
  const d = f.float_r === null || f.float_r === undefined ? "" : ` <span class="${cls(f.float_r)}">（${fpct(f.float_r)}・已扣成本）</span>`;
  return `<span class="${pxCls(sig, f.price)}">${px(f.price, sig.market)}</span>${d}${f.price_ts ? ` <span class="sm mut">${twSec(f.price_ts)}</span>` : ""}`;
}
function miniChart(sig) {
  const cs = sig.candles;
  if (!cs.length) return "";
  const W = 600, H = 220, P = 6;
  const now = livePx(sig);
  const lv = [sig.entry, sig.stop, sig.tp1, sig.tp2, sig.tp3, now].filter((v) => v);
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
  if (now) { const nc = pxSide(sig, now) > 0 ? "#2ecc8f" : pxSide(sig, now) < 0 ? "#ff6b6b" : "#f5b942";
    out += `<line x1="0" x2="${W}" y1="${Y(now)}" y2="${Y(now)}" stroke="${nc}" stroke-width="2"/><text x="${W - 4}" y="${Y(now) - 3}" fill="${nc}" font-size="13" font-weight="700" text-anchor="end">現價 ${num(now)}</text>`; }
  return `<svg class="mini" id="mini-sig" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${out}</svg>`;
}

async function openSignal(id) {
  const s = await getJSON(`/api/signals/${id}`);
  const modeText = { live: "即時發布", late: "遲到（偵測晚於收盤 15 分鐘，不開模擬單、不計入績效、不通知）", backtest: "歷史回測" }[s.mode];
  const exitText = { STOP: "止損", TP: "達到目標", BE: "保本出場", TIMEOUT: "持有到期", RULE: "規則出場（收盤觸發出場條件）", INVALID: "無效" }[s.exit_reason] || "進行中";
  location.hash = `signal-${id}`;
  state.modalSig = s;
  $("#modal-body").innerHTML = `
    <h2 class="${s.direction === "LONG" ? "pos" : "neg"}">${s.direction === "LONG" ? "做多" : "做空"}｜${esc(s.market_name)}</h2>
    <div class="sub">${esc(s.strategy_name)}（${esc(s.strategy_version)}）・${s.tf.toUpperCase()}・來源 ${esc(s.source)}・${modeText}</div>
    ${btLine({ strategy: s.strategy, radar_paper: (s.params || {}).radar_paper, market_kind: s.market_kind })}
    ${miniChart(s)}
    <p><button class="chart-btn" id="sig-chart">📈 看 ${esc(s.market_name)} 完整圖表（標出這筆）</button></p>
    <div class="kv">
      <div>訊號時間</div><div>${tw(s.bar_close_ts, true)}（K 線收盤）</div>
      <div>發布時間</div><div>${s.mode === "backtest" ? "回測（未即時發布）" : tw(s.detected_at, true)}</div>
      <div>進場參考</div><div>${px(s.entry, s.market)}</div>
      ${s.status === "OPEN" ? `<div>現價</div><div id="sig-now">${nowCell(s)}</div>` : ""}
      ${s.funding ? `<div>資金費率（目前）</div><div>${esc(s.funding)}</div>` : ""}
      <div>SL 止損</div><div class="neg">${px(s.stop, s.market)}（${pctFrom(s, s.stop)}）</div>
      ${targets(s).map(([k, v]) => `<div>${k}</div><div class="pos">${px(v, s.market)}（${pctFrom(s, v)}，報酬風險比 ${rr(Math.abs(v - s.entry) / Math.abs(s.entry - s.stop))}）</div>`).join("")}
      ${s.params && s.params.mtf ? `<div>多周期共振</div><div>${mtfTag(s.params.mtf, s.direction)} <span class="sm mut">${esc(mtfText(s.params.mtf))}${mtfNote(s.params.mtf, s.direction) ? "。" + esc(s.params.mtf.tag + "：" + mtfNote(s.params.mtf, s.direction).why) : ""}（訊號收盤時；只顯示，不影響判斷）</span></div>` : ""}
      ${s.params && s.params.cvd ? `<div>資金流</div><div>${cvdTag(s.params.cvd)} <span class="sm mut">${esc(s.params.cvd.text)}（訊號收盤前 24 小時合約主動買賣；只顯示，不影響判斷）</span></div>` : ""}
      ${s.params && s.params.grade ? `<div>分級</div><div>${gradeTag(s.params.grade, { entry: s.entry, stop: s.stop, checks_n: (s.params.checks || []).length })} ${esc(s.params.trend || "")}；${esc(s.params.location || "")}</div>` : ""}
      <div>結果</div><div>${resultTag(s)} ${exitText}${s.exit_ts ? "・" + tw(s.exit_ts) : ""}${s.ambiguous ? "・同 K 線先後不明（算止損）" : ""}</div>
      <div>損益（扣成本）</div><div class="${cls(s.net_r)}">${uR(s.net_r)}（未扣成本 ${money(s.gross_r)}，成本 ${s.cost_r === null ? "—" : money(-s.cost_r)}）</div>
      <div>持有</div><div>${s.bars_held} 根 K 線</div>
    </div>
    <p>${verdictTag(s.strategy)} <span class="hint">回測驗證結果（4 小時、全部市場合計）</span></p>
    ${s.params && s.params.checks ? `<p class="hint">${s.params.paper ? "符合模擬單規則：已開模擬單，結果算進損益。" : esc(s.params.paper_reason || "觀察") + "：只追蹤結果，不算進損益。"}</p>` : ""}
    <p class="hint">進場、止損、目標在發布時就鎖定，之後不會修改。成本假設：手續費 ${(s.costs.fee_rate * 100).toFixed(3)}%、滑價 ${(s.costs.slippage_rate * 100).toFixed(3)}%（單邊），資金費率每 8 小時 ${(s.costs.funding_rate_8h * 100).toFixed(3)}%。</p>`;
  $("#modal").hidden = false;
  $("#sig-chart").onclick = () => openChart(s.market, s.id);
}
$("#modal-close").onclick = () => { $("#modal").hidden = true; history.replaceState(null, "", location.pathname); };
$("#modal").onclick = (e) => { if (e.target.id === "modal") $("#modal-close").onclick(); };

function verdictTag(k) {
  const v = (state.overview.validation || {})[k];
  if (!v) return '<span class="tag be">尚未驗證</span>';
  const c = v === "通過" ? "tp2" : v === "未通過" ? "sl" : "to";
  return `<span class="tag ${c}">驗證：${esc(v)}</span>`;
}

function renderStrategySeg() {
  const ov = state.overview;
  const keys = [""].concat(ov.live_strategies || []);
  $("#strategy-seg").innerHTML = keys.map((k) => {
    const v = (ov.validation || {})[k];
    const mark = !k ? "" : v === "通過" ? " ✓" : v === "未通過" ? " ✗" : "";
    return `<button data-strategy="${k}" class="${k === state.strategy ? "on" : ""}">${k ? esc(ov.strategies[k]) + mark : "全部策略"}</button>`;
  }).join("");
  $("#strategy-seg").querySelectorAll("button").forEach((b) => b.onclick = () => { state.strategy = b.dataset.strategy; refresh(); });
}

function sgn(x, d = 1, unit = "%") { return x === null || x === undefined ? "—" : (x > 0 ? "+" : "") + x.toFixed(d) + unit; }
function statusClass(st) { return { "可交易機會": "go", "機會靠近": "near", "有分歧": "split", "位置不佳": "poor" }[st] || "wait"; }
function headline(pn) { return pn.headline || pn.status; }

function lsT(f, k) {  // I-035：附 24h 前的值與方向
  const b = f[k + "_24h"], t = f[k + "_trend"];
  return b && t ? `<span class="sm ${t === "加多" ? "pos" : t === "減多" ? "neg" : "mut"}" title="24 小時前 ${b.toFixed(2)}">（${t}）</span>` : "";
}
function vfLine(v) {  // I-033：只作顯示
  if (!v || !v.ratio) return "";
  const t = v.state === "accum" ? `<b class="warn-t">放量不漲（蓄勢）</b>` : v.state === "up" ? '<b class="pos">放量上漲</b>' : v.state === "down" ? '<b class="neg">放量下跌</b>' : "量能平常";
  return `<div class="q">最近一根 4H：${t}・量比 ${v.ratio}×（對前 20 小時）・漲跌 ${sgn(v.chg * 100, 2)} <span class="sm mut">只作參考</span></div>`;
}
function liqLine(l) {  // I-034：只作參考
  if (!l || !l.price) return "";
  const b = (x) => x ? `${fmtP(x.low)}～${fmtP(x.high)}（${sgn(x.dist * 100, 1)}，約 ${usd(x.usd)}）` : "—";
  return `<div class="q">估計爆倉密集帶：下方多單 ${b(l.below[0])}・上方空單 ${b(l.above[0])} <span class="sm mut">模型估算、假設槓桿分布，只作參考</span></div>`;
}
function flowBlock(f) {
  if (!f) return "";
  if (!f.available) return `<div class="m">${esc(f.note || "資金數據暫時無法取得")}</div>`;
  const p = (v) => v === null || v === undefined ? "—" : sgn(v * 100);
  const ratio = (v) => v === null || v === undefined ? "—" : v.toFixed(2);
  return `<div class="flow">
    <div><span>持倉量 3h／6h／24h</span><b>${p(f.oi_3h)}／${p(f.oi_6h)}／${p(f.oi_24h)}</b></div>
    <div><span>資金費率 3 天累計${f.funding_interval_h ? `（每 ${f.funding_interval_h}h 結算）` : ""}</span><b class="${f.funding_3d > 0.0015 ? "neg" : f.funding_3d < -0.0015 ? "pos" : ""}">${f.funding_3d === undefined ? "—" : sgn(f.funding_3d * 100, 3)}</b></div>
    ${f.funding_last_8h !== undefined ? `<div><span>最新費率（換算 8h／年化）</span><b>${sgn(f.funding_last_8h * 100, 4)}／${sgn(f.funding_apr * 100, 1)}</b></div>` : ""}
    <div><span>散戶多空比／大戶多空比</span><b>${ratio(f.retail_ls)}${lsT(f, "retail_ls")}／${ratio(f.top_ls)}${lsT(f, "top_ls")}</b></div>
    <div><span>主動買賣比（4h）</span><b>${ratio(f.taker_buy_ratio_4h)}</b></div>
  </div>`;
}

function stateCard(m) {
    const st = m.status || {};
    const pn = st.panel;
    if (!pn) return `<div class="st"><div class="h"><b>${esc(m.name)}${chartBtn(m.key)}</b><span class="badge wait">等待資料</span></div></div>`;
    const q = pn.quality || {};
    const zone = (z) => z ? `${num(z.low)}～${num(z.high)}` : "—";
    return `<div class="st">
      <div class="h"><b>${esc(m.name)}${chartBtn(m.key)}</b>${m.signal_off ? '<span class="tag to">只看盤・不發訊號</span>' : ""}<span class="badge ${statusClass(pn.status)}">${esc(headline(pn))}</span></div>
      <ul class="doors">${(pn.doors || []).map((d) => `<li class="${d.ok ? "ok" : "no"}"><i>${d.ok ? "✓" : "✗"}</i><b>${esc(d.name)}</b> ${esc(d.text)}</li>`).join("")}</ul>
      <div class="q">日線 ${esc(q.daily_bias || "—")}${q.against_daily ? '<span class="neg">（逆日線）</span>' : ""}・ADX ${q.adx ?? "—"}${q.adx >= 25 ? "（有趨勢）" : "（弱）"}・震盪指數 ${q.chop ?? "—"}${q.chop > 61.8 ? "（盤整）" : ""}・MACD ${esc(q.macd_hist || "—")}</div>
      <div class="q">最近支撐 ${zone(pn.support)}${pn.support ? `（距 ${pn.support.dist_atr} ATR）` : ""}・最近壓力 ${zone(pn.resistance)}${pn.resistance ? `（距 ${pn.resistance.dist_atr} ATR）` : ""}・ATR ${num(pn.atr)}</div>
      ${pn.zones ? `<details class="more"><summary>區間明細（${pn.zones.length} 個；4H 與日線擺動點聚類、資料期間高低點，必要時補整數關卡）</summary>
        <table class="tbl"><thead><tr><th>區間</th><th>距離</th><th>來源</th></tr></thead><tbody>${pn.zones.slice().reverse().map((z) =>
          `<tr><td>${num(z.low)}～${num(z.high)}</td><td class="${z.dist_atr > 0 ? "neg" : z.dist_atr < 0 ? "pos" : ""}">${z.dist_atr > 0 ? "上方 " + z.dist_atr : z.dist_atr < 0 ? "下方 " + (-z.dist_atr) : "價格所在"}${z.dist_atr ? " ATR" : ""}</td><td class="sm">${esc(z.sources.join("、"))}</td></tr>`).join("")}</tbody></table></details>` : ""}
      ${SHOW_R011 ? vfLine(st.volflat) + liqLine(st.liq) : ""}
      ${flowBlock(st.flow)}
    </div>`;
}
function renderStates() {
  $("#states").innerHTML = shownMarkets().filter((m) => m.kind !== "chart").map(stateCard).join("");
  bindChartBtns($("#states"));
}

function renderFlows(rows) {
  const out = (e) => {
    if (e.price_24h) return `${sgn((e.price_24h / e.price - 1) * 100, 2)}（24h）`;
    if (e.price_4h) return `${sgn((e.price_4h / e.price - 1) * 100, 2)}（4h）`;
    return '<span class="mut">追蹤中</span>';
  };
  $("#flows").innerHTML = "<thead><tr><th>時間</th><th>標的</th><th>事件</th><th>之後走勢</th><th>最大漲／跌</th></tr></thead><tbody>" +
    (rows.length ? rows.map((e) => `<tr title="${esc(e.reasons.join("\n"))}"><td>${tw(e.ts)}</td><td>${esc(marketName(e.market))}</td>
      <td class="${e.chased ? "mut" : e.direction === "LONG" ? "pos" : "neg"}">${esc(e.label)}<div class="sm">${esc(e.reasons[0] || "")}</div></td>
      <td>${out(e)}</td><td>${e.max_up_pct === null ? "—" : sgn(e.max_up_pct, 1) + "／" + sgn(e.max_down_pct, 1)}</td></tr>`).join("")
      : `<tr><td colspan="5" class="mut">${state.overview.demo ? "示範模式不抓資金數據" : "目前沒有超過門檻的資金異動"}</td></tr>`) + "</tbody>";
}

async function loadBacktest() {
  const { report: rep } = await getJSON("/api/backtest");
  const q = new URLSearchParams({ mode: "backtest" });
  if (state.market) q.set("market", state.market);
  const all = rep ? await getJSON("/api/summary?" + q) : null;
  let curve = all;
  if (rep && state.btStrategy) { q.set("strategy", state.btStrategy); curve = await getJSON("/api/summary?" + q); }
  renderValidation(rep, all, curve);
}

function renderValidation(rep, all, curve) {
  const hint = $("#bt-hint");
  $("#bt-body").hidden = !rep;
  if (!rep) { hint.textContent = "最近一次完成的回測是用舊規則版本跑的（或還沒跑過），所以這裡不顯示數字，「四道門新舊對照」也要用新版跑完才會出現。請按「執行回測」。"; return; }
  const mname = state.market ? marketName(state.market) : "全部市場";
  const scope = (rep.scope || rep.markets || []).map(marketName).join("、");
  hint.textContent = `本次回測幣種：${scope || "—"}（只影響回測；即時掃描、通知、模擬單的幣種不變）。下表：${mname}、整段期間（已扣手續費、滑價、資金費率；每筆倉位 ${posU()} U）。「結論」依你的規則：全部市場合計、扣成本後全期賺錢（至少 30 筆）就算通過。點一列看嚴格滾動檢驗的參考明細。`;
  const vt = (v) => `<span class="tag ${v === "通過" ? "tp2" : v === "未通過" ? "sl" : "to"}">${esc(v)}</span>`;
  const why = (d) => !d ? "" : d.checks.map((c) => {
    let val = "";
    if (c.key === "n_oos" || c.key === "n") val = `${c.value} 筆`;
    if (c.key === "segments") val = `${c.value} 段`;
    if (c.key === "recent" || c.key === "is_mean") val = c.value === null ? "沒有交易" : `平均 ${uR(c.value)}（${c.n} 筆）`;
    if (c.key === "se" || c.key === "oos_se") val = c.value === null ? "沒有交易" : `平均 ${uR(c.value)}，標準誤 ${c.se === null ? "—" : uR(c.se)} → 平均−標準誤 ${c.se === null ? "—" : uR(c.value - c.se)}`;
    if (c.key === "total") val = uR(c.value);
    return `<div class="${c.ok ? "pos" : "neg"}">${c.ok ? "✓" : "✗"} ${esc(c.label)}：${val}</div>`;
  }).join("") + (d.segments ? `<div class="sm">各段：${d.segments.map((g, i) => `${i + 1}（${tw(g.from, true).slice(0, 7)}起）<span class="${cls(g.avg)}">${g.avg === null ? "—" : uR(g.avg)}</span>／${g.n} 筆`).join("・")}</div>` : "");
  const by = (all && all.by_strategy) || {};
  $("#validation").innerHTML = "<thead><tr><th>策略／模型</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計損益</th><th>結論</th></tr></thead><tbody>" +
    rep.summary.map((x, i) => {
      const v = by[x.strategy] || {};
      const g = x.grades ? `<div class="sm">四道門：${Object.keys(x.grades).map((k) => { const y = x.grades[k]; return `${esc(k)} ${y.all.closed} 筆・平均 <span class="${cls(y.all.avg_r)}">${uR(y.all.avg_r)}</span>`; }).join("　")}</div>` : "";
      const mk = x.oos_markets && Object.keys(x.oos_markets).length ? `<div class="sm mut">最近 30% 各市場（參考）：${Object.entries(x.oos_markets).map(([k, m]) => `${esc(k)} <span class="${cls(m.avg)}">${uR(m.avg)}</span>（${m.n}）`).join("・")}</div>` : "";
      const sp = x.sl_pct;
      const sl = sp && sp.median !== null ? `<div class="sm">止損幅度（進場到 SL）中位數 ${sp.median}%，九成在 ${sp.p90}% 以內；各市場：${Object.entries(sp.markets).map(([k, v]) => `${esc(k)} ${v}%`).join("・")}</div>` : "";
      const cs = x.cost_split;
      const cost = cs ? `<div class="sm">每筆平均：未扣成本 <span class="${cls(cs.gross)}">${uR(cs.gross)}</span> − 成本 ${uR(cs.cost).replace("+", "")}（手續費 ${uR(cs.fee).replace("+", "")}、滑價 ${uR(cs.slip).replace("+", "")}、資金費率約 ${uR(cs.funding).replace("+", "")}，平均持有 ${cs.hold_h} 小時）＝ <span class="${cls(cs.net)}">${uR(cs.net)}</span>${cs.gross > 0 ? `；成本占未扣成本獲利 ${Math.round(cs.cost / cs.gross * 100)}%` : ""}</div>` : "";
      const ds = x.dist;
      const dist = ds ? `<div class="sm">單筆：賺的 ${ds.n_win} 筆，中位數 <span class="pos">${uR(ds.med_win)}</span>、最大 <span class="pos">${uR(ds.max_win)}</span>；賠的 ${ds.n_loss} 筆，中位數 <span class="neg">${uR(ds.med_loss)}</span>、最大 <span class="neg">${uR(ds.max_loss)}</span>（「平均每筆」是賺賠相抵後的平均，所以比單筆小很多）</div>` : "";
      const open = (state.btOpen || new Set()).has(x.strategy);
      const exp = (state.overview.experimental || []).includes(x.strategy) ? ' <span class="tag to">實驗・只回測</span>' : "";
      return `<tr data-row="${i}" data-k="${x.strategy}"><td>${open ? "▾" : "▸"} ${esc(x.strategy_name)}${exp} <span class="sm mut">${x.tf.toUpperCase()}</span></td><td>${v.closed ?? 0}</td><td>${pct(v.win_rate)}</td>
        <td class="${cls(v.avg_r)}">${uR(v.avg_r)}</td><td class="${cls(v.total_r)}"><b>${uR(v.total_r)}</b></td><td>${vt(x.verdict)}</td></tr>
        <tr class="sub" data-detail="${i}" ${open ? "" : "hidden"}><td colspan="6" class="sm"><div class="mut">結論「${esc(x.verdict)}」：你的規則是全期扣成本合計賺錢、而且至少 30 筆才算通過。以下是嚴格滾動檢驗，只當參考（${esc(x.strict_verdict || "—")}）：</div>${dist}${cost}${why(x.detail)}${g}${sl}${mk}</td></tr>`;
    }).join("") + "</tbody>";
  $("#validation").querySelectorAll("tr[data-row]").forEach((tr) => tr.onclick = () => {
    const d = $(`#validation tr[data-detail="${tr.dataset.row}"]`); d.hidden = !d.hidden;
    state.btOpen = state.btOpen || new Set();
    if (d.hidden) state.btOpen.delete(tr.dataset.k); else state.btOpen.add(tr.dataset.k);
    tr.firstElementChild.innerHTML = tr.firstElementChild.innerHTML.replace(d.hidden ? "▾" : "▸", d.hidden ? "▸" : "▾");
  });
  const keys = [""].concat(rep.summary.map((x) => x.strategy));
  const names = Object.fromEntries(rep.summary.map((x) => [x.strategy, x.strategy_name]));
  $("#bt-seg").innerHTML = keys.map((k) => `<button data-k="${k}" class="${k === (state.btStrategy || "") ? "on" : ""}">${k ? esc(names[k]) : "全部策略合計"}</button>`).join("");
  $("#bt-seg").querySelectorAll("button").forEach((b) => b.onclick = () => { state.btStrategy = b.dataset.k; loadBacktest(); });
  $("#bt-curve-note").textContent = `（${state.btStrategy ? names[state.btStrategy] : "全部策略合計"}・${mname}・已扣成本）`;
  const cs = curve ? curve.summary : { equity: [], monthly: [] };
  renderEquity(cs.equity || [], "#bt-equity");
  renderR013(rep.r013);
  renderR014(rep.r014);
  // 已定案的一次性對照（評分與 1H 確認 v0.4.39、TP1 出場比例 v0.4.49、MACD 最長持有 v0.4.50）：預設不顯示，回測仍照算
  $("#done-compares").hidden = !SHOW_DONE_COMPARES;
  if (SHOW_DONE_COMPARES) { renderStudies(rep.studies); renderCooldownCompare(rep.cooldown_compare); renderScoreCompare(rep.score_compare); renderTp1Compare(rep.tp1_compare); renderHoldCompare(rep.hold_compare); }
}

// 2026-12-10 使用者：已定案的對照表與歷次回測記錄不要顯示（回測照算、資料照存）
const SHOW_DONE_COMPARES = false;
const SHOW_RUN_HISTORY = false;
// 2026-12-11 使用者看完回測不採用放量不漲、爆倉密集帶：市場卡片與圖表都不顯示（後端照算，改 true 可再打開）
const SHOW_R011 = false;

function renderStudies(st) {  // R011：I-033 放量不漲、I-034 爆倉密集帶（只作參考）
  const p1 = (x) => x === null || x === undefined ? "—" : (x * 100).toFixed(2) + "%";
  const xx = (x) => x === null || x === undefined ? "—" : `<b class="${x >= 1.15 ? "pos" : x <= 0.9 ? "neg" : ""}">${x}×</b>`;
  if (!st) {
    $("#study-hint").textContent = "這次回測還沒有這兩項研究（v0.4.56 起才有），請再按一次「執行回測」。";
    ["#study-vf", "#study-vfsplit", "#study-liq"].forEach((k) => $(k).innerHTML = ""); return;
  }
  $("#study-hint").textContent = "放量不漲：4H 成交量 ≥ 前 5 根平均 1.6 倍、該根漲跌 ≤ ±2%。看之後 24 小時的波動是否比平常大（倍數 > 1 才有「蓄勢」意義），以及策略訊號前出現它時，交易是否比較好。爆倉密集帶：幣安只留 30 天持倉量歷史，樣本少；看最大的一帶是不是比另一側同距離的價位更常先被碰到（磁吸），碰到後是不是更常反轉 ≥1%。";
  const vf = st.volflat;
  $("#study-vf").innerHTML = vf ? "<thead><tr><th>市場</th><th>事件數</th><th>之後 24h 平均漲跌（絕對值）</th><th>對平常</th><th>之後 24h 高低區間</th><th>對平常</th><th>往上比例</th></tr></thead><tbody>" +
    vf.rows.concat([vf.total]).map((r) => `<tr${r.market === "合計" ? ' style="font-weight:600"' : ""}><td>${esc(r.market)}</td><td>${r.n}</td><td>${p1(r.abs)} <span class="sm mut">平常 ${p1(r.base_abs)}</span></td><td>${xx(r.abs_x)}</td><td>${p1(r.rng)} <span class="sm mut">平常 ${p1(r.base_rng)}</span></td><td>${xx(r.rng_x)}</td><td>${pct(r.up)}</td></tr>`).join("") + "</tbody>" : "";
  const sp = st.volflat_split || [];
  $("#study-vfsplit").innerHTML = sp.length ? "<thead><tr><th>策略・分組（4H）</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計</th></tr></thead><tbody>" +
    sp.map((r) => `<tr><td colspan="5" class="sm"><b>${esc(r.strategy_name)}</b></td></tr>` + Object.entries(r.groups).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td class="${cls(v.avg)}">${uR(v.avg)}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td></tr>`).join("")).join("") + "</tbody>" : "";
  const lq = st.liq;
  $("#study-liq").innerHTML = lq ? "<thead><tr><th>市場</th><th>樣本</th><th>密集帶先被碰到</th><th>對照價位先被碰到</th><th>都沒碰到</th><th>碰到後反轉：密集帶</th><th>碰到後反轉：對照</th></tr></thead><tbody>" +
    lq.rows.concat([lq.total]).map((r) => `<tr${r.market === "合計" ? ' style="font-weight:600"' : ""}><td>${esc(r.market)}</td><td>${r.n}</td><td>${pct(r.m_first_pct)}</td><td>${pct(r.c_first_pct)}</td><td>${r.n ? pct(r.none / r.n) : "—"}</td><td>${pct(r.m_rev_pct)} <span class="sm mut">${r.m_rev}/${r.m_touch}</span></td><td>${pct(r.c_rev_pct)} <span class="sm mut">${r.c_rev}/${r.c_touch}</span></td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="mut">爆倉密集帶驗證需要幣安持倉量歷史（示範模式或幣安連不上時沒有）。</td></tr></tbody>';
}

function renderCooldownCompare(rows) {  // 2026-12-11 朋友 WEI 建議：止損過的單一段時間內不要重複進場（只回測）
  const t = $("#coolcmp");
  $("#cool-hint").textContent = "只做回測對照，不影響上線規則。口徑與主回測相同：全部市場合計、每筆倉位 " + posU() + " U、已扣成本、止損 > 10% 的不做、同標的同策略一次一筆。「止損」＝整筆打到原始止損；TP1 後移保本被掃不算。「同策略同標的」＝同一個策略在這個幣止損後 N 小時內，這個策略在這個幣的新訊號不做；「同標的任何策略」＝這個幣任何策略止損後 N 小時內，四個策略在這個幣都不做。被擋掉＝因冷卻期沒做的訊號數。最大回撤＝依出場時間累計損益從高點回落最多的金額。";
  if (!rows || !rows.length) { t.innerHTML = '<tbody><tr><td class="mut">這次回測沒有冷卻期對照（v0.4.57 起才有），請再按一次「執行回測」。</td></tr></tbody>'; return; }
  t.innerHTML = "<thead><tr><th>方案</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計</th><th>最大回撤</th><th>被擋掉</th><th>止損筆數</th></tr></thead><tbody>" +
    rows.map((r) => `<tr><td colspan="8" class="sm"><b>${esc(r.strategy_name)}</b> <span class="mut">${r.tf.toUpperCase()}</span></td></tr>` +
      r.rows.map((v) => `<tr${v.hours === 0 ? ' style="font-weight:600"' : ""}><td>${esc(v.label)}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td class="${cls(v.avg)}">${uR(v.avg)}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td><td class="neg">${v.n ? uR(v.max_dd) : "—"}</td><td>${v.hours ? v.blocked : "—"}</td><td>${v.stops}</td></tr>`).join("")).join("") + "</tbody>";
}

function renderHoldCompare(rows) {
  const t = $("#holdcmp");
  $("#hold-hint").textContent = "只做回測對照，不影響上線規則。同一批訊號（止損 > 10% 的不算）、全部市場合計、每筆倉位 " + posU() + " U、已扣成本（含資金費率，持有越久越多）；只改「最長持有幾根 4H」，到期以最後一根收盤價平倉，TP1 一樣全部出場。「同標的一次一筆」＝與上線相同：前一筆還沒出場，同市場的新訊號不做，所以持有越久，被擋掉的訊號越多、筆數越少；「全部訊號各自算」＝不管重疊、每個訊號都算，才是完全同一批訊號的比較。";
  if (!rows || !rows.length) { t.innerHTML = '<tbody><tr><td class="mut">這次回測沒有持有時間對照（請再按一次「執行回測」）。</td></tr></tbody>'; return; }
  const mn = { one: "同標的一次一筆（與上線相同）", all: "全部訊號各自算（不管重疊）" };
  t.innerHTML = "<thead><tr><th>最長持有</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計</th><th>到期平倉</th><th>被擋掉</th><th>平均持有</th></tr></thead><tbody>" +
    rows.map((r) => `<tr><td colspan="8" class="sm"><b>${esc(r.strategy_name)}</b> <span class="mut">${r.tf.toUpperCase()}</span></td></tr>` +
      ["one", "all"].map((m) => `<tr><td colspan="8" class="sm mut">${mn[m]}</td></tr>` +
        r.modes[m].map((v) => `<tr${v.hold === r.live_hold ? ' style="font-weight:600"' : ""}><td>${v.hold} 根（約 ${v.days} 天）${v.hold === r.live_hold ? "（現行）" : ""}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td class="${cls(v.avg)}">${uR(v.avg)}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td><td>${v.timeout}</td><td>${m === "one" ? v.blocked : "—"}</td><td>${v.avg_hold_h === null ? "—" : (v.avg_hold_h / 24).toFixed(1) + " 天"}</td></tr>`).join("")).join("")).join("") + "</tbody>";
}

function renderTp1Compare(rows) {
  const t = $("#tp1cmp");
  $("#tp1-hint").textContent = "只做回測對照，不影響上線規則。每個策略用同一批交易、同一段 K 線，只改「碰到 TP1 時出幾成」；碰到 TP1 後剩下的部位止損都移到進場價，再等 TP2 或出場訊號（每個策略下方有寫）。沒碰到 TP1 的單每一列都一樣。全部市場合計、每筆倉位 " + posU() + " U、已扣成本。粗體＝目前上線規則。超級趨勢上線時另有「1H 確認＋分數≥90」門檻，這裡用全部訊號比較。";
  if (!rows || !rows.length || !rows[0].rest) { t.innerHTML = '<tbody><tr><td class="mut">這次回測沒有各策略的 TP1 比例對照（請再按一次「執行回測」）。</td></tr></tbody>'; return; }
  const ym = (ts) => { const d = new Date(ts * 1000); return d.getFullYear() + "/" + String(d.getMonth() + 1).padStart(2, "0"); };
  t.innerHTML = "<thead><tr><th>策略・TP1 出場比例</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計</th></tr></thead><tbody>" +
    rows.map((r) => `<tr><td colspan="5" class="sm"><b>${esc(r.strategy_name)}</b> <span class="mut">${r.tf.toUpperCase()}・${ym(r.from)}–${ym(r.to)}・${r.markets} 個市場・${r.tp1_hits} 筆到過 TP1・${esc(r.rest)}</span></td></tr>` +
      Object.entries(r.groups).map(([k, v]) => `<tr${k.includes("現行") ? ' style="font-weight:600"' : ""}><td>${esc(k)}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td class="${cls(v.avg)}">${uR(v.avg)}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td></tr>`).join("")).join("") + "</tbody>";
}



function renderStopCompare(rows) {
  const t = $("#stopcmp");
  if (!rows || !rows.length) { t.innerHTML = '<tbody><tr><td class="mut">這次回測沒有止損方案對照（請再按一次「執行回測」）。</td></tr></tbody>'; return; }
  const vt = (v) => `<span class="tag ${v === "通過" ? "tp2" : v === "未通過" ? "sl" : "to"}">${esc(v)}</span>`;
  t.innerHTML = "<thead><tr><th>策略・方案</th><th>筆數</th><th>勝率</th><th>到 TP1</th><th>平均每筆</th><th>合計</th><th>止損中位數／最大</th><th>結論</th></tr></thead><tbody>" +
    rows.map((r) => `<tr><td colspan="8" class="sm"><b>${esc(r.strategy_name)}</b> <span class="mut">${r.tf.toUpperCase()}</span></td></tr>` +
      Object.entries(r.variants).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td>${pct(v.tp1_rate)}</td><td class="${cls(v.avg_r)}">${uR(v.avg_r)}</td><td class="${cls(v.total_r)}">${uR(v.total_r)}</td><td>${v.sl_median ?? "—"}%／${v.sl_max ?? "—"}%</td><td>${vt(v.verdict)}</td></tr>`).join("")).join("") + "</tbody>";
}

function renderPrelaunch(pl) {
  const t = $("#prelaunch");
  if (!pl) { $("#pl-hint").textContent = "這次回測沒有新舊對照（請再按一次「執行回測」）。"; t.innerHTML = ""; return; }
  const live = state.overview.gates_live || "v1";
  $("#pl-hint").textContent = `目前通知與模擬單用的是${live === "v2" ? "新規則（gates-v2）" : "舊規則（gates-v1）；新規則只試算，看完這張表再決定是否切換"}。全部市場、全部策略合計，已扣成本。「波段」：同市場同方向、相隔 ${pl.wave_gap_days} 天內的訊號算同一波行情，會一起輸贏，所以不當獨立樣本；「波段 TP1 比例」以每一波為一個樣本。`;
  const row = (label, g, cls2 = "") => `<tr class="${cls2}"><td>${label}</td><td>${g.n}</td><td>${g.per_month}</td><td>${pct(g.tp1_rate)}</td><td>${pct(g.win_rate)}</td><td class="${cls(g.avg_r)}">${uR(g.avg_r)}</td><td>${g.waves}</td><td>${pct(g.wave_tp1_rate)}${g.wave_se === null ? "" : `<span class="sm mut"> ±${pct(g.wave_se)}</span>`}</td></tr>`;
  const dv = (d) => d.diff === null ? "樣本不足" : `A 比 B 高 ${(d.diff * 100).toFixed(1)} 個百分點（標準誤 ${(d.se * 100).toFixed(1)}）：${d.why}`;
  const v = pl.volume;
  t.innerHTML = "<thead><tr><th>規則・級別</th><th>訊號數</th><th>每月</th><th>到 TP1</th><th>勝率</th><th>平均每筆</th><th>波段數</th><th>波段 TP1 比例</th></tr></thead><tbody>" +
    row("<b>全部訊號</b>", pl.all) +
    `<tr><td colspan="8" class="sm"><b>改前（gates-v1）</b></td></tr>` +
    ["A", "B", "C"].map((k) => row(`改前 ${k} 級`, pl.v1[k])).join("") +
    `<tr><td colspan="8" class="sm"><b>改後（gates-v2）</b></td></tr>` +
    ["A", "B1", "B2", "C", "空間不足"].map((k) => row(`改後 ${k}${k === "空間不足" ? "" : " 級"}`, pl.v2[k])).join("") +
    `<tr><td colspan="8" class="sm"><b>單量（可通知的級別）</b></td></tr>` +
    row("改前 A＋B", v.v1_ab) + row("改後 A＋B1＋B2", v.v2_ab) +
    row("其中只靠日線區 1 ATR 才到位", v.wide_1atr) + row("其中屬於轉折初期", v.turning) +
    `<tr><td colspan="8" class="sm">A 與 B 差異　改前：${dv(pl.a_vs_b.v1)}<br>改後：${dv(pl.a_vs_b.v2)}<br><b>${esc(pl.suggestion)}</b></td></tr></tbody>`;
}

function renderScoreCompare(rows) {
  const t = $("#scorecmp");
  $("#sc-hint").textContent = "全部市場合計、每筆倉位 " + posU() + " U、已扣成本。粗體＝目前實際上線的規則（超級趨勢：1H 確認＋分數≥90；其他：全部訊號）。4H 分數：訊號收盤當下算（沒有 1H 確認，最高 89）；1H 確認版：下一根 1H 收盤要順向才進場，進場價改成那根 1H 收盤。回測沒有歷史資金費率、持倉量、多空比，這三項只在即時訊號計分，所以即時可能比回測更嚴。";
  if (!rows || !rows.length) { t.innerHTML = '<tbody><tr><td class="mut">這次回測沒有評分對照（請再按一次「執行回測」）。</td></tr></tbody>'; return; }
  t.innerHTML = "<thead><tr><th>策略・版本</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計</th></tr></thead><tbody>" +
    rows.map((r) => `<tr><td colspan="5" class="sm"><b>${esc(r.strategy_name)}</b></td></tr>` +
      Object.entries(r.groups).map(([k, v]) => `<tr${k === (r.live_group || "現行（全部）") ? ' style="font-weight:600"' : ""}><td>${esc(k)}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td class="${cls(v.avg)}">${uR(v.avg)}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td></tr>`).join("")).join("") + "</tbody>";
}

// R013（2026-12-13）三項都待使用者看完回測決定；判定無用的改 false 隱藏（後端照算）
const SHOW_R013_SCORE = false;   // I-041 計分卡：2026-12-26 JIM 決定隱藏（後端 /api/scorecard 保留，改 true 可還原）；2026-12-13 只留上線後實測（近 30 天／全期命中＋平均）；回測隨機基準、差距、超額、前後半段表都拿掉
const SHOW_R013_EXIT = true;     // I-042 提前出場對照
const SHOW_R013_IGNITE = false;  // I-043 雷達點火＋空頭擁擠：R016 歷年回測（446 幣 2023–2026）無優勢 → 2026-12-13 拿掉追蹤表，只留「已急拉・觀望不追高」標籤（後端照算）
function p1(x) { return x === null || x === undefined ? "—" : (x > 0 ? "+" : "") + (x * 100).toFixed(2) + "%"; }

function renderScorecard(d) {
  const sec = $("#scorecard").closest("section");
  sec.hidden = !SHOW_R013_SCORE;
  if (!SHOW_R013_SCORE) return;
  $("#score-hint").textContent = "上線後的模擬單（不含試驗組）；命中＝扣成本後賺錢的比例。";
  const g = (x) => x && x.n ? `${pct(x.hit_rate)} <span class="sm mut">${x.n} 筆・平均 <span class="${cls(x.avg)}">${uR(x.avg)}</span></span>` : '<span class="mut">0 筆</span>';
  $("#scorecard").innerHTML = "<thead><tr><th>策略</th><th>近 30 天命中</th><th>上線後全期命中</th></tr></thead><tbody>" +
    d.rows.map((x) => `<tr${x.strategy === "all" ? ' style="font-weight:600"' : ""}><td>${esc(x.strategy_name)}</td><td>${g(x.d30)}</td><td>${g(x.all)}</td></tr>`).join("") + "</tbody>";
}

function renderR013(r) {
  $("#r013-box").hidden = !SHOW_R013_EXIT;
  const none = '<tbody><tr><td class="mut">這次回測還沒有 R013 對照（v0.4.67 起才有），請再按一次「執行回測」。</td></tr></tbody>';
  const err = r && r.errors && r.errors.length ? `（計算錯誤：${esc(r.errors[0])}）` : "";
  // I-042 提前出場
  $("#r013-exit").closest(".panel").hidden = !SHOW_R013_EXIT;
  $("#r013-exit-hint").hidden = !SHOW_R013_EXIT;
  if (SHOW_R013_EXIT) {
    const ec = r && r.exit_compare;
    const half = ec && ec.mid ? `前半段＝${tw(ec.from, true).slice(0, 7)}～${tw(ec.mid, true).slice(0, 7)}，後半段＝${tw(ec.mid, true).slice(0, 7)}～${tw(ec.to, true).slice(0, 7)}。` : "";
    $("#r013-exit-hint").textContent = "同一批交易（現行實際規則、BTC／ETH／SOL），持倉期間每根 1H 收盤檢查狀態，觸發就在那根收盤全部出場（「有浮盈才出」＝當下有賺才出，沒賺照原規則，即原文的減倉止盈不追）；" + (ec && ec.desc ? `條件：針頂／針底＝${ec.desc.pin}；主動賣盤占優＝${ec.desc.taker}；爆量反向 K＝${ec.desc.dump}。` : "") + "其餘照原本的止損、TP、出場規則。已扣成本、每筆倉位 " + posU() + " U。幣安持倉量與多空比歷史只留約 30 天，原文的「持倉背離」「出貨風險（OI 增＋價跌）」無法回測歷年，改用價量替代的「爆量反向 K」。" + (ec && ec.taker_data === false ? "這次資料來源沒有主動買入量，「主動賣盤占優」不會觸發。" : "") + half + "提前出場筆數＝結果和現行不同的筆數。" + err;
    $("#r013-exit").innerHTML = !ec || !ec.rows || !ec.rows.length ? none :
      "<thead><tr><th>方案</th><th>筆數</th><th>勝率</th><th>平均每筆</th><th>合計</th><th>最大回撤</th><th>提前出場</th><th>前半段合計</th><th>後半段合計</th></tr></thead><tbody>" +
      ec.rows.map((b) => `<tr><td colspan="9" class="sm"><b>${esc(b.strategy_name)}</b></td></tr>` +
        b.rows.map((v) => `<tr${v.key === "base" ? ' style="font-weight:600"' : ""}><td>${esc(v.label)}</td><td>${v.n}</td><td>${pct(v.win_rate)}</td><td class="${cls(v.avg)}">${uR(v.avg)}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td><td class="neg">${v.n ? uR(v.max_dd) : "—"}</td><td>${v.key === "base" ? "—" : v.changed}</td><td class="${cls(v.h1_total)}">${v.h1_n ? uR(v.h1_total) : "—"} <span class="sm mut">${v.h1_n}</span></td><td class="${cls(v.h2_total)}">${v.h2_n ? uR(v.h2_total) : "—"} <span class="sm mut">${v.h2_n}</span></td></tr>`).join("")).join("") + "</tbody>";
  }
}

// R014（2026-12-13）交易分級回測：結果無效（不採用，見 R014 筆記），依使用者常設偏好隱藏；後端照算，改 true 可再打開
const SHOW_R014 = false;
function renderR014(r) {
  $("#r014-box").hidden = !SHOW_R014;
  if (!SHOW_R014) return;
  const err = r && r.errors && r.errors.length ? `（計算錯誤：${esc(r.errors[0])}）` : "";
  const half = r && r.mid ? `前半段＝${tw(r.from, true).slice(0, 7)}～${tw(r.mid, true).slice(0, 7)}，後半段＝${tw(r.mid, true).slice(0, 7)}～${tw(r.to, true).slice(0, 7)}。` : "";
  const eff = r && r.eff_src && r.eff_src.includes("wick") ? "部分資料沒有主動買入量，效率轉換改用 4H 反向影線 ≥40%。" : "";
  $("#r014-hint").textContent = "同一批交易（現行實際規則、BTC／ETH／SOL、1H 逐根重算、已扣成本、每筆倉位 " + posU() + " U），依三項對齊數分級：A+＝三項都有、A＝兩項、B＝一項、C＝零項。趨勢＝1H EMA20／50 與日線收盤對 EMA50 都同向；位置＝最近 3 根 4H 測試的價位 ±0.5 ATR 內有 ≥2 類理由（4H 水平、1H 水平、均線、斐波那契 0.5–0.618）；入場＝最後一根 1H 越過前 3 根高點（做空跌破低點）＋近 4 根 1H 主動買賣差由逆轉順（原文的訂單流吸收／效率轉換，我們沒有逐筆資料，這是替代）。前方空間＝到最近反向 4H 擺動點 ≥2R（只列參考，不算進分級）。有區分力＝A+／A 的每筆平均在全期、前半、後半都高於 B／C，且兩組各 ≥" + ((r && r.min_n) || 30) + " 筆。" + eff + half + err;
  if (!r || !r.rows || !r.rows.length) { $("#r014").innerHTML = '<tbody><tr><td class="mut">這次回測還沒有交易分級（v0.4.68 起才有），請再按一次「執行回測」。</td></tr></tbody>'; return; }
  const row = (label, v, bold) => `<tr${bold ? ' style="font-weight:600"' : ""}><td>${label}</td><td>${v.n}</td><td>${v.n ? pct(v.win_rate) : "—"}</td><td class="${cls(v.avg_r)}">${v.n ? v.avg_r.toFixed(2) + "R" : "—"}</td><td class="${cls(v.avg)}">${v.n ? uR(v.avg) : "—"}</td><td class="${cls(v.total)}">${v.n ? uR(v.total) : "—"}</td><td class="neg">${v.n ? uR(v.max_dd) : "—"}</td><td class="${cls(v.h1_total)}">${v.h1_n ? uR(v.h1_total) : "—"} <span class="sm mut">${v.h1_n}</span></td><td class="${cls(v.h2_total)}">${v.h2_n ? uR(v.h2_total) : "—"} <span class="sm mut">${v.h2_n}</span></td></tr>`;
  $("#r014").innerHTML = "<thead><tr><th>分級</th><th>筆數</th><th>勝率</th><th>平均 R</th><th>平均每筆</th><th>合計</th><th>最大回撤</th><th>前半段合計</th><th>後半段合計</th></tr></thead><tbody>" +
    r.rows.map((b) => `<tr><td colspan="9" class="sm"><b>${esc(b.strategy_name)}</b>　${b.separates ? '<span class="tag tp2">高低級有區分力</span>' : '<span class="tag to">分不出高低</span>'}</td></tr>` +
      row("全部（現行）", b.base, true) + b.grades.map((g) => row(g.key, g)).join("") +
      row("A+／A 合計", b.high) + row("B／C 合計", b.low) +
      (b.strategy === "all" ? b.items.map((it) => row(esc(it.label) + "：有", it.yes) + row(esc(it.label) + "：沒有", it.no)).join("") : "")).join("") + "</tbody>";
}

function rushTag(c) {
  // R016：點火（60 分鐘急拉放量）追進去沒有優勢，只提醒不要追，不當買點
  const ig = c.ignite_info;
  if (!ig || !ig.ignite) return "";
  return ` <span class="tag to" title="近 60 分鐘 ${sgn(ig.chg_1h * 100, 1)}、量 ${ig.vol_x.toFixed(1)} 倍。歷年回測追進去沒有優勢（24 小時中位數約 −6%），不當買點">已急拉・觀望不追高</span>`;
}

function igniteTags(c) {
  const ig = c.ignite_info, cr = c.crowd;
  let t = "";
  if (ig && ig.ignite) t += ` <span class="tag tp2">點火 ${sgn(ig.chg_1h * 100, 1)}・量 ${ig.vol_x.toFixed(1)}×</span>`;
  if (cr && cr.score >= 2) t += ` <span class="tag to" title="${esc(cr.items.join("；"))}">空頭擁擠 ${cr.score}/4</span>`;
  return t;
}

function renderIgnite(ig) {
  const box = [$("#ignite-hint"), $("#ignite-stats").closest(".panel"), $("#ignite-events").closest(".panel")];
  const h3 = $("#ignite-hint").previousElementSibling;
  box.concat([h3]).forEach((el) => el.hidden = !SHOW_R013_IGNITE);
  if (!SHOW_R013_IGNITE || !ig) return;
  const ru = ig.rules;
  $("#ignite-hint").textContent = `點火＝候選小幣 60 分鐘內漲 ≥ ${ru.chg * 100}%、且那一小時成交額 ≥ 前 7 天小時平均 ${ru.vol_x} 倍（同一幣相隔 1 小時以上才算新的一次）。空頭擁擠 4 項：資金費率（8 小時口徑）≤ ${(ru.funding * 100).toFixed(2)}%、溢價 ≤ ${(ru.premium * 100).toFixed(1)}%、大戶多空比 ≤ ${ru.top_ls}、持倉量 24h ≥ +${ru.oi_24h * 100}%；至少 ${ru.crowd_min} 項算「點火＋空頭擁擠」。幣安持倉量與多空比歷史只留約 30 天，無法回測歷年，所以只能從上線起往後累積樣本${ig.since ? "（" + tw(ig.since) + " 起）" : "（還沒有事件）"}。命中＝之後漲且扣來回成本仍賺；相對 BTC＝減同期 BTC 漲跌。價格為每輪雷達（約 15 分鐘）取樣，不是精確成交價。樣本夠多前不當作交易依據。`;
  const cell = (x) => x && x.n ? `${pct(x.hit)} <span class="sm mut">${x.n} 筆</span><div class="sm"><span class="${cls(x.avg)}">${p1(x.avg)}</span>・對 BTC <span class="${cls(x.ex_btc)}">${p1(x.ex_btc)}</span></div>` : '<span class="mut">—</span>';
  $("#ignite-stats").innerHTML = "<thead><tr><th>類型</th><th>事件數</th><th>1 小時後</th><th>4 小時後</th><th>24 小時後</th></tr></thead><tbody>" +
    ig.stats.map((x) => `<tr${x.kind === "all" ? ' style="font-weight:600"' : ""}><td>${esc(x.label)}</td><td>${x.n}</td><td>${cell(x.p1h)}</td><td>${cell(x.p4h)}</td><td>${cell(x.p24h)}</td></tr>`).join("") + "</tbody>";
  const ch = (e, k) => e[k] ? `<span class="${cls(e[k] / e.price - 1)}">${p1(e[k] / e.price - 1)}</span>` : '<span class="mut">—</span>';
  $("#ignite-events").innerHTML = "<thead><tr><th>時間</th><th>幣</th><th>點火</th><th>空頭擁擠</th><th>1h</th><th>4h</th><th>24h</th></tr></thead><tbody>" +
    (ig.events.length ? ig.events.map((e) => `<tr><td>${tw(e.ts)}</td><td><b>${esc(e.coin)}</b></td><td>${sgn(e.chg_1h * 100, 1)}・量 ${e.vol_x.toFixed(1)}×</td>
      <td>${e.crowd}/4<div class="sm mut">${esc((e.crowd_items || []).join("；"))}</div></td><td>${ch(e, "p1h")}</td><td>${ch(e, "p4h")}</td><td>${ch(e, "p24h")}</td></tr>`).join("")
      : '<tr><td colspan="7" class="mut">還沒有點火事件（每輪雷達檢查候選小幣）</td></tr>') + "</tbody>";
}

function usd(x) { return x === null || x === undefined ? "—" : x >= 1e9 ? "$" + (x / 1e9).toFixed(2) + "B" : x >= 1e6 ? "$" + (x / 1e6).toFixed(0) + "M" : "$" + (x / 1e3).toFixed(0) + "K"; }

function renderRadar(d) {
  const rd = d.radar;
  const wl = d.watchlist.length ? d.watchlist.join("、") : "（目前沒有）";
  if (!d.enabled) { $("#radar-hint").textContent = "小幣雷達已關閉（RADAR_ENABLED=0）。"; }
  if (!rd) {
    $("#radar-hint").textContent = `第一次掃描尚未完成（啟動後幾分鐘內）。自選小幣：${wl}。`;
    $("#radar").innerHTML = ""; $("#radar-light").innerHTML = ""; return;
  }
  const ru = rd.rules;
  $("#radar-hint").innerHTML = `${rd.demo ? '<b class="warn">示範資料。</b>' : ""}掃描時間 ${tw(rd.ts)}（每 ${Math.round(ru.interval_sec / 60)} 分鐘）・合格合約 ${rd.eligible} 個（上市滿 ${ru.min_age_days} 天、24h 成交額 ≥ ${usd(ru.min_turnover_usd)}）・顯示持倉量變化最大的 ${ru.max_coins} 個，前 ${ru.deep} 個看四道門。<br>
    自選小幣（完整跑策略與回測，顯示在上方分頁）：${esc(wl)}。要加幣請在主機 .env 設定 <code>WATCHLIST=PEPE,WIF,…</code> 後重啟。`;
  const p = (v) => v === null || v === undefined ? "—" : sgn(v * 100);
  const ratio = (v) => v === null || v === undefined ? "—" : v.toFixed(2);
  $("#radar").innerHTML = "<thead><tr><th>幣</th><th>價格／24h</th><th>成交額</th><th>持倉量 3h／24h</th><th>OI 倍數</th><th>資金費率</th><th>散戶／大戶多空</th><th>判讀</th></tr></thead><tbody>" +
    (rd.coins.length ? rd.coins.map((c) => {
      const pn = c.panel;
      const st = pn && pn.status ? `<span class="badge ${statusClass(pn.status)}">${esc(headline(pn))}</span>` : "";
      return `<tr><td><b>${esc(c.coin)}</b></td>
      <td>${num(c.price)}<div class="sm ${cls(c.change_24h_pct)}">${sgn(c.change_24h_pct, 1)}</div></td>
      <td>${usd(c.turnover_usd)}</td><td>${p(c.oi_3h)}／${p(c.oi_24h)}</td>
      <td>${c.oi_multiple ? c.oi_multiple.toFixed(2) + "×" : "—"}</td>
      <td class="${c.funding_last > 0.0005 ? "neg" : c.funding_last < -0.0005 ? "pos" : ""}">${c.funding_last === null || c.funding_last === undefined ? "—" : sgn(c.funding_last * 100, 4)}</td>
      <td>${ratio(c.retail_ls)}／${ratio(c.top_ls)}</td>
      <td>${c.chased ? '<span class="tag to">已大幅移動</span> ' : ""}${esc(c.quadrant || "")}${SHOW_R013_IGNITE ? igniteTags(c) : rushTag(c)}<div class="sm">${st}</div></td></tr>`;
    }).join("") : '<tr><td colspan="8" class="mut">沒有符合條件的幣</td></tr>') + "</tbody>";
  renderIgnite(d.ignite);
  const tracked = state.overview.markets.filter((m) => m.kind === "radar");
  $("#radar-tracked").innerHTML = tracked.length ? tracked.map(stateCard).join("") : '<p class="mut">目前沒有（雷達第一輪後自動加入）</p>';
  bindChartBtns($("#radar-tracked"));
  $("#radar-light").innerHTML = rd.light.length ? rd.light.map((x) =>
    `<span class="chip"><b>${esc(x.coin)}</b> <span class="${cls(x.change_24h_pct)}">${sgn(x.change_24h_pct, 1)}</span> ${x.flags.map(esc).join("・")}</span>`).join("")
    : '<span class="mut">目前沒有</span>';
}

const FEED_SEEN = "feedSeen", OPT_B = "optBrowser", OPT_S = "optSound";
// 使用者 2026-12-09：只分「通知／不通知」兩級。A、B1、B2（舊訊號的 A、B）通知；C、空間不足不通知
// 止損超過 10%（不管什麼幣）一律不通知、不開模擬單（使用者 2026-12-09）
const NOTIFY_GRADES = new Set(["A", "B1", "B2"]);
const MAX_STOP_PCT = 10;
function stopPct(x) { return x && x.entry && x.stop ? Math.abs(x.stop / x.entry - 1) * 100 : 0; }
// 使用者 2026-12-09（後）：符合策略就通知，不看四道門等級（等級只當標籤）；止損 > 10% 仍不通知
function gradeOn(g, x) { return !(x && stopPct(x) > MAX_STOP_PCT); }
function flowsOn() { return localStorage.getItem("optFlows") === "1"; }
// 只有回測「通過」的策略會跳通知、算未讀；其他（樣本不足的觀察策略）只列在通知中心
function stratOn(k) { return localStorage.getItem("optStrat:" + k) !== "0"; }
// 所有策略發訊號都通知（標示驗證等級）；可依等級與策略關掉
function feedVisible(x) { return x.type === "signal" ? (stratOn(x.strategy) && gradeOn(x.grade, x)) : flowsOn(); }
function notifiedOnce(x) {  // 同一則訊號只跳一次通知（重新整理、多個分頁也一樣）
  // 訊號以（市場、方向、策略、K 線時間）為鍵：同一根 K 線同一方向同一策略只通知一次
  const key = x.type === "signal" ? `s:${x.market}|${x.direction}|${x.strategy}|${x.bar_close_ts}` : "n:" + x.type + x.id, set = JSON.parse(localStorage.getItem("notified") || "[]");
  if (set.includes(key)) return false;
  set.push(key); localStorage.setItem("notified", JSON.stringify(set.slice(-300)));
  return true;
}
let feedItems = [], feedPrimed = false;
let BT_STATS = {};
function btLine(x, short) {
  const b = BT_STATS[x.strategy];
  if (!b) return short ? "" : '<div class="sm mut">回測：還沒有完成的回測</div>';
  const radar = (x.market_kind === "radar" || x.radar_paper) ? "（策略整體，非這個小幣）" : "";
  const t = `回測勝率 ${pct(b.win_rate)}・平均每筆 ${uR(b.avg_r)}（${b.n} 筆${radar}）`;
  return short ? t : `<div class="sm">${t}</div>`;
}
function feedText(x) {
  const dir = x.direction === "LONG" ? "多" : "空";
  const ev = x.verdict === "通過" ? "驗證通過" : "可觀察";
  return x.type === "signal" ? `做${dir}｜${x.market_name}｜${(x.tf || "").toUpperCase()}｜${x.title}（${ev}）\n${planText(x)}\n${btLine(x, true)}` : `${x.market_name}｜資金異動｜${x.title}`;
}
function beep() {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.frequency.value = 880; g.gain.value = 0.08; o.connect(g); g.connect(ctx.destination);
    o.start(); o.stop(ctx.currentTime + 0.25);
  } catch (e) { /* 不支援就略過 */ }
}
async function pollFeed() {
  try {
    const d = await getJSON("/api/feed?limit=60");
    const seen = +(localStorage.getItem(FEED_SEEN) || 0);
    const prevTop = feedItems.length ? feedItems[0].ts : null;
    feedItems = d.items; BT_STATS = d.bt_stats || {};
    const unread = feedItems.filter((x) => x.ts > seen && feedVisible(x)).length;
    $("#bell-n").hidden = unread === 0; $("#bell-n").textContent = unread > 99 ? "99+" : unread;
    if (feedPrimed && prevTop !== null) {
      const fresh = feedItems.filter((x) => x.ts > prevTop && feedVisible(x) && notifiedOnce(x));
      if (fresh.length) {
        if (localStorage.getItem(OPT_S) === "1") beep();
        if (localStorage.getItem(OPT_B) === "1" && "Notification" in window && Notification.permission === "granted") {
          fresh.slice(0, 3).forEach((x) => new Notification("交易情報站", { body: feedText(x), tag: x.type + x.id }));
        }
      }
    }
    feedPrimed = true;
    if (!$("#inbox").hidden) renderFeed();
  } catch (e) { /* 下次再試 */ }
}
function renderFeed() {
  const seen = +(localStorage.getItem(FEED_SEEN) || 0);
  const shown = feedItems.filter(feedVisible), hidden = feedItems.length - shown.length;
  $("#feed-list").innerHTML = (hidden ? `<p class="sm" style="padding:6px 12px">已依通知設定隱藏 ${hidden} 則</p>` : "") + (shown.length ? shown.map((x) => {
    const dir = x.direction === "LONG" ? "pos" : "neg";
    const tags = x.type === "signal"
      ? `${evidenceTag(x.verdict, x.strategy)}<span class="tag">${esc((x.tf || "").toUpperCase())}</span>${x.late ? '<span class="tag late">遲到</span>' : ""}${gradeTag(x.grade, x)}${confTag(x)}${paperTag(x)}`
      : (x.chased ? '<span class="tag to">已大幅移動</span>' : '<span class="tag open">資金異動</span>');
    const body = x.type === "signal" ? `${planText(x)}${x.status === "CLOSED" ? "・結果 " + money(x.net_r) : ""}` : esc(x.detail || "");
    return `<div class="fi ${x.ts > seen ? "new" : ""}" ${x.type === "signal" ? `data-id="${x.id}"` : ""}>
      <div><span class="${dir}">${x.type === "signal" ? (x.direction === "LONG" ? "做多" : "做空") : "●"}</span> <b>${esc(x.market_name)}</b> ${esc(x.title)} ${tags}</div>
      <div class="sm">${tw(x.ts)}・${body}</div>${x.type === "signal" ? btLine(x) : ""}</div>`;
  }).join("") : '<p class="mut" style="padding:12px">目前沒有通知。符合策略的新訊號（止損 ≤ 10%）會出現在這裡。</p>');
  $("#feed-list").querySelectorAll(".fi[data-id]").forEach((d) => d.onclick = () => { $("#inbox").hidden = true; openSignal(d.dataset.id); });
}
// ✉️ 通知訊息（已發出的通知清單）；🔔 只放設定
$("#msgs").onclick = () => {
  const f = $("#inbox"); f.hidden = !f.hidden; $("#feed").hidden = true;
  if (!f.hidden) { renderFeed(); localStorage.setItem(FEED_SEEN, String(Math.floor(Date.now() / 1000))); $("#bell-n").hidden = true; }
};
$("#bell").onclick = () => { const f = $("#feed"); f.hidden = !f.hidden; $("#inbox").hidden = true; };
$("#inbox-close").onclick = () => { $("#inbox").hidden = true; };
$("#feed-close").onclick = () => { $("#feed").hidden = true; };
$("#opt-browser").checked = localStorage.getItem(OPT_B) === "1";
$("#opt-sound").checked = localStorage.getItem(OPT_S) === "1";
$("#opt-flows").checked = flowsOn();
$("#opt-flows").onchange = (e) => { localStorage.setItem("optFlows", e.target.checked ? "1" : "0"); renderFeed(); pollFeed(); renderChannels(); };
function renderStratOpts() {
  const ov = state.overview; if (!ov) return;
  const keys = (ov.live_strategies || []);
  $("#opt-strats").innerHTML = keys.map((k) => `<label><input type="checkbox" data-k="${k}" ${stratOn(k) ? "checked" : ""}> ${esc(ov.strategies[k] || k)}</label>`).join(" ");
  $("#opt-strats").querySelectorAll("input").forEach((el) => el.onchange = (e) => { localStorage.setItem("optStrat:" + el.dataset.k, e.target.checked ? "1" : "0"); renderFeed(); pollFeed(); });
}
$("#opt-browser").onchange = async (e) => {
  if (e.target.checked && "Notification" in window && Notification.permission !== "granted") {
    const p = await Notification.requestPermission();
    if (p !== "granted") { e.target.checked = false; }
  }
  localStorage.setItem(OPT_B, e.target.checked ? "1" : "0"); renderChannels();
};
$("#opt-sound").onchange = (e) => { localStorage.setItem(OPT_S, e.target.checked ? "1" : "0"); if (e.target.checked) beep(); renderChannels(); };
function renderChannels() {
  const ch = state.overview?.channels; if (!ch) return;
  const b = localStorage.getItem(OPT_B) === "1" ? "開" : "關", snd = localStorage.getItem(OPT_S) === "1" ? "開" : "關";
  const gs = "符合策略就通知（不限四道門等級；止損 > 10% 不通知）";
  $("#channels").textContent = `通知管道：網頁通知中心 ${ch.web}・瀏覽器通知 ${b}・提示音 ${snd}・Telegram ${ch.telegram}・通知等級 ${gs}・資金異動通知 ${flowsOn() ? "開" : "關"}`;
}

function syncAcct() {
  $("#pos-u").value = posU();
  $("#risk-u").textContent = "（固定名目、不加槓桿；虧損多少看止損距離，止損上限 10%＝每筆最多虧約 " + (posU() * 0.1).toLocaleString("en-US") + " U）";
}
$("#pos-u").onchange = (e) => { if (+e.target.value > 0) localStorage.setItem("posU", e.target.value); refresh(); };

function renderHealth(h) {  // I-032 資料新鮮度
  const el = $("#health");
  if (!h) { el.innerHTML = ""; return; }
  const bad = h.checks.filter((c) => c.status !== "ok");
  const col = h.status === "ok" ? "pos" : h.status === "warn" ? "warn-t" : "neg";
  const icon = (st) => st === "ok" ? "✓" : st === "warn" ? "⚠️" : "❌";
  el.innerHTML = `<details class="more"><summary>資料狀態：<b class="${col}">${esc(h.label)}</b>${bad.length ? `（${bad.length} 項：${esc(bad.slice(0, 3).map((c) => c.label).join("、"))}${bad.length > 3 ? "…" : ""}）` : ""}</summary>
    <div class="sm">${h.checks.map((c) => `<div>${icon(c.status)} ${esc(c.label)}：${esc(c.msg)}</div>`).join("")}</div></details>`;
}

function renderStatic() {
  const ov = state.overview;
  syncAcct();
  renderChannels();
  $("#demo-banner").hidden = !ov.demo;
  renderDeploy(ov);
  $("#status-line").textContent = `${ov.timeframe.toUpperCase()} K 線・最近掃描 ${tw(ov.last_scan)}（台灣時間）・來源順序 ${ov.sources.join(" → ")}`;
  renderHealth(ov.health);
  $("#rules").innerHTML = `
    <h3>策略（每個指標只負責一件事）</h3>
    <ul>
      <li><b>Vegas 隧道回踩</b>：方向看 EMA144/169 隧道與 EMA576/676 的排列；位置是價格回踩隧道後收盤站回；止損依訊號 K 線長度用 1 或 2 倍 ATR（超過 2 ATR 不進場）；獲利達到 1 倍風險（例如風險 10 U 時賺 10 U）先出 70%、止損移到進場價，其餘 30% 在 3 倍風險、保本或 60 根 K 線到期出場；同段趨勢最多 2 次。</li>
      <li><b>MACD 柱背離</b>：零軸下柱子波谷一次比一次淺（每次至少縮小 20%）且價格創新低（頂背離相反），波谷後第 2 根縮短的柱子收盤確認；止損為確認 K 線極值外加 1 ATR；獲利達 1.1 倍風險時全部出場。</li>
      <li><b>Vegas＋量能出場</b>：進場同 Vegas；收盤跌破（做空為站上）隧道時，若成交量 ≥ 20 根均量 3 倍立即出場，否則給 6 根 K 線緩衝再出場。</li>
      <li><b>SuperTrend 趨勢</b>：ATR10×2.5 翻轉、翻轉 K 線本身同向、震盪指數 ≤ 61.8（不在盤整）才進場；止損為 SuperTrend 線，反向翻轉時收盤出場。</li>
      <li><b>ADX＋隨機 RSI（1 小時，只做回測）</b>：4 小時 EMA200 定方向、ADX ≥ 50、隨機 RSI 從 20 以下金叉（做空相反）；獲利 1 倍風險出 70%、2 倍風險出完。</li>
    </ul>
    <h3>你的六大交易模型（A～F，R009）</h3>
    <ul>
      <li>共同規則：擺動點要等右邊 3 根 K 線收完才算數；「有效反應」＝碰到關鍵位（0.25 ATR 內）後收盤回到內側，且是收針（影線 ≥ 2 倍實體）、吞沒或假突破收回；止損在關鍵位或反應 K 線外側再加 0.2 ATR；風險超過 3 ATR 不做；最近的目標（前高／前低、下一個關鍵位、型態推算）獲利不到 1 倍風險就不進場；有兩個目標時 TP1 出 70%、止損移到進場價，其餘 30% 到 TP2（2026-12-10 起，原為一半）。</li>
      <li><b>A 日線支撐阻力</b>：日線擺動高低點當關鍵位，4 小時 K 線碰到並有效反應。</li>
      <li><b>B 趨勢線第三點</b>：最近兩個墊高的低點（或降低的高點）連線、之後收盤未破線，第三次碰線並有效反應。</li>
      <li><b>C 水平二測</b>：5～60 根前的擺動高／低點，中間至少回落 1 ATR，再次測試同一水平（0.3 ATR 內）並受阻或假突破收回。</li>
      <li><b>D 圖表結構</b>：雙頂／雙底、頭肩頂／頭肩底；第一根收盤破頸線且成交量 ≥ 1.2 倍均量才進場；目標含型態高度推算。三角形太主觀，暫不做；旗形歸 F。</li>
      <li><b>E 震盪區間</b>：ADX ≤ 20、震盪指數 ≥ 55，上下沿各至少 2 個擺動點；碰邊界有效反應，目標中軸、對側邊界；突破後不追。</li>
      <li><b>F 單邊趨勢延續</b>：EMA50 與 EMA200 同向且高低點墊高（或降低），6～20 根窄幅整理（≤ 2.5 ATR）後收盤順勢突破，K 線不超過 2 ATR。</li>
    </ul>
    <h3>市場狀態（四道門）</h3>
    <ul>
      <li>門 1 週期：4 小時決策、日線看環境；門 2 趨勢：高低點結構與 Vegas 排列，兩者衝突時標「有分歧」；門 3 關鍵位：用擺動高低點畫出支撐／壓力區，價格在 0.5 ATR 內才算到位；門 4 訊號：上述策略在最近幾根 K 線有訊號。</li>
      <li>四道門全過（方向明確、已到關鍵位、最近一根有同向訊號）才叫「可交易機會」；有訊號但不在關鍵位 =「位置不佳」；已到關鍵位但還沒訊號 =「機會靠近」；方向明確但沒到關鍵位 =「等待進場位」；結構與 Vegas 衝突 =「有分歧，觀望」；都沒方向 =「無明確方向」。訊號發布時會分級：A 級＝趨勢一致且在關鍵位；B 級＝其中一項不符（標「B 級・觀察」）；C 級＝兩項都不符。通知面板可勾選要收哪幾級，預設 A、B 開、C 關（記在你的瀏覽器）。指標（ADX、震盪指數、MACD）只做過濾參考，不單獨產生訊號。</li>
    </ul>
    <h3>資金異動</h3>
    <ul>
      <li>資料來自幣安合約公開數據：持倉量（OI）、資金費率、散戶與大戶多空比、主動買賣比。</li>
      <li>加密貨幣 OI 3 小時變動 ≥ 5% 或 24 小時 ≥ 15%（黃金、原油只看圖表，不做異動事件）記為事件；依價格與 OI 方向分為新多單進場、新空單進場、空單回補、多單平倉。資金費率 3 天累計超過 ±0.15% 標示擁擠；「3 天」按時間取資料，各幣結算週期（1／4／8 小時）不同，單次費率換算成 8 小時口徑再比較與評分。多空比附 24 小時前的值，標「加多／減多／持平」（變化 ≥ 5%）。</li>
      <li>24 小時已大幅移動的事件標「已大幅移動」，避免追高殺低；每個事件都追蹤之後 4／24 小時價格，檢驗它到底有沒有用。</li>
    </ul>
    <h3>統計口徑</h3>
    <ul>
      <li>只用已收盤 K 線；進場、止損、目標在發布時鎖定。</li>
      <li>同一市場同一策略同時只持有一筆。</li>
      <li>同一根 K 線同時碰到止損與目標時，無法判斷先後，一律算止損。</li>
      <li>損益已扣手續費 ${(ov.costs.fee_rate * 100).toFixed(3)}%、滑價 ${(ov.costs.slippage_rate * 100).toFixed(3)}%（進出各一次）與資金費率每 8 小時 ${(ov.costs.funding_rate_8h * 100).toFixed(3)}%。</li>
      <li>「即時」只計入上線後 K 線收盤 15 分鐘內偵測到的訊號；「歷史回測」僅供參考。</li>
    </ul>`;
  $("#foot").innerHTML = `版本 ${esc(ov.version)}・資料來自交易所公開 API${ov.demo ? "（目前為示範資料）" : ""}`;
}

async function refresh() {
  try {
    state.overview = await getJSON("/api/overview");
    renderStatic(); renderTabs(); renderStratOpts();
    const radarMode = state.market === "RADAR";
    document.body.classList.toggle("radar-mode", radarMode);
    getJSON("/api/flows" + (state.market ? "?market=" + state.market : "")).then((d) => renderFlows(d.flows)).catch(() => {});
    if (radarMode) { getJSON("/api/radar").then(renderRadar).catch(() => {}); return; }
    renderStrip(); renderStrategySeg(); renderStates();
    refreshQuotes().catch(() => {});
    refreshOpen().catch(() => {});
    refreshTrade();
    loadBacktest().catch(() => {});
    if (SHOW_R013_SCORE) getJSON("/api/scorecard").then(renderScorecard).catch(() => {});
    $("#run-history").hidden = !SHOW_RUN_HISTORY;
    if (SHOW_RUN_HISTORY) getJSON("/api/backtest/runs").then((d) => renderRuns(d.runs)).catch(() => {});
    const q = new URLSearchParams({ mode: "live" });
    if (state.market) q.set("market", state.market);
    if (state.strategy) q.set("strategy", state.strategy);
    renderSummary(await getJSON("/api/summary?" + q));
  } catch (e) {
    $("#status-line").textContent = "無法連線到伺服器，稍後自動重試（" + e.message + "）";
  }
}

pollBt().then(() => refresh()).then(() => { const m = location.hash.match(/^#signal-(\d+)$/); if (m) openSignal(m[1]); const cm = location.hash.match(/^#chart-(.+)$/); if (cm) openChart(decodeURIComponent(cm[1])); pollFeed(); });
setInterval(refresh, 60000);

// 自動下單（使用者 2026-12-19）：狀態、跳過原因、開關（管理密碼存在這台瀏覽器）
const TRADE_ST = { OPEN: "持倉中", CLOSED: "已出場", SKIPPED: "跳過", ERROR: "錯誤" };
const intU = (x) => Math.round(+x || 0).toLocaleString("en-US");
const signU = (x) => (x > 0 ? "+" : "") + x.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " U";
// 實單損益（JIM 2026-12-22）：持倉中＝即時浮動（5 秒更新），已出場＝幣安實際損益
function tradePnl(x) {
  // 跳過的單（JIM 2026-12-24）：同一訊號模擬單的最後結果，不是真的賺賠
  if (x.sim_status === "OPEN") return '<span class="mut">進行中</span>' + (x.sim_tp1_u === undefined ? "" :
    `<div class="sm">TP1 已實現 <span class="${cls(x.sim_tp1_u)}">${signU(x.sim_tp1_u)}</span></div><div class="sm">模擬，以 ${intU(x.sim_size_u)} U 倉位計</div>`);
  if (x.sim_status === "MISSING") return '<span class="mut">找不到模擬單</span>';
  if (x.sim_status === "INVALID") return '<span class="mut">沒有結果</span>';
  if (x.sim_status === "CLOSED") return `<span class="${cls(x.sim_u)}">${signU(x.sim_u)}</span><div class="sm">模擬，以 ${intU(x.sim_size_u)} U 倉位計</div>`;
  if (x.status !== "OPEN") return x.pnl_u === null || x.pnl_u === undefined ? "" : `<span class="${cls(x.pnl_u)}">${signU(x.pnl_u)}</span>`;
  const has = (v) => v !== null && v !== undefined;
  const real = !has(x.realized_u) ? "" : `<div class="sm" title="已平倉損益＋手續費＋資金費，和幣安 App 的已實現盈虧同算法">已實現 <span class="${cls(x.realized_u)}">${signU(x.realized_u)}</span></div>` +
    (has(x.float_u) ? `<div class="sm">合計 <span class="${cls(x.float_u + x.realized_u)}">${signU(x.float_u + x.realized_u)}</span></div>` : "");
  if (x.left === 0) return '<span class="mut">已平倉，結算中</span>' + real;
  if (!has(x.float_u)) return '<span class="mut">等待報價</span>' + real;
  return `<span class="${cls(x.float_u)}" title="幣安的未實現盈虧（標記價）；% 是保證金收益率，和幣安 App 相同">${signU(x.float_u)}</span> <span class="tag open">浮動</span>` +
    `<div class="sm"><span class="${cls(x.float_pct)}">${fpct(x.float_pct)}</span></div>${real}`;
}
function renderTrade(d) {
  const s = d && d.summary;
  $("#trade-sec").hidden = !s || (!s.enabled && !(d.rows || []).length);
  if (!s) return;
  const env = s.env === "live" ? "<b class=\"neg\">正式盤</b>" : "測試網";
  const st = s.active ? "<b class=\"pos\">運作中</b>" : "<b class=\"neg\">停止</b>（" + esc(s.blocked || "") + "）";
  $("#trade-head").innerHTML = `${env}｜${st}<br>每筆保證金 ${intU(s.margin_u)} U × ${s.leverage} 倍（${esc(s.margin_mode || "逐倉")}，名目 ${intU(s.notional_u)} U）｜` +
    `持倉 ${s.open}/${s.max_positions}｜今天已實現 <span class="${cls(s.today_pnl_u)}">${num(s.today_pnl_u)} U</span>（虧損上限 ${intU(s.daily_loss_u)} U，只算整筆結束的單${s.radar ? "；主幣小幣合計" : ""}）｜` +
    `${s.radar ? `雷達小幣只下 ${(s.radar_strategy_names || []).map(esc).join("、")}、只做空、TP1 出 70%（每筆 ${intU(s.radar_margin_u)} U × ${s.leverage} 倍）｜` : "只下主幣｜"}止損 ≤ ${s.hard_stop_pct ?? 10}%（超過 ${s.max_stop_pct}% 倉位減半）｜資金費率反向上限${s.radar ? "：主幣" : ""} ${(s.funding_max * 100).toFixed(2)}%${s.radar ? `、小幣 ${((s.radar_funding_max ?? s.funding_max) * 100).toFixed(2)}%` : ""}（8h）${s.radar ? `｜每小時結算的幣：主幣不做、小幣費率不分方向上限 ±${((s.radar_1h_funding_max ?? 0.00015) * 100).toFixed(3)}%（每小時單次）` : "｜不做每小時結算的幣"}｜共振：主幣 ≥ ${s.min_mtf}/4${s.radar ? (s.radar_min_mtf > 0 ? `、小幣 ≥ ${s.radar_min_mtf}/4` : "、小幣不看幾個同向") : ""}${s.skip_adverse ? "；標示不利都不下" : ""}${s.core_weekend_pause ? "｜主幣週末不開單（週六 08:00～週一 05:00）" : ""}`;
  // 兩個總盈虧（JIM 2026-12-27）：全部訊號的模擬結果 vs 真的成交的單
  const tt = d.totals;
  const cnt = (o, w) => `已結束 ${o.n} 筆${o.tp1 ? `、已到 TP1 ${o.tp1} 筆（先算 TP1 部分）` : ""}${o.open ? `（${w} ${o.open} 筆未計）` : ""}`;
  // 小幣舊單不列在下表（JIM 2026-12-31「網頁只留主幣」），但總計照算，寫明含多少
  const altTxt = (o) => o.alt_n ? `<br>含已隱藏的舊規則小幣 ${o.alt_n} 筆，合計 ${signU(o.alt_u)}` : "";
  $("#trade-totals").innerHTML = !tt ? "" : [
    card("全部模擬單總盈虧", tt.all.n + tt.all.tp1 ? signU(tt.all.u) : "—", `做到＋跳過，${cnt(tt.all, "進行中")}<br>模擬結果，按實單倉位換算${altTxt(tt.all)}`, cls(tt.all.u)),
    card("有做到的單總盈虧", tt.done.n + tt.done.tp1 ? signU(tt.done.u) : "—", `真的成交，${cnt(tt.done, "持倉中")}<br>幣安實際損益，已扣手續費、不含資金費${tt.done.unknown ? `<br>另有 ${tt.done.unknown} 筆查不到損益，未計入` : ""}${altTxt(tt.done)}`, cls(tt.done.u)),
  ].join("");
  $("#trade-ctl").hidden = !s.web_toggle;
  const tok = $("#trade-token"); if (!tok.value) tok.value = localStorage.getItem("tradeToken") || "";
  const rows = (d.rows || []).map((x) => {
    return `<tr><td>${esc(x.market)}</td><td>${x.direction === "LONG" ? "多" : "空"}</td><td>${tradePnl(x)}</td>` +
      `<td>${x.price ? `<span class="${cls(x.float_pct)}">${num(x.price)}</span>` : "—"}</td><td>${x.entry ? num(x.entry) : "—"}</td>` +
      `<td>${TRADE_ST[x.status] || esc(x.status)}</td><td>${tw(x.created_at)}</td><td class="sm">${esc(x.reason || "")}</td></tr>`;
  }).join("");
  $("#trade-rows").innerHTML = rows ? "<thead><tr><th>市場</th><th>方向</th><th>損益</th><th>現價</th><th>成交價</th><th>狀態</th><th>時間</th><th>說明</th></tr></thead><tbody>" + rows + "</tbody>"
    : "<tbody><tr><td class=\"mut\">還沒有下單紀錄</td></tr></tbody>";
}
async function tradePost(url) {
  const t = $("#trade-token").value.trim();
  localStorage.setItem("tradeToken", t);
  const res = await fetch(url, { method: "POST", headers: { "X-Admin-Token": t } });
  const j = await res.json().catch(() => ({}));
  $("#trade-msg").textContent = res.ok ? "已更新" : (j.detail || "失敗 " + res.status);
  getJSON("/api/trade").then(renderTrade).catch(() => {});
}
$("#trade-on").addEventListener("click", () => tradePost("/api/trade/switch?on=true"));
$("#trade-off").addEventListener("click", () => tradePost("/api/trade/switch?on=false"));
$("#trade-close").addEventListener("click", () => tradePost("/api/trade/close-all"));
const refreshTrade = () => getJSON("/api/trade").then(renderTrade).catch(() => {});
setInterval(() => { if (!document.hidden) { refreshOpen().catch(() => {}); refreshTrade(); refreshQuotes().catch(() => {}); } }, 5000);  // v0.4.126：現價 15 秒 → 5 秒
document.addEventListener("visibilitychange", () => { if (!document.hidden) { refreshOpen().catch(() => {}); refreshTrade(); refreshQuotes().catch(() => {}); } });  // 切回頁面立刻更新現價
setInterval(pollFeed, 60000);

// ---------------------------------------------------------------- 幣種圖表頁
const CV = { market: null, tf: localStorage.getItem("chartTf") || "4h", bars: +(localStorage.getItem("chartBars") || (window.innerWidth < 600 ? 120 : 180)), data: null, sel: null, hover: null, timer: null };
function chartBtn(key) { return `<button class="chart-btn" data-chart="${esc(key)}" title="看圖表">📈 圖表</button>`; }
function bindChartBtns(root) {
  (root || document).querySelectorAll("[data-chart]").forEach((b) => b.onclick = (e) => { e.stopPropagation(); openChart(b.dataset.chart); });
}
async function openChart(market, sigId) {
  CV.market = market; CV.sel = sigId ? +sigId : null; CV.hover = null;
  $("#modal").hidden = true;
  $("#chartview").hidden = false;
  document.body.style.overflow = "hidden";
  history.replaceState(null, "", `#chart-${market}`);
  await loadChart();
}
function closeChart() {
  $("#chartview").hidden = true; document.body.style.overflow = "";
  clearInterval(CV.timer); history.replaceState(null, "", location.pathname);
}
async function loadChart() {
  $("#cv-title").textContent = marketName(CV.market);
  $("#cv-tf").innerHTML = [["1h", "1小時"], ["4h", "4小時"], ["1d", "日線"]].map(([k, n]) => `<button data-tf="${k}" class="${k === CV.tf ? "on" : ""}">${n}</button>`).join("");
  $("#cv-tf").querySelectorAll("button").forEach((b) => b.onclick = () => { CV.tf = b.dataset.tf; localStorage.setItem("chartTf", CV.tf); loadChart(); });
  $("#cv-main").innerHTML = '<text x="20" y="40" fill="#8b98a5" font-size="14">載入中…</text>';
  try {
    CV.data = await getJSON(`/api/chart/${encodeURIComponent(CV.market)}?tf=${CV.tf}&bars=${CV.bars}`);
  } catch (e) { $("#cv-main").innerHTML = `<text x="20" y="40" fill="#ff6b6b" font-size="14">讀取失敗（${esc(e.message)}）</text>`; return; }
  const d = CV.data;
  if (CV.sel === null && d.current && d.current.length) CV.sel = d.current[0].id;
  renderChart();
  clearInterval(CV.timer);
  CV.timer = setInterval(tickChart, 1000);
}
function tickChart() {
  const d = CV.data; if (!d || !d.next_close) { $("#cv-count").textContent = ""; return; }
  let s = Math.max(0, d.next_close - Math.floor(Date.now() / 1000));
  const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), ss = s % 60;
  $("#cv-count").textContent = `本根 K 線剩餘 ${h ? h + ":" : ""}${String(m).padStart(2, "0")}:${String(ss).padStart(2, "0")}`;
  if (s === 0) { clearInterval(CV.timer); setTimeout(loadChart, 5000); }
}
function fmtP(v) { if (v === null || v === undefined) return "—"; const a = Math.abs(v); return v.toLocaleString("en-US", { maximumFractionDigits: a >= 1000 ? 2 : a >= 1 ? 4 : 8, minimumFractionDigits: a >= 1000 ? 2 : 0 }); }
// Vegas 策略均線（只在 4 小時圖；策略就是用 4 小時 K 線算的）。離價格太遠的線不撐大價格軸，超出畫面就裁掉
const VEGAS_LINES = [{ name: "EMA12", keys: ["12"], col: "#f5b942" }, { name: "隧道 144／169", keys: ["144", "169"], col: "#4da3ff" }, { name: "大方向 576／676", keys: ["576", "676"], col: "#b98cff" }];
const vegasOn = () => localStorage.getItem("chartHideVegas") !== "1";
function vegasSvg(v, X, Y, w, h) {
  if (!v || !vegasOn()) return "";
  let g = `<clipPath id="cv-clip"><rect x="0" y="0" width="${w}" height="${h}"/></clipPath><g clip-path="url(#cv-clip)" pointer-events="none">`;
  VEGAS_LINES.forEach(({ keys, col }) => {
    const pts = keys.map((k) => v[k].map((y, i) => y === null ? null : `${X(i).toFixed(1)},${Y(y).toFixed(1)}`).filter(Boolean));
    if (pts.length === 2 && pts[1].length) g += `<polygon points="${pts[0].slice(-pts[1].length).concat(pts[1].slice().reverse()).join(" ")}" fill="${col}" opacity=".16"/>`;
    pts.forEach((p) => { if (p.length) g += `<polyline fill="none" stroke="${col}" stroke-width="1.3" points="${p.join(" ")}"/>`; });
  });
  return g + "</g>";
}
function renderVegasLegend(d, i) {
  const box = $("#cv-ma"), on = vegasOn();
  box.hidden = !d.vegas;
  if (!d.vegas) return;
  box.classList.toggle("off", !on);
  box.setAttribute("aria-pressed", on);
  box.innerHTML = `<span>Vegas 均線${on ? "" : "（已隱藏）"}</span>` + (on ? VEGAS_LINES.map(({ name, keys, col }) =>
    `<span><i style="background:${col}"></i>${name} ${keys.every((k) => d.vegas[k][i] === null) ? "資料不足" : `<b>${keys.map((k) => fmtP(d.vegas[k][i])).join("／")}</b>`}</span>`).join("") : "");
}
function renderChart() {
  const d = CV.data;
  const cs = d.candles || [];
  const t = state.overview && (state.overview.markets || []).find((m) => m.key === CV.market);
  const tk = d.ticker || (t && t.status && t.status.ticker) || {};
  const last = cs.length ? cs[cs.length - 1][4] : null;
  $("#cv-price").innerHTML = `${fmtP(tk.price || last)} <span class="${cls(tk.change_24h_pct)}">${tk.change_24h_pct === undefined || tk.change_24h_pct === null ? "" : sgn(tk.change_24h_pct, 2)}</span>`;
  if (!cs.length) { $("#cv-main").innerHTML = `<text x="20" y="40" fill="#8b98a5" font-size="14">${esc(d.note || "沒有資料")}</text>`; $("#cv-macd").innerHTML = ""; $("#cv-side").innerHTML = ""; $("#cv-sigs").innerHTML = ""; return; }
  const el = $("#cv-main"), narrow = el.clientWidth < 600;
  const W = Math.max(320, Math.round(el.clientWidth || 1000)), H = Math.max(260, Math.round((el.clientHeight || 440) - 20));
  const PR = narrow ? 64 : 92, PT = 10, VH = Math.round(H * 0.16), FS = narrow ? 10 : 12, LW = narrow ? 132 : 170;  // PR：右側價格欄
  CV.geo = { W, PR };
  const sel = (d.signals || []).find((s) => s.id === CV.sel) || null;
  const lv = sel ? [sel.entry, sel.stop, sel.tp1, sel.tp2].filter((v) => v) : [];
  let lo = Math.min(...cs.map((c) => c[3])), hi = Math.max(...cs.map((c) => c[2]));
  lv.forEach((v) => { if (v > hi && v < hi * 1.5) hi = v; if (v < lo && v > lo * 0.5) lo = v; });
  const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad;
  const n = cs.length, bw = (W - PR) / n;
  const X = (i) => i * bw + bw / 2;
  const Y = (v) => PT + (H - PT - 8) * (1 - (v - lo) / (hi - lo));
  const vmax = Math.max(...cs.map((c) => c[5])) || 1;
  let g = "";
  for (let k = 0; k <= 5; k++) {  // 格線與價格刻度
    const v = lo + (hi - lo) * k / 5, y = Y(v);
    g += `<line x1="0" x2="${W - PR}" y1="${y}" y2="${y}" stroke="#1a2430"/><text x="${W - PR + 6}" y="${y + 4}" fill="#8b98a5" font-size="${FS}">${fmtP(v)}</text>`;
  }
  const step = Math.max(1, Math.round(n / (narrow ? 3 : 6)));
  for (let i = 0; i < n; i += step) g += `<text x="${X(i)}" y="${H + 14}" fill="#8b98a5" font-size="${FS}" text-anchor="middle">${tw(cs[i][0]).slice(0, 11)}</text>`;
  cs.forEach((c, i) => {
    const up = c[4] >= c[1], col = up ? "#2ecc8f" : "#ff6b6b", x = X(i);
    const vh = c[5] / vmax * VH;
    g += `<rect x="${x - bw * 0.35}" y="${H - vh}" width="${bw * 0.7}" height="${vh}" fill="${col}" opacity=".22"/>`;
    g += `<line x1="${x}" x2="${x}" y1="${Y(c[2])}" y2="${Y(c[3])}" stroke="${col}"/>` +
      `<rect x="${x - bw * 0.35}" y="${Y(Math.max(c[1], c[4]))}" width="${Math.max(1, bw * 0.7)}" height="${Math.max(1, Math.abs(Y(c[1]) - Y(c[4])))}" fill="${col}"${d.forming && i === n - 1 ? ' opacity=".55"' : ""}/>`;
  });
  g += vegasSvg(d.vegas, X, Y, W - PR, H);
  // I-034 估計爆倉密集帶（最大的 2 帶；下方多單、上方空單；只作參考）
  const lq = SHOW_R011 && CV.tf !== "1d" && d.liq;
  if (lq) {
    [["below", "#ff6b6b"], ["above", "#2ecc8f"]].forEach(([k, col]) => (lq[k] || []).slice(0, 2).forEach((x) => {
      if (x.high < lo || x.low > hi) return;
      const y1 = Y(Math.min(hi, x.high)), y2 = Y(Math.max(lo, x.low));
      g += `<rect x="0" width="${W - PR}" y="${y1}" height="${Math.max(2, y2 - y1)}" fill="${col}" opacity=".10"><title>估計${k === "below" ? "多單" : "空單"}爆倉密集帶 ${fmtP(x.low)}～${fmtP(x.high)}，約 ${usd(x.usd)}</title></rect>`;
    }));
  }
  // 現價線
  if (last) g += `<line x1="0" x2="${W - PR}" y1="${Y(last)}" y2="${Y(last)}" stroke="#9cc7ff" stroke-dasharray="2 3"/><rect x="${W - PR + 2}" y="${Y(last) - 9}" width="${PR - 4}" height="18" rx="3" fill="#1c6b8a"/><text x="${W - PR + 6}" y="${Y(last) + 4}" fill="#fff" font-size="${FS}">${fmtP(last)}</text>`;
  // 歷史訊號：▲ 做多（K 線下方）、▼ 做空（上方）；出場點 ●（綠＝賺、紅＝賠）
  (d.signals || []).forEach((s) => {
    const on = sel && s.id === sel.id, long = s.direction === "LONG";
    if (s.i !== null && s.i >= 0 && s.i < n) {
      const c = cs[s.i], x = X(s.i), y = long ? Y(c[3]) + 12 : Y(c[2]) - 12;
      const col = long ? "#2ecc8f" : "#ff6b6b";
      const bt = s.mode === "backtest";
      g += `<path data-sig="${s.id}" d="${long ? `M${x} ${y - 7} L${x - 6} ${y + 4} L${x + 6} ${y + 4}Z` : `M${x} ${y + 7} L${x - 6} ${y - 4} L${x + 6} ${y - 4}Z`}" fill="${bt && !on ? "none" : col}" stroke="${on ? "#fff" : col}" stroke-width="1.5" style="cursor:pointer"/>`;
    }
    if (s.exit_i !== null && s.exit_i >= 0 && s.exit_i < n && s.status !== "OPEN") {
      const c = cs[s.exit_i], x = X(s.exit_i), y = long ? Y(c[2]) - 10 : Y(c[3]) + 10;
      g += `<circle data-sig="${s.id}" cx="${x}" cy="${y}" r="4" fill="${s.net_r > 0 ? "#2ecc8f" : s.net_r < 0 ? "#ff6b6b" : "#8b98a5"}" stroke="#0b0f14" style="cursor:pointer"/>`;
    }
  });
  // 選取訊號的價位線＋右側標籤（進場、止損、TP1、TP2）
  if (sel) {
    const x0 = sel.i !== null && sel.i >= 0 ? X(sel.i) : 0;
    const x1 = sel.exit_i !== null && sel.exit_i >= 0 && sel.status !== "OPEN" ? X(sel.exit_i) : W - PR;
    const L = [["止損", sel.stop, "#ff6b6b"], ["進場", sel.entry, "#e6edf3"], ["TP1", sel.tp1, "#7fe0b4"], ["TP2", sel.tp2, "#2ecc8f"]].filter(([, v]) => v);
    if (sel.tp1 && localStorage.getItem("chartHideLevels") !== "1") g += `<rect x="${x0}" width="${Math.max(2, x1 - x0)}" y="${Math.min(Y(sel.entry), Y(sel.tp2 || sel.tp1))}" height="${Math.abs(Y(sel.entry) - Y(sel.tp2 || sel.tp1))}" fill="#2ecc8f" opacity=".07"/>`;
    if (localStorage.getItem("chartHideLevels") !== "1") g += `<rect x="${x0}" width="${Math.max(2, x1 - x0)}" y="${Math.min(Y(sel.entry), Y(sel.stop))}" height="${Math.abs(Y(sel.entry) - Y(sel.stop))}" fill="#ff6b6b" opacity=".08"/>`;
    const used = [], hideLv = localStorage.getItem("chartHideLevels") === "1";
    L.forEach(([name, v, col]) => {
      const y = Y(v);
      // 使用者 2026-12-15：在圖上點兩下隱藏右側價位標籤（只留細虛線，不擋 K 線），再點兩下恢復
      g += `<line x1="${x0}" x2="${W - PR}" y1="${y}" y2="${y}" stroke="${col}" stroke-width="${hideLv ? 1 : 1.6}" stroke-dasharray="6 4" opacity="${hideLv ? 0.55 : 1}"/>`;
      if (hideLv) return;
      let ly = Math.min(H - 14, Math.max(PT + 14, y));
      used.forEach((u) => { if (Math.abs(u - ly) < 26) ly = u + (ly >= u ? 26 : -26); });
      used.push(ly);
      g += `<g><rect x="${W - PR - LW - 4}" y="${ly - 12}" width="${LW}" height="22" rx="4" fill="#0e141b" stroke="${col}"/><text x="${W - PR - LW + 2}" y="${ly + 4}" fill="${col}" font-size="${FS + 1}">${name} ${fmtP(v)}（${pctFrom(sel, v)}）</text></g>`;
    });
  }
  if (CV.hover !== null && CV.hover < n) {
    const x = X(CV.hover);
    g += `<line x1="${x}" x2="${x}" y1="${PT}" y2="${H}" stroke="#8b98a5" stroke-dasharray="2 3"/>`;
  }
  $("#cv-main").setAttribute("viewBox", `0 0 ${W} ${H + 20}`);
  $("#cv-main").innerHTML = g;
  // OHLC（游標所在或最後一根）
  const hc = cs[CV.hover !== null && CV.hover < n ? CV.hover : n - 1];
  $("#cv-ohlc").innerHTML = `${tw(hc[0], true)}　開 ${fmtP(hc[1])} 高 ${fmtP(hc[2])} 低 ${fmtP(hc[3])} 收 <span class="${hc[4] >= hc[1] ? "pos" : "neg"}">${fmtP(hc[4])}</span>`;
  renderVegasLegend(d, CV.hover !== null && CV.hover < n ? CV.hover : n - 1);
  // MACD
  const m = d.macd, mh = 110, vals = [...m.hist, ...m.dif, ...m.dea].filter((v) => v !== null);
  const ma = Math.max(...vals.map(Math.abs)) || 1, MY = (v) => mh / 2 - v / ma * (mh / 2 - 6);
  let mg = `<line x1="0" x2="${W - PR}" y1="${mh / 2}" y2="${mh / 2}" stroke="#1f2a36"/><text x="6" y="14" fill="#8b98a5" font-size="${FS}">MACD 12／26／9</text>`;
  m.hist.forEach((v, i) => { if (v !== null) mg += `<rect x="${X(i) - bw * 0.3}" y="${Math.min(MY(v), mh / 2)}" width="${bw * 0.6}" height="${Math.abs(MY(v) - mh / 2)}" fill="${v >= 0 ? "#2ecc8f" : "#ff6b6b"}" opacity=".7"/>`; });
  const line = (arr, col) => `<polyline fill="none" stroke="${col}" stroke-width="1.3" points="${arr.map((v, i) => v === null ? "" : `${X(i)},${MY(v)}`).filter(Boolean).join(" ")}"/>`;
  mg += line(m.dif, "#e6edf3") + line(m.dea, "#f5b942");
  $("#cv-macd").setAttribute("viewBox", `0 0 ${W} ${mh}`);
  $("#cv-macd").innerHTML = mg;
  // 綜合判斷
  const s = d.summary || {}, pn = d.panel || {};
  const bw2 = (b) => b ? `<span class="${b.dir === "LONG" ? "pos" : b.dir === "SHORT" ? "neg" : "mut"}">${esc(b.text)}</span>${b.state && b.state !== "一致" && b.dir ? `<span class="sm mut">（${esc(b.state)}）</span>` : ""}` : "—";
  $("#cv-side").innerHTML = `
    <div class="cv-box"><div class="k">綜合判斷 <span class="sm mut">只用已收盤 K 線</span></div>
      <div class="big">${esc(s.tf_name)}${bw2(s.self)}・${esc((s.higher || {}).tf_name || "")}${bw2(s.higher)}</div>
      <div class="sm mut">趨勢判斷與四道門「門 2」相同：價格結構＋Vegas 排列</div></div>
    <div class="cv-box"><div class="k">市場狀態（四道門，4 小時）</div><div>${pn.status ? `<span class="badge ${statusClass(pn.status)}">${esc(headline(pn))}</span>` : "—"}</div></div>
    <div class="cv-box"><div class="k">MACD（${esc(s.tf_name)}）</div><div>${esc(s.macd || "—")}</div></div>
    <div class="cv-box"><div class="k">成交量</div><div>${s.vol_ratio ? (s.vol_ratio >= 1.5 ? "放量" : s.vol_ratio <= 0.7 ? "縮量" : "量能平常") + `・${s.vol_ratio}×` : "—"}</div><div class="sm mut">最近一根已收盤 K 線相對前 20 根平均</div></div>
    ${SHOW_R011 && d.volflat && d.volflat.ratio ? `<div class="cv-box"><div class="k">放量不漲（4H，只作參考）</div><div>${d.volflat.state === "accum" ? '<b class="warn-t">放量不漲（蓄勢）</b>' : esc(d.volflat.label || "沒有")}・量比 ${d.volflat.ratio}×</div></div>` : ""}
    ${SHOW_R011 && d.liq && d.liq.price ? `<div class="cv-box"><div class="k">估計爆倉密集帶（只作參考）</div><div class="sm">下方多單：${(d.liq.below || []).slice(0, 2).map((x) => `${fmtP(x.low)}～${fmtP(x.high)}（${usd(x.usd)}）`).join("、") || "—"}<br>上方空單：${(d.liq.above || []).slice(0, 2).map((x) => `${fmtP(x.low)}～${fmtP(x.high)}（${usd(x.usd)}）`).join("、") || "—"}</div><div class="sm mut">用 10 天持倉量與主動買賣估算、假設槓桿分布；圖上淡色帶（4H／1H 圖）。${tw(d.liq.at)} 更新</div></div>` : ""}
    <div class="cv-box"><div class="k">進行中的策略訊號</div><div>${(d.current || []).length ? d.current.map((r) => `<a href="#" data-pick="${r.id}" class="${r.direction === "LONG" ? "pos" : "neg"}">${r.direction === "LONG" ? "做多" : "做空"}・${esc(r.strategy_name)}</a>`).join("<br>") : '<span class="mut">目前沒有</span>'}</div></div>`;
  // 圖上訊號列表
  const list = (d.signals || []).slice().reverse();
  $("#cv-sigs").innerHTML = list.length ? "<thead><tr><th>時間</th><th>方向・策略</th><th>進場／止損／TP1／TP2</th><th>結果</th></tr></thead><tbody>" + list.map((r) =>
    `<tr data-pick="${r.id}" class="${sel && r.id === sel.id ? "on" : ""}"><td>${tw(r.bar_close_ts)}<div class="sm mut">${r.mode === "backtest" ? "歷史回測" : r.mode === "late" ? "遲到" : "即時"}</div></td><td class="${r.direction === "LONG" ? "pos" : "neg"}">${r.direction === "LONG" ? "做多" : "做空"}・${esc(r.strategy_name)}</td>
     <td class="sm">${px(r.entry, CV.market)}／<span class="neg">${px(r.stop, CV.market)}</span>／${px(r.tp1, CV.market)}${r.tp2 ? "／" + px(r.tp2, CV.market) : ""}</td><td>${resultTag(r)} ${r.status === "OPEN" ? "" : `<span class="${cls(r.net_r)}">${uR(r.net_r)}</span>`}</td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="mut">這段期間沒有訊號</td></tr></tbody>';
  document.querySelectorAll("#chartview [data-pick], #cv-main [data-sig]").forEach((el) => el.onclick = (e) => {
    e.preventDefault(); const id = +(el.dataset.pick || el.dataset.sig); CV.sel = CV.sel === id ? null : id; renderChart();
  });
  $("#cv-hint").textContent = sel ? `圖上價位：${sel.direction === "LONG" ? "做多" : "做空"}・${sel.strategy_name}（${tw(sel.bar_close_ts)}）。點同一筆可取消，點列表其他筆換一筆；在圖上點兩下可隱藏／顯示價位標籤。` : "點圖上的 ▲▼ 或下方列表看那筆訊號的進場、止損、TP1、TP2。▲ 做多、▼ 做空（空心＝上線前的歷史回測訊號），● 出場（綠賺紅賠）。";
}
function chartHover(e) {
  const d = CV.data; if (!d || !d.candles || !d.candles.length) return;
  const svg = $("#cv-main"), r = svg.getBoundingClientRect();
  const G = CV.geo || { W: 1000, PR: 92 };
  const x = (e.clientX - r.left) / r.width * G.W, n = d.candles.length, bw = (G.W - G.PR) / n;
  const i = Math.floor(x / bw);
  const ni = i >= 0 && i < n ? i : null;
  if (ni !== CV.hover) { CV.hover = ni; renderChart(); }
}
(function initChart() {
  $("#cv-close").onclick = closeChart;
  $("#cv-ma").onclick = () => { localStorage.setItem("chartHideVegas", vegasOn() ? "1" : "0"); if (CV.data) renderChart(); };
  $("#cv-main").addEventListener("pointermove", chartHover);
  // 點兩下（手機連點兩下）切換價位標籤隱藏／顯示，記在瀏覽器
  let lastTap = 0;
  $("#cv-main").style.touchAction = "manipulation";
  $("#cv-main").addEventListener("pointerup", (e) => {
    if (e.target.closest && e.target.closest("[data-sig]")) return;   // 點訊號標記是選取，不算
    const t = Date.now();
    if (t - lastTap < 350) {
      lastTap = 0;
      localStorage.setItem("chartHideLevels", localStorage.getItem("chartHideLevels") === "1" ? "0" : "1");
      if (CV.data) renderChart();
      e.preventDefault();
    } else lastTap = t;
  });
  $("#cv-main").addEventListener("pointerleave", () => { CV.hover = null; if (CV.data) renderChart(); });
  $("#cv-bars").innerHTML = [120, 180, 300].map((k) => `<button data-b="${k}" class="${k === CV.bars ? "on" : ""}">${k} 根</button>`).join("");
  $("#cv-bars").querySelectorAll("button").forEach((b) => b.onclick = () => {
    CV.bars = +b.dataset.b; localStorage.setItem("chartBars", CV.bars);
    $("#cv-bars").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); loadChart();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#chartview").hidden) closeChart(); });
  window.addEventListener("resize", () => { if (!$("#chartview").hidden && CV.data) renderChart(); });
})();
