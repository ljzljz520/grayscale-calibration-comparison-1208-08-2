const state = { unit: "density", overview: null, blindSelected: [] };

const fmt = (x, digits = 4) =>
  x === null || x === undefined || Number.isNaN(x) ? "—" : Number(x).toFixed(digits);

async function getJSON(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${url} -> ${res.status}`);
  return res.json();
}

async function postJSON(url) {
  const res = await fetch(url, { method: "POST" });
  return res.json();
}

function unitLabel(unit) {
  return { density: "D", reflect_pct: "%R", raw_dn: "DN" }[unit] || unit;
}

async function loadOverview() {
  state.overview = await getJSON(`/api/overview?unit=${encodeURIComponent(state.unit)}`);
  renderCompare();
  renderSteps();
  renderLists();
  document.getElementById("cal-badge").textContent = state.overview.calibration_id;
}

function renderCompare() {
  const ov = state.overview;
  const body = document.getElementById("compare-body");
  const tieIds = new Set(ov.tie_groups.flat());
  body.innerHTML = ov.swatches.map((s) => `
    <tr class="${tieIds.has(s.swatch_id) ? "tie" : ""}">
      <td>${s.rank}</td>
      <td><strong>${s.swatch_id}</strong><br><small>${s.name}</small></td>
      <td class="obs-cell">${s.obs[0].display === null ? "不适用" : fmt(s.obs[0].display)} ${s.obs[0].display === null ? "" : unitLabel(state.unit)}
        <div class="raw">原始: ${fmt(s.obs[0].raw)} ${unitLabel(s.obs[0].unit)}</div></td>
      <td class="obs-cell">${fmt(s.obs[1].display)} ${unitLabel(state.unit)}
        <div class="raw">原始: ${fmt(s.obs[1].raw)} ${unitLabel(s.obs[1].unit)}</div></td>
      <td class="obs-cell">${fmt(s.density)}</td>
      <td class="obs-cell">${fmt(s.disagreement)}</td>
    </tr>`).join("");
}

function renderSteps() {
  const ov = state.overview;
  const body = document.getElementById("steps-body");
  body.innerHTML = ov.steps.map((st) => {
    let pill;
    if (st.tied) {
      pill = '<span class="pill tie">同亮（无显著差异）</span>';
    } else if (st.inside_interval === true) {
      pill = '<span class="pill ok">落在标定区间内</span>';
    } else if (st.inside_interval === false) {
      pill = '<span class="pill bad">超出标定区间</span>';
    } else {
      pill = '<span class="pill na">无参考区间</span>';
    }
    const iv = st.interval ? `[${fmt(st.interval[0])}, ${fmt(st.interval[1])}]` : "—";
    return `<tr>
      <td>${st.lower_swatch_id} → ${st.upper_swatch_id}</td>
      <td class="obs-cell">${fmt(st.step_d)}</td>
      <td class="obs-cell">${iv}</td>
      <td>${pill}</td>
    </tr>`;
  }).join("");
  document.getElementById("tie-note").innerHTML = ov.tie_groups.length
    ? `<p class="hint">同亮组（级差 ≤ 容差，不判显著差异）：${
        ov.tie_groups.map((g) => g.join(" = ")).join("；")}</p>`
    : "";
}

async function loadBlind() {
  const data = await getJSON("/api/blind");
  const grid = document.getElementById("blind-grid");
  const ids = Object.keys(data.matrix).sort();
  grid.innerHTML = ids.map((id) => `
    <button class="blind-chip" data-id="${id}">${id}
      <small>点击选择两枚</small></button>`).join("");
  grid.querySelectorAll(".blind-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const id = chip.dataset.id;
      const idx = state.blindSelected.indexOf(id);
      if (idx >= 0) {
        state.blindSelected.splice(idx, 1);
      } else if (state.blindSelected.length < 2) {
        state.blindSelected.push(id);
      } else {
        state.blindSelected = [state.blindSelected[1], id];
      }
      grid.querySelectorAll(".blind-chip").forEach((c) =>
        c.classList.toggle("selected", state.blindSelected.includes(c.dataset.id)));
      if (state.blindSelected.length === 2) renderBlindDetail(data.matrix);
      else document.getElementById("blind-detail").innerHTML = "";
    });
  });
}

function renderBlindDetail(matrix) {
  const [a, b] = state.blindSelected;
  const verdicts = matrix[a][b] || matrix[b][a];
  const detail = document.getElementById("blind-detail");
  detail.innerHTML = `<h3>${a} 对 ${b}：逐计量档判定</h3>
    <table><thead><tr><th>计量档</th><th>是否可比</th><th>判序</th><th>ΔD</th><th>原因</th></tr></thead>
    <tbody>${verdicts.map((v) => `
      <tr>
        <td>${v.range_id}</td>
        <td class="${v.comparable ? "comparable" : "indeterminate"}">
          ${v.comparable ? "可比" : "无法判序"}</td>
        <td>${{tied: "同亮", left_brighter: `${v.left_id} 更亮`,
               right_brighter: `${v.right_id} 更亮`,
               indeterminate: "—"}[v.relation] || v.relation}</td>
        <td class="obs-cell">${fmt(v.delta_d)}</td>
        <td>${v.reason}</td>
      </tr>`).join("")}</tbody></table>`;
}

async function renderLists() {
  const data = await getJSON("/api/lists");
  const revRes = await getJSON("/api/revisions");
  const summary = document.getElementById("lists-summary");
  summary.innerHTML = data.lists.map((l) => `
    <div class="list-card">
      <h3>${l.list_id} <small>（校准 ${l.entries[0]?.cal_id ?? "—"}，${l.entries.length} 条）</small></h3>
      <table><thead><tr><th>名次</th><th>灰片</th><th>密度 D</th><th>校准来源</th></tr></thead>
      <tbody>${l.entries.map((e) => `
        <tr><td>${e.rank}</td><td>${e.swatch_id}</td>
        <td class="obs-cell">${fmt(e.density)}</td><td>${e.cal_id}</td></tr>`).join("")}
      </tbody></table>
    </div>`).join("");
  const diff = document.getElementById("lists-diff");
  diff.innerHTML = revRes.revisions.length
    ? `<h3>校准更新后的增量发布</h3>${revRes.revisions.map((r) => `
      <div class="list-card">
        <p>新清单 <strong>${r.new_list}</strong> 替代 <strong>${r.previous}</strong>
          （旧清单保留可复核）</p>
        <p>受影响名次：${r.affected_ranks.join(", ") || "无"}；
          真正改变的取样：${r.changed.length} 条</p>
        <table><thead><tr><th>灰片</th><th>新名次</th><th>新密度</th><th>校准来源</th></tr></thead>
        <tbody>${r.changed.map((e) => `
          <tr><td>${e.swatch_id}</td><td>${e.rank}</td>
          <td class="obs-cell">${fmt(e.density)}</td><td>${e.cal_id}</td></tr>`).join("")}
        </tbody></table>
      </div>`).join("")}`
    : "";
}

async function runPipeline() {
  const out = document.getElementById("pipeline-output");
  out.textContent = "运行中（spawn 4 个工作进程）…";
  const data = await getJSON("/api/pipeline");
  const head = `耗时 ${data.elapsed_seconds.toFixed(3)}s / 预算 ${data.budget_seconds}s ` +
    (data.pass ? "✅ 达标" : "❌ 超标") +
    `，${data.results.length} 组，每组 1200 万像素\n`;
  out.textContent = head + JSON.stringify(data.results.slice(0, 5), null, 2) +
    `\n… 共 ${data.results.length} 组`;
}

document.getElementById("unit-select").addEventListener("change", async (e) => {
  const before = state.overview ? state.overview.order.join(",") : null;
  state.unit = e.target.value;
  await loadOverview();
  const after = state.overview.order.join(",");
  if (before !== null && before !== after) {
    alert("错误：单位切换导致排序变化");
  }
});

document.getElementById("cal-b-btn").addEventListener("click", async () => {
  await postJSON("/api/calibration/b");
  await loadOverview();
});
document.getElementById("cal-reset-btn").addEventListener("click", async () => {
  await postJSON("/api/calibration/reset");
  await loadOverview();
});
document.getElementById("run-pipeline-btn").addEventListener("click", runPipeline);

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById(`tab-${tab.dataset.tab}`).classList.add("active");
  });
});

loadOverview();
loadBlind();

// ---------------------------------------------------------------------------
// 放映机灰阶盲签模块
// ---------------------------------------------------------------------------

const bsPill = (ok, okText, badText) =>
  `<span class="pill ${ok ? "ok" : "bad"}">${ok ? okText : badText}</span>`;

async function postJSONBody(url, body) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  if (!res.ok) throw new Error(`${url} -> ${res.status}`);
  return res.json();
}

async function loadBlindSignState() {
  const data = await getJSON("/api/blind-sign/state");
  document.getElementById("bs-archive-summary").innerHTML =
    `公证盲签 <strong>${data.ticket_count}</strong> 张；机台 ${data.machines.join(" / ")}；` +
    `片头 ${data.headers.length} 个；席位 ${data.seats.length}；` +
    `封印校验 ${bsPill(data.seals_valid, "全部有效", "存在篡改")}；` +
    `零差阈值 ${data.zero_diff_limit_levels} 级 / ${data.zero_diff_sessions} 场；` +
    `取样预算 ${data.sample_budget_ms} ms；${data.core_count} 核撑 ${data.halls.length} 厅。`;
  const tbody = document.querySelector("#bs-archive-table tbody");
  tbody.innerHTML = data.archive.tickets.map((t) => `
    <tr>
      <td class="obs-cell">${t.ticket_id}</td>
      <td><strong>${t.machine_id}</strong></td>
      <td>${t.header_id} <small>${t.header_name}</small></td>
      <td class="obs-cell"><strong>L${String(t.signed_level).padStart(2, "0")}</strong>（第 ${t.signed_level + 1} 级）</td>
      <td>${t.reviewer_id}</td>
      <td>${t.seat_id}</td>
      <td class="obs-cell"><small>${t.seal_short}…</small></td>
    </tr>`).join("");
  const headerSelect = document.getElementById("bs-header-select");
  headerSelect.innerHTML = data.headers
    .map((h) => `<option value="${h}">${h}</option>`).join("");
}

function renderAudit(data) {
  const rows = data.entries.map((e) => `
    <tr class="${e.status === "pass" ? "" : "bs-fail"}">
      <td class="obs-cell">${e.ticket_id}</td>
      <td>${e.machine_id}</td><td>${e.header_id}</td>
      <td class="obs-cell">L${String(e.signed_level).padStart(2, "0")}</td>
      <td class="obs-cell">L${String(e.rating_level).padStart(2, "0")}</td>
      <td>${e.seat_id}</td>
      <td class="obs-cell"><small>${e.header_code}/${e.machine_code}</small></td>
      <td>${bsPill(e.status === "pass", "通过", "不通过")}</td>
    </tr>`).join("");
  document.getElementById("bs-audit-result").innerHTML = `
    <p>种子 <strong>${data.seed}</strong>：通过 <strong>${data.passed}/${data.total}</strong>，
      真实机台清单与 24 张公证盲签 ${bsPill(data.exact_match, "分毫不差", "不一致")}</p>
    <div class="bs-table-wrap"><table>
      <thead><tr><th>盲签</th><th>真实机台</th><th>片头</th><th>签认末级</th>
        <th>盲评末级</th><th>重排席位</th><th>盲码</th><th>核验</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
}

document.getElementById("bs-audit-btn").addEventListener("click", async () => {
  const seed = Number(document.getElementById("bs-audit-seed").value || 0);
  document.getElementById("bs-audit-result").textContent = "搅乱重排与解封核验中…";
  try {
    renderAudit(await getJSON(`/api/blind-sign/audit?seed=${encodeURIComponent(seed)}`));
  } catch (err) {
    document.getElementById("bs-audit-result").textContent = `核验失败：${err.message}`;
  }
});

document.getElementById("bs-stress-btn").addEventListener("click", async () => {
  const out = document.getElementById("bs-audit-result");
  out.textContent = "100 个搅乱种子压力核验中…";
  const data = await getJSON("/api/blind-sign/stress?seeds=100");
  out.innerHTML = `
    <p>${data.runs} 个搅乱种子（顺序/片头编号/席位全打乱）：
      分毫不差 <strong>${data.exact_matches}/${data.runs}</strong>
      ${bsPill(data.all_exact, "全部一致", `失败种子 ${data.bad_seeds.join(",")}`)}</p>
    <pre class="bs-pre">${data.canonical_pass_keys.map((k) => k.join("  ")).join("\n")}</pre>`;
});

document.getElementById("bs-control-btn").addEventListener("click", async () => {
  const out = document.getElementById("bs-control-result");
  out.textContent = "200 场交叉盲评运行中…";
  const d = await getJSON("/api/blind-sign/control?sessions=200");
  out.innerHTML = `
    <div class="bs-metrics">
      <span class="bs-metric">场次 <strong>${d.sessions}</strong></span>
      <span class="bs-metric">均值差 <strong class="obs-cell">${d.mean_diff.toFixed(4)}</strong> 级</span>
      <span class="bs-metric">平均绝对差 <strong class="obs-cell">${d.mean_abs_diff.toFixed(4)}</strong> 级</span>
      <span class="bs-metric">最大绝对差 <strong>${d.max_abs_diff}</strong> 级</span>
      <span class="bs-metric">阈值 ≤ ${d.limit_levels}</span>
      ${bsPill(d.passed && d.mean_abs_diff < d.limit_levels, "零差对照达标（< 四分之一级）", "超标")}
    </div>`;
});

document.getElementById("bs-bias-btn").addEventListener("click", async () => {
  const out = document.getElementById("bs-bias-result");
  out.textContent = "偏暗探针重排运行中…";
  const d = await getJSON("/api/blind-sign/bias");
  const dirs = d.direction_counts;
  out.innerHTML = `
    <div class="bs-metrics">
      <span class="bs-metric">重复 <strong>${d.runs}</strong> 次</span>
      <span class="bs-metric">估测偏移 <strong class="obs-cell">${d.mean_estimated_shift.toFixed(3)}</strong> 级</span>
      <span class="bs-metric">区间 [${d.min_estimated_shift.toFixed(3)}, ${d.max_estimated_shift.toFixed(3)}]</span>
      <span class="bs-metric">方向计数 偏暗 ${dirs.darker} / 偏亮 ${dirs.brighter} / 无 ${dirs.none}</span>
      ${bsPill(d.stable_dark && d.passed, "稳稳抓出偏暗一级方向", "未能稳定抓出")}
    </div>`;
});

document.getElementById("bs-seat-btn").addEventListener("click", async () => {
  const out = document.getElementById("bs-seat-result");
  out.textContent = "四席位平衡面板分析中…";
  try {
    const d = await getJSON("/api/blind-sign/seat-bias");
    const rows = d.stats.map((s) => `
      <tr><td class="obs-cell">${s.seat_id}</td><td>${s.samples}</td>
        <td class="obs-cell">${s.mean_delta_levels >= 0 ? "+" : ""}${s.mean_delta_levels.toFixed(2)} 级</td>
        <td>${bsPill(s.flagged, "越限（|均值| ≥ 0.5 级）", "正常")}</td></tr>`).join("");
    const flagged = d.flagged_seats.length
      ? d.flagged_seats.map((s) => `<span class="pill bad">${s}</span>`).join(" ")
      : "无";
    out.innerHTML = `
      <div class="bs-metrics">
        <span class="bs-metric">最大席位偏移 <strong class="obs-cell">${d.max_abs_bias_levels.toFixed(2)} 级</strong></span>
        <span class="bs-metric">越限席位 ${flagged}</span>
        ${bsPill(d.corrected_exact, "按席位修正后 96 条评级全部还原签认末级",
          `修正后仍有 ${d.corrected_mismatches} 条失配`)}
      </div>
      <div class="bs-table-wrap"><table>
        <thead><tr><th>评审席位</th><th>观测数</th><th>平均评级 − 签认级</th><th>判定</th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
  } catch (err) {
    out.textContent = `席位偏差分析失败：${err.message}`;
  }
});

document.getElementById("bs-reconcile-btn").addEventListener("click", async () => {
  const out = document.getElementById("bs-reconcile-result");
  out.textContent = "冻结批次比对与对账中…";
  const d = await getJSON("/api/blind-sign/reconcile");
  const checks = Object.entries(d.checks).map(([k, v]) =>
    `<li>${bsPill(v, "✓ " + k, "✗ " + k)}</li>`).join("");
  const misRows = d.reconciliation.misjudged_tiers.map((m) => `
    <tr><td class="obs-cell">${m.tier}</td><td>${m.side_id}</td>
      <td><strong>${m.ticket_id}</strong></td><td>${m.machine_id} / ${m.segment_id}</td>
      <td>${m.source}</td><td class="obs-cell">${m.error_levels >= 0 ? "+" : ""}${m.error_levels} 级</td>
      <td>${bsPill(m.direction === "darker", "偏暗", "偏亮")}</td></tr>`).join("");
  const susp = d.reconciliation.suspended_tiers.map((t) =>
    `<span class="pill tie">${t} 挂起 → ${(d.reconciliation.suspended_attribution[t] || []).join(",")}</span>`).join(" ");
  const drift = d.batch_drift.diffs.map((x) =>
    `<li class="obs-cell">${x.tier}: ${x.kind}（封存秩 ${x.ref_rank} → 现批秩 ${x.sample_rank}）</li>`).join("");
  out.innerHTML = `
    <ul class="bs-checks">${checks}</ul>
    <p>挂起档位：${susp || "无"}</p>
    <p>同机台暗阶调整引起的排序变化：</p><ul class="bs-checks">${drift}</ul>
    <p>误判档与签票归属（独立灰片 ${d.reconciliation.film_id || "—"} 为真值）：</p>
    <div class="bs-table-wrap"><table>
      <thead><tr><th>误判档</th><th>资格窗</th><th>签票归属</th><th>机台/段</th>
        <th>换算来源</th><th>误差</th><th>方向</th></tr></thead>
      <tbody>${misRows || '<tr><td colspan="7">无误判档</td></tr>'}</tbody></table></div>`;
});

document.getElementById("bs-sample-btn").addEventListener("click", async () => {
  const hallId = document.getElementById("bs-hall-select").value;
  const machineId = document.getElementById("bs-machine-select").value;
  const headerId = document.getElementById("bs-header-select").value;
  const result = document.getElementById("bs-sample-result");
  const view = document.getElementById("bs-sample-view");
  result.textContent = `${hallId} 取样中：${machineId} / ${headerId} …`;
  view.innerHTML = "";
  const started = performance.now();
  try {
    const d = await postJSONBody("/api/blind-sign/sample", {
      hall_id: hallId, machine_id: machineId, header_id: headerId,
      request_id: `ui-${Date.now()}`,
    });
    const wallMs = performance.now() - started;
    result.innerHTML = `参照灰片 <strong>${d.ref_id}</strong>（${d.machine_id} / ${d.header_id}）` +
      `＝签认末级 <strong>${d.signed_tier}</strong>；服务端耗时 ` +
      `<strong class="obs-cell">${d.latency_ms.toFixed(3)} ms</strong>，端到端墙钟 ` +
      `<strong class="obs-cell">${wallMs.toFixed(1)} ms</strong> / 预算 180 ms；` +
      `正确性 ${bsPill(d.correct, "正确", "错误")} ` +
      bsPill(d.latency_ms < 180, "180ms 内送达", "超时");
    view.innerHTML = d.svg;
  } catch (err) {
    result.textContent = `取样失败：${err.message}`;
  }
});

document.getElementById("bs-hall-stress-btn").addEventListener("click", async () => {
  const out = document.getElementById("bs-hall-stress-result");
  out.textContent = "4 厅并发压测中（屏障对齐同时按下）…";
  const d = await getJSON("/api/blind-sign/hall-stress?rounds=1&per_hall=4");
  out.innerHTML = `
    <div class="bs-metrics">
      <span class="bs-metric">${d.core_count} 核支撑 ${d.hall_count} 厅</span>
      <span class="bs-metric">请求 ${d.total}</span>
      <span class="bs-metric">最大 <strong class="obs-cell">${d.max_latency_ms.toFixed(3)} ms</strong></span>
      <span class="bs-metric">P95 <strong class="obs-cell">${d.p95_latency_ms.toFixed(3)} ms</strong></span>
      <span class="bs-metric">均值 ${d.mean_latency_ms.toFixed(3)} ms</span>
      <span class="bs-metric">墙钟 ${d.wall_ms.toFixed(1)} ms</span>
      ${bsPill(d.passed, "全部正确且均在 180ms 内", "SLA 未达标")}
    </div>
    <div class="bs-metrics">${Object.entries(d.per_hall_max).map(
      ([h, ms]) => `<span class="bs-metric">${h} 最大 ${ms.toFixed(3)} ms</span>`).join("")}</div>`;
});

loadBlindSignState();
