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
