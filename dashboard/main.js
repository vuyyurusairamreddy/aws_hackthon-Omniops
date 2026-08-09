const POLL_INTERVAL_MS = 5000;
const RECENT_WINDOW_SEC = 60 * 60; // 1 hour — used for "Healthy" agent status

// Latest fetched data, kept around so the chatbot can answer with real
// figures instead of needing its own fetch.
let latestData = { reports: [], summary: {} };
let groupedReports = { secure_architect: [], accountant: [], fire_fighter: [] };

const AGENT_META = {
  secure_architect: { label: "Secure Architect", color: "#5b8cff", icon: "🛡" },
  accountant: { label: "Accountant", color: "#2ee6a6", icon: "$" },
  fire_fighter: { label: "Fire Fighter", color: "#ff5470", icon: "🔥" },
};

/* ---------------- Static agent architecture / workflow data ---------------- */

const WORKFLOWS = {
  secure_architect: {
    steps: [
      "AWS Config emits a compliance finding.",
      "Secure Architect agent picks up the finding.",
      "Amazon Bedrock reasons about the finding and proposes a fix.",
      "A deterministic safety guardrail checks the proposed fix before anything runs.",
      "The agent applies a bounded S3 remediation (scope-limited, no free-form actions).",
      "The agent verifies the remediation took effect.",
      "Evidence is written to DynamoDB.",
    ],
    bootstrap: [
      "PutConfigurationRecorder",
      "PutDeliveryChannel",
      "StartConfigurationRecorder",
      "Verify recording",
    ],
  },
  accountant: {
    steps: [
      "CloudWatch telemetry is pulled for the monitored workload.",
      "The rightsizing Lambda packages recent utilization for the model.",
      "Amazon Nova 2 Lite classifies the workload as under-utilized or not.",
      "A deterministic guardrail checks the decision against safe bounds.",
      "If approved, the agent stops, resizes, and restarts the EC2 instance.",
      "The agent verifies the instance came back healthy at the new size.",
      "Evidence, including projected savings, is written to DynamoDB.",
    ],
  },
  fire_fighter: {
    steps: [
      "Agent receives a controlled disaster signal.",
      "Agent checks primary region health.",
      "Nova 2 Lite classifies the event.",
      "Agent checks DR replica health.",
      "Agent switches the application target region.",
      "Agent performs read/write verification.",
      "Agent measures RTO/RPO.",
      "Evidence is stored in OmniOpsReports.",
    ],
  },
};

function wfNode(label, sub) {
  return `<div class="wf-node">${label}${sub ? `<span class="wf-node-sub">${sub}</span>` : ""}</div>`;
}
function wfArrow() {
  return `<div class="wf-arrow">↓</div>`;
}
function wfSplitLabel(text) {
  return `<div class="wf-split-label">${text}</div>`;
}

function renderStepsList(el, steps) {
  el.innerHTML = steps.map((s) => `<li>${s}</li>`).join("");
}

function renderSecureDiagram() {
  const el = document.getElementById("wfSecureDiagram");
  if (!el) return;
  el.innerHTML = [
    wfNode("AWS Config"),
    wfArrow(),
    wfNode("Compliance finding"),
    wfArrow(),
    wfNode("Secure Architect agent"),
    wfArrow(),
    wfNode("Bedrock reasoning"),
    wfArrow(),
    wfNode("Deterministic safety guardrail"),
    wfArrow(),
    wfNode("Bounded S3 remediation"),
    wfArrow(),
    wfNode("Verification"),
    wfArrow(),
    wfNode("DynamoDB evidence"),
  ].join("");
}

function renderCostDiagram() {
  const el = document.getElementById("wfCostDiagram");
  if (!el) return;
  el.innerHTML = [
    wfNode("CloudWatch telemetry"),
    wfArrow(),
    wfNode("Rightsizing Lambda"),
    wfArrow(),
    wfNode("Amazon Nova 2 Lite"),
    wfArrow(),
    wfNode("Underutilization decision"),
    wfArrow(),
    wfNode("Deterministic guardrail"),
    wfArrow(),
    wfNode("EC2 stop → resize → start"),
    wfArrow(),
    wfNode("Verification"),
    wfArrow(),
    wfNode("DynamoDB evidence"),
  ].join("");
}

function renderDrDiagram() {
  const el = document.getElementById("wfDrDiagram");
  if (!el) return;
  el.innerHTML = [
    wfNode("Step Functions"),
    wfArrow(),
    wfNode("DR measurement Lambda"),
    wfSplitLabel("splits into"),
    `<div class="wf-fork-row">
      <div class="wf-branch">
        ${wfNode("DynamoDB Global Table")}
        ${wfSplitLabel("splits into")}
        <div class="wf-fork-row">
          <div class="wf-branch">${wfNode("us-east-1", "PRIMARY")}</div>
          <div class="wf-branch">${wfNode("us-west-2", "DR")}</div>
        </div>
      </div>
      <div class="wf-branch">${wfNode("Amazon Nova 2 Lite", "event classification")}</div>
    </div>`,
    wfSplitLabel("merges into"),
    wfArrow(),
    wfNode("Recovery verification"),
    wfArrow(),
    wfNode("DynamoDB evidence"),
    wfArrow(),
    wfNode("OmniOps dashboard"),
  ].join("");
}

function renderWorkflowViews() {
  renderSecureDiagram();
  renderCostDiagram();
  renderDrDiagram();
  renderStepsList(document.getElementById("wfSecureSteps"), WORKFLOWS.secure_architect.steps);
  renderStepsList(document.getElementById("wfSecureBootstrap"), WORKFLOWS.secure_architect.bootstrap);
  renderStepsList(document.getElementById("wfCostSteps"), WORKFLOWS.accountant.steps);
  renderStepsList(document.getElementById("wfDrSteps"), WORKFLOWS.fire_fighter.steps);
}

renderWorkflowViews();

function fmtUsd(n, decimals = 2) {
  if (n === null || n === undefined || isNaN(n)) return "—";
  return `$${Number(n).toFixed(decimals)}`;
}

function timeAgo(ts) {
  if (!ts) return "";
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts);
  if (diff < 60) return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

/* ---------------- SVG chart helpers (no external library) ---------------- */

function drawSparkline(svgEl, values, color) {
  svgEl.innerHTML = "";
  if (!values || values.length === 0) return;
  const w = 100, h = 30, pad = 3;
  const vals = values.length === 1 ? [values[0], values[0]] : values;
  const min = Math.min(...vals), max = Math.max(...vals);
  const range = max - min || 1;
  const step = (w - pad * 2) / (vals.length - 1);

  const points = vals.map((v, i) => {
    const x = pad + i * step;
    const y = h - pad - ((v - min) / range) * (h - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });

  const polyline = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
  polyline.setAttribute("points", points.join(" "));
  polyline.setAttribute("fill", "none");
  polyline.setAttribute("stroke", color);
  polyline.setAttribute("stroke-width", "2");
  polyline.setAttribute("stroke-linecap", "round");
  polyline.setAttribute("stroke-linejoin", "round");
  svgEl.appendChild(polyline);
}

function drawTrendChart(svgEl, points) {
  svgEl.innerHTML = "";
  const w = 400, h = 140, padL = 30, padB = 20, padT = 10, padR = 10;
  if (!points || points.length === 0) {
    const txt = document.createElementNS("http://www.w3.org/2000/svg", "text");
    txt.setAttribute("x", w / 2);
    txt.setAttribute("y", h / 2);
    txt.setAttribute("fill", "#5b6690");
    txt.setAttribute("font-size", "12");
    txt.setAttribute("text-anchor", "middle");
    txt.textContent = "No Accountant decisions yet";
    svgEl.appendChild(txt);
    return;
  }

  const cumulative = [];
  let running = 0;
  points.forEach((p) => { running += p; cumulative.push(running); });

  const max = Math.max(...cumulative, 1);
  const stepX = (w - padL - padR) / Math.max(cumulative.length - 1, 1);

  // gridlines
  for (let i = 0; i <= 3; i++) {
    const y = padT + ((h - padT - padB) / 3) * i;
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("x1", padL); line.setAttribute("x2", w - padR);
    line.setAttribute("y1", y); line.setAttribute("y2", y);
    line.setAttribute("stroke", "#212a4a"); line.setAttribute("stroke-width", "1");
    svgEl.appendChild(line);
  }

  const coords = cumulative.map((v, i) => {
    const x = padL + i * stepX;
    const y = h - padB - (v / max) * (h - padT - padB);
    return [x, y];
  });

  const areaPath = `M${padL},${h - padB} ` + coords.map(([x, y]) => `L${x.toFixed(1)},${y.toFixed(1)}`).join(" ") + ` L${coords[coords.length - 1][0].toFixed(1)},${h - padB} Z`;
  const area = document.createElementNS("http://www.w3.org/2000/svg", "path");
  area.setAttribute("d", areaPath);
  area.setAttribute("fill", "rgba(34,197,94,0.12)");
  area.setAttribute("stroke", "none");
  svgEl.appendChild(area);

  const linePath = "M" + coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" L");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
  line.setAttribute("d", linePath);
  line.setAttribute("fill", "none");
  line.setAttribute("stroke", "#2ee6a6");
  line.setAttribute("stroke-width", "2.5");
  svgEl.appendChild(line);

  coords.forEach(([x, y]) => {
    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("cx", x); dot.setAttribute("cy", y); dot.setAttribute("r", "3");
    dot.setAttribute("fill", "#2ee6a6");
    svgEl.appendChild(dot);
  });
}

function drawDonut(svgEl, segments) {
  // segments: [{ value, color }]
  svgEl.innerHTML = "";
  const total = segments.reduce((s, seg) => s + seg.value, 0);
  const r = 50, cx = 60, cy = 60, strokeWidth = 14;
  const circumference = 2 * Math.PI * r;

  if (total === 0) {
    const bg = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    bg.setAttribute("cx", cx); bg.setAttribute("cy", cy); bg.setAttribute("r", r);
    bg.setAttribute("fill", "none"); bg.setAttribute("stroke", "#212a4a");
    bg.setAttribute("stroke-width", strokeWidth);
    svgEl.appendChild(bg);
    return;
  }

  let offset = 0;
  segments.forEach((seg) => {
    if (seg.value <= 0) return;
    const frac = seg.value / total;
    const dash = frac * circumference;
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("cx", cx); circle.setAttribute("cy", cy); circle.setAttribute("r", r);
    circle.setAttribute("fill", "none");
    circle.setAttribute("stroke", seg.color);
    circle.setAttribute("stroke-width", strokeWidth);
    circle.setAttribute("stroke-dasharray", `${dash} ${circumference - dash}`);
    circle.setAttribute("stroke-dashoffset", -offset);
    circle.setAttribute("transform", `rotate(-90 ${cx} ${cy})`);
    svgEl.appendChild(circle);
    offset += dash;
  });
}

/* ---------------- Render functions ---------------- */

function renderKpis(summary, secureReports, accountantReports, fireFighterReports) {
  const posture = summary.latest_security_posture;
  const compliance = Number(summary.config_evaluated_resources || 0) > 0
    ? Number(summary.config_compliant_resources || 0) / Number(summary.config_evaluated_resources) * 100
    : null;
  const complianceText = compliance === null ? "—" : `${Math.round(compliance)}%`;
  document.getElementById("kpiSecurityScore").textContent = complianceText;
  document.getElementById("kpiSecuritySub").textContent = posture
    ? `AWS Config: ${summary.config_compliant_resources || 0}/${summary.config_evaluated_resources || 0} compliant`
    : "Awaiting AWS Config data";
  drawSparkline(document.getElementById("sparkSecurity"), secureReports.slice(0, 10).reverse().map((r) => Number(r.config_compliance_percent ?? 0)), "#5b8cff");

  document.getElementById("kpiSavings").textContent = fmtUsd(summary.total_estimated_monthly_savings_usd);
  const monthlySavings = Number(summary.total_estimated_monthly_savings_usd || 0);
  const annualSavings = monthlySavings * 12;
  document.getElementById("kpiSavingsSub").textContent = monthlySavings > 0
    ? `${summary.savings_label || "Projected run-rate"} · ${fmtUsd(annualSavings)}/yr`
    : (summary.savings_label || "Projected run-rate");
  drawSparkline(document.getElementById("sparkSavings"), accountantReports.slice(0, 10).reverse().map((r) => Number(r.estimated_monthly_savings_usd || 0)), "#2ee6a6");

  const rto = summary.latest_rto_seconds;
  document.getElementById("kpiRto").textContent = rto === null || rto === undefined ? "—" : `${Number(rto).toFixed(1)}s`;
  document.getElementById("kpiRtoSub").textContent = rto === null || rto === undefined ? "No FIS run yet" : (rto < 300 ? "Within 300s target" : "Above 300s target");
  drawSparkline(document.getElementById("sparkRto"), fireFighterReports.slice(0, 10).reverse().map((r) => Number(r.rto_seconds || 0)), "#ffb454");

  const totalCost = summary.total_estimated_cost_usd || 0;
  const aiCalls = [secureReports, accountantReports, fireFighterReports].flat().filter((r) => r._tokenomics).length;
  const perDecision = aiCalls > 0 ? totalCost / aiCalls : 0;
  document.getElementById("kpiAiCost").textContent = fmtUsd(perDecision, 6);
  const allTok = [...secureReports, ...accountantReports, ...fireFighterReports]
    .sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0)).slice(-10)
    .map((r) => (r._tokenomics ? Number(r._tokenomics.estimated_cost_usd || 0) : 0));
  drawSparkline(document.getElementById("sparkCost"), allTok, "#b48cff");

  const complianceStatusText = compliance === null
    ? "—"
    : compliance >= 100 ? "COMPLIANT" : compliance >= 70 ? "NEEDS REVIEW" : "AT RISK";
  document.getElementById("kpiCompliance").textContent = complianceStatusText;
  document.getElementById("kpiComplianceSub").textContent = posture
    ? `${summary.config_non_compliant_resources || 0} non-compliant resources`
    : "Awaiting Secure Architect run";
  drawSparkline(document.getElementById("sparkCompliance"), secureReports.slice(0, 10).reverse().map((r) => Number(r.config_compliance_percent ?? 0)), "#4dd8e8");
}

function renderTrend(accountantReports) {
  const sorted = [...accountantReports].sort((a, b) => (a.timestamp || 0) - (b.timestamp || 0));
  const values = sorted.filter((r) => String(r.action_taken || "").startsWith("resized ")).map((r) => Number(r.estimated_monthly_savings_usd || 0));
  const latest = [...sorted].reverse().find((r) => String(r.action_taken || "").startsWith("resized "));
  const total = latest ? Number(latest.estimated_monthly_savings_usd || 0) : 0;
  document.getElementById("trendTotal").textContent = fmtUsd(total);
  document.getElementById("trendDelta").textContent = latest
    ? "Latest projected run-rate for the current workload"
    : "No successful rightsizing action yet";
  drawTrendChart(document.getElementById("trendChart"), values);
}

function renderDonut(secureReports) {
  const latest = secureReports[0];
  const compliant = latest ? Number(latest.config_compliant_resources || 0) : 0;
  const nonCompliant = latest ? Number(latest.config_non_compliant_resources || 0) : 0;
  const total = compliant + nonCompliant;

  drawDonut(document.getElementById("donutChart"), [
    { value: compliant, color: "#2ee6a6" },
    { value: nonCompliant, color: "#ff5470" },
  ]);

  document.getElementById("donutPct").textContent = total ? `${Math.round((compliant / total) * 100)}%` : "—";
  const legend = document.getElementById("donutLegend");
  const legendItems = [
    { label: "Compliant resources", value: compliant, color: "#2ee6a6" },
    { label: "Non-compliant resources", value: nonCompliant, color: "#ff5470" },
  ];
  legend.innerHTML = legendItems.map((li) => `
    <div class="legend-row"><span class="legend-dot" style="background:${li.color}"></span>${li.label} — ${li.value}</div>
  `).join("");
  document.getElementById("checksPassed").textContent = compliant;
  document.getElementById("checksAttention").textContent = nonCompliant;
}

function renderDr(fireFighterReports) {
  if (fireFighterReports.length === 0) {
    document.getElementById("drLastTest").textContent = "No experiment run yet";
    document.getElementById("drStatusChip").textContent = "Pending";
    document.getElementById("drStatusChip").className = "status-chip pending";
    document.getElementById("drRtoAchieved").textContent = "Achieved: —";
    document.getElementById("drExperimentId").textContent = "—";
    document.getElementById("drInstanceId").textContent = "—";
    return;
  }
  const latest = fireFighterReports[0];
  const when = latest.timestamp ? new Date(latest.timestamp * 1000).toLocaleString() : "—";
  document.getElementById("drLastTest").textContent = when;
  const meets = (latest.recovery_verified === true || latest.recovery_status === "RECOVERED")
    && Number(latest.rto_seconds) < 300;
  document.getElementById("drStatusChip").textContent = meets ? "Successful" : "Needs Review";
  document.getElementById("drStatusChip").className = meets ? "status-chip" : "status-chip warn";
  document.getElementById("drRtoAchieved").textContent = `Achieved: ${latest.rto_seconds ?? "—"}s`;
  document.getElementById("drExperimentId").textContent = latest.report_id || "—";
  document.getElementById("drInstanceId").textContent = latest.instance_id || "—";
}

function renderRecommendations(accountantReports) {
  const el = document.getElementById("recommendationsList");
  const withSavings = accountantReports
    .filter((r) => r.recommended_action)
    .sort((a, b) => Number(b.estimated_monthly_savings_usd || 0) - Number(a.estimated_monthly_savings_usd || 0))
    .slice(0, 5);

  if (withSavings.length === 0) {
    el.innerHTML = '<p class="empty-state">No recommendations yet — run the Accountant agent.</p>';
    return;
  }

  el.innerHTML = withSavings.map((r) => {
    const savings = Number(r.estimated_monthly_savings_usd || 0);
    const impactClass = savings >= 100 ? "high" : savings >= 20 ? "medium" : "low";
    const confidence = r.confidence || "—";
    return `
      <div class="list-item">
        <div class="list-icon" style="background:rgba(46,230,166,0.15);color:#2ee6a6;">$</div>
        <div class="list-body">
          <div class="list-title">${r.recommended_action}</div>
          <div class="list-sub">${r.workload_name || "workload"} · confidence: ${confidence}</div>
        </div>
        <div class="list-impact ${impactClass}">${fmtUsd(savings)}/mo</div>
      </div>
    `;
  }).join("");
}

function renderActivity(allReports) {
  const el = document.getElementById("activityList");
  const recent = allReports.slice(0, 6);
  if (recent.length === 0) {
    el.innerHTML = '<p class="empty-state">No agent activity yet.</p>';
    return;
  }
  el.innerHTML = recent.map((r) => {
    const meta = AGENT_META[r.agent] || { label: r.agent, color: "#5b6690", icon: "•" };
    let summary = "Decision logged.";
    if (r.agent === "accountant") summary = r.recommended_action || "Rightsizing check complete.";
    if (r.agent === "secure_architect") summary = r.posture_summary || "Compliance check complete.";
    if (r.agent === "fire_fighter") summary = r.outcome_summary || "DR validation complete.";
    return `
      <div class="list-item">
        <div class="list-icon" style="background:${meta.color}22;color:${meta.color};">${meta.icon}</div>
        <div class="list-body">
          <div class="list-title">${meta.label}</div>
          <div class="list-sub">${summary}</div>
          <div class="list-meta">${timeAgo(r.timestamp)}</div>
        </div>
      </div>
    `;
  }).join("");
}

function renderAgentStatus(secureReports, accountantReports, fireFighterReports) {
  const el = document.getElementById("agentStatusList");
  const now = Math.floor(Date.now() / 1000);

  const agents = [
    { key: "secure_architect", label: "Secure Architect", sub: "Security & Compliance Agent", reports: secureReports },
    { key: "accountant", label: "Accountant", sub: "Cost Optimization Agent", reports: accountantReports },
    { key: "fire_fighter", label: "Fire Fighter", sub: "Disaster Recovery Agent", reports: fireFighterReports },
  ];

  el.innerHTML = agents.map((a) => {
    const meta = AGENT_META[a.key];
    const latest = a.reports[0];
    const healthy = latest && (now - (latest.timestamp || 0) < RECENT_WINDOW_SEC);
    const statusText = latest ? (healthy ? "Healthy" : `Idle · last seen ${timeAgo(latest.timestamp)}`) : "Not yet run";
    return `
      <div class="list-item">
        <div class="list-icon" style="background:${meta.color}22;color:${meta.color};">${meta.icon}</div>
        <div class="list-body">
          <div class="list-title">${a.label}</div>
          <div class="list-sub">${a.sub}</div>
        </div>
        <span class="status-dot ${healthy ? "healthy" : "idle"}"></span>
        <button class="analyze-btn" data-agent="${a.key}">Analyze agent</button>
      </div>
    `;
  }).join("");
}

function renderStatBar(summary, allReports) {
  const todayStart = new Date(); todayStart.setHours(0, 0, 0, 0);
  const todayStartSec = todayStart.getTime() / 1000;
  const decisionsToday = allReports.filter((r) => (r.timestamp || 0) >= todayStartSec).length;

  const dayAgo = Math.floor(Date.now() / 1000) - 86400;
  const eventsLast24h = allReports.filter((r) => (r.timestamp || 0) >= dayAgo).length;

  const nonErrorCount = allReports.filter((r) => !r.error).length;
  const automationRate = allReports.length > 0 ? Math.round((nonErrorCount / allReports.length) * 100) : 0;

  const stats = [
    { icon: "◆", value: decisionsToday, label: "AI Decisions Today" },
    { icon: "▤", value: summary.report_count || 0, label: "Total Decisions Logged" },
    { icon: "⚡", value: `${automationRate}%`, label: "Automation Success Rate" },
    { icon: "◇", value: 3, label: "Agents Deployed" },
    { icon: "◷", value: eventsLast24h, label: "Events Processed (24h)" },
  ];

  document.getElementById("statBar").innerHTML = stats.map((s) => `
    <div class="stat-item">
      <span class="stat-icon">${s.icon}</span>
      <div>
        <div class="stat-value">${s.value}</div>
        <div class="stat-label">${s.label}</div>
      </div>
    </div>
  `).join("");
}

function setStatus(ok) {
  const dot = document.getElementById("updatedDot");
  if (dot) dot.className = ok ? "dot-small" : "dot-small stale";
  document.getElementById("lastUpdated").textContent = new Date().toLocaleTimeString();
}

function renderAgentsDetail(secureReports, accountantReports, fireFighterReports) {
  const grid = document.getElementById("agentsDetailGrid");
  if (!grid) return;

  const groups = [
    { key: "secure_architect", reports: secureReports },
    { key: "accountant", reports: accountantReports },
    { key: "fire_fighter", reports: fireFighterReports },
  ];

  grid.innerHTML = groups.map((g) => {
    const meta = AGENT_META[g.key];
    const decisions = g.reports.slice(0, 15).map((r, i) => {
      const label = r.timestamp ? new Date(r.timestamp * 1000).toLocaleString() : `Decision ${i + 1}`;
      const modelId = r._tokenomics ? r._tokenomics.model_id : "n/a";
      const json = JSON.stringify(r, null, 2).replace(/</g, "&lt;");
      return `
        <details class="agent-decision">
          <summary><span>${label}</span><span>${modelId}</span></summary>
          <pre>${json}</pre>
        </details>
      `;
    }).join("") || '<p class="empty-state">No decisions logged yet.</p>';

    return `
      <div class="agent-detail-card">
        <div class="agent-detail-head">
          <div class="agent-detail-icon" style="background:${meta.color}22;color:${meta.color};">${meta.icon}</div>
          <div>
            <div class="agent-detail-title">${meta.label}</div>
            <div class="agent-detail-count">${g.reports.length} decision${g.reports.length === 1 ? "" : "s"} logged</div>
          </div>
        </div>
        ${decisions}
      </div>
    `;
  }).join("");
}

/* ---------------- Analyze Agents: executive + per-agent modals ---------------- */

function computeAgentStatus(reports) {
  if (!reports || reports.length === 0) return "idle";
  return reports[0].error ? "attention" : "succeeded";
}

function renderHeroAgents(grouped) {
  Object.keys(grouped).forEach((key) => {
    const el = document.querySelector(`.hero-agent-status[data-status="${key}"]`);
    if (!el) return;
    const status = computeAgentStatus(grouped[key]);
    el.textContent = status === "succeeded" ? "SUCCEEDED" : status === "attention" ? "ATTENTION" : "IDLE";
    el.className = `hero-agent-status status-${status}`;
  });
}

function buildAgentInsight(agentKey, reports) {
  const latest = reports[0];
  if (!latest) {
    return {
      finding: "No decisions logged yet for this agent.",
      nextStep: `Run the ${AGENT_META[agentKey].label} agent to generate live evidence.`,
      metrics: [],
      status: "idle",
      raw: null,
    };
  }

  if (agentKey === "secure_architect") {
    const compliant = Number(latest.config_compliant_resources || 0);
    const nonCompliant = Number(latest.config_non_compliant_resources || 0);
    const total = compliant + nonCompliant;
    const pct = total ? Math.round((compliant / total) * 100) : null;
    const risk = nonCompliant === 0 ? "LOW" : nonCompliant <= 2 ? "MEDIUM" : "HIGH";
    return {
      finding: latest.posture_summary || `AWS Config compliance is ${pct === null ? "—" : pct + "%"} (${compliant}/${total || 0} resources compliant).`,
      nextStep: latest.recommended_action || (nonCompliant > 0
        ? `Focus on resolving the remaining ${nonCompliant} non-compliant resource${nonCompliant === 1 ? "" : "s"}.`
        : "Continue periodic compliance scans."),
      metrics: [
        { label: "Risk", value: risk },
        { label: "Compliance", value: pct === null ? "—" : `${pct}%` },
        { label: "Gap", value: nonCompliant > 0 ? `${nonCompliant} resource${nonCompliant === 1 ? "" : "s"}` : "None" },
      ],
      status: computeAgentStatus(reports),
      raw: latest,
    };
  }

  if (agentKey === "accountant") {
    const savings = Number(latest.estimated_monthly_savings_usd || 0);
    const confidence = String(latest.confidence || "—").toUpperCase();
    const risk = savings >= 100 ? "HIGH IMPACT" : savings > 0 ? "MEDIUM" : "LOW";
    return {
      finding: latest.recommended_action || "Rightsizing opportunity detected.",
      nextStep: `Review recommended instance sizing for ${latest.workload_name || "the flagged workload"}.`,
      metrics: [
        { label: "Risk", value: risk },
        { label: "Savings", value: `${fmtUsd(savings)}/mo` },
        { label: "Confidence", value: confidence },
      ],
      status: computeAgentStatus(reports),
      raw: latest,
    };
  }

  // fire_fighter
  const recovered = Boolean(latest.meets_target || latest.recovery_verified);
  return {
    finding: latest.outcome_summary || (recovered
      ? "Primary region unavailable; DR region successfully recovered the workload."
      : "DR validation did not meet the recovery target."),
    nextStep: recovered ? "Continue automated DR validation." : "Investigate the RTO/RPO breach before the next drill.",
    metrics: [
      { label: "Status", value: recovered ? "RECOVERED" : "NEEDS REVIEW" },
      { label: "RTO", value: latest.rto_seconds !== undefined ? `${latest.rto_seconds}s` : "—" },
      { label: "RPO", value: latest.rpo_seconds !== undefined ? `${latest.rpo_seconds}s` : "—" },
    ],
    status: computeAgentStatus(reports),
    raw: latest,
  };
}

function openExecModal() {
  const overlay = document.getElementById("execModalOverlay");
  const streamCount = Object.values(groupedReports).filter((r) => r.length > 0).length;
  document.getElementById("execInsightText").textContent =
    `${streamCount}/3 agent streams have live decision evidence. Security, cost optimization and disaster ` +
    `recovery can be reviewed together as one autonomous control loop.`;

  const order = ["secure_architect", "accountant", "fire_fighter"];
  document.getElementById("execAgentList").innerHTML = order.map((key) => {
    const meta = AGENT_META[key];
    const status = computeAgentStatus(groupedReports[key]);
    const statusLabel = status === "succeeded" ? "SUCCEEDED" : status === "attention" ? "ATTENTION" : "IDLE";
    return `
      <div class="exec-agent-row">
        <span class="hero-agent-icon" style="background:${meta.color}22;color:${meta.color};">${meta.icon}</span>
        <span class="exec-agent-row-name">${meta.label}</span>
        <span class="hero-agent-status status-${status}">${statusLabel}</span>
        <button class="analyze-btn" data-agent="${key}">Analyze agent</button>
      </div>
    `;
  }).join("");

  overlay.style.display = "flex";
}

function openAgentModal(agentKey) {
  const meta = AGENT_META[agentKey];
  const insight = buildAgentInsight(agentKey, groupedReports[agentKey] || []);

  document.getElementById("agentModalIcon").textContent = meta.icon;
  document.getElementById("agentModalIcon").style.background = `${meta.color}22`;
  document.getElementById("agentModalIcon").style.color = meta.color;
  document.getElementById("agentModalTitle").textContent = meta.label;
  document.getElementById("agentModalFinding").textContent = insight.finding;
  document.getElementById("agentModalNextStep").textContent = insight.nextStep;
  document.getElementById("agentModalMetrics").innerHTML = insight.metrics.map((m) => `
    <div class="metric-cell">
      <div class="metric-cell-label">${m.label}</div>
      <div class="metric-cell-value">${m.value}</div>
    </div>
  `).join("") || '<p class="empty-state">No metrics yet.</p>';

  const rawEl = document.getElementById("agentModalRaw");
  rawEl.style.display = "none";
  rawEl.textContent = insight.raw ? JSON.stringify(insight.raw, null, 2) : "No raw evidence logged yet.";
  document.getElementById("agentModalRawToggle").textContent = "View raw JSON evidence";

  const askBtn = document.getElementById("agentModalAskCopilot");
  askBtn.onclick = () => askCopilotAbout(agentKey, meta.label);

  document.getElementById("agentModalOverlay").style.display = "flex";
  document.getElementById("execModalOverlay").style.display = "none";
}

function closeModals() {
  document.getElementById("execModalOverlay").style.display = "none";
  document.getElementById("agentModalOverlay").style.display = "none";
  document.getElementById("liveAnalysisModalOverlay").style.display = "none";
  if (analysisPollTimer) { clearInterval(analysisPollTimer); analysisPollTimer = null; }
}

const AGENT_COPILOT_QUESTIONS = {
  secure_architect: "Why is the current security risk at that level, and what should I fix first?",
  accountant: "What did the Accountant agent recommend and how confident is it?",
  fire_fighter: "Did the disaster recovery test succeed, and what was the RTO?",
};

function askCopilotAbout(agentKey, agentLabel) {
  closeModals();
  const panel = document.getElementById("chatPanel");
  panel.style.display = "flex";
  const question = AGENT_COPILOT_QUESTIONS[agentKey] || `Summarize the latest ${agentLabel} decision.`;
  addChatMessage(question, "user");
  addChatMessage("Checking the live OmniOps report feed…", "bot");
  handleChatQuestion(question).then((answer) => {
    const messages = document.getElementById("chatMessages");
    const last = messages.lastElementChild;
    if (last && last.classList.contains("bot")) last.textContent = answer;
    else addChatMessage(answer, "bot");
  });
}

function setupAnalyzeAgents() {
  const analyzeBtn = document.getElementById("analyzeAgentsBtn");
  if (analyzeBtn) analyzeBtn.addEventListener("click", startLiveAnalysis);

  document.getElementById("execModalClose").addEventListener("click", closeModals);
  document.getElementById("agentModalClose").addEventListener("click", closeModals);
  document.getElementById("liveModalClose").addEventListener("click", closeModals);
  [
    document.getElementById("execModalOverlay"),
    document.getElementById("agentModalOverlay"),
    document.getElementById("liveAnalysisModalOverlay"),
  ].forEach((overlay) => {
    overlay.addEventListener("click", (e) => { if (e.target === overlay) closeModals(); });
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModals(); });

  document.getElementById("agentModalRawToggle").addEventListener("click", () => {
    const rawEl = document.getElementById("agentModalRaw");
    const showing = rawEl.style.display !== "none";
    rawEl.style.display = showing ? "none" : "block";
    document.getElementById("agentModalRawToggle").textContent = showing ? "View raw JSON evidence" : "Hide raw JSON evidence";
  });

  // Event delegation: any "Analyze agent" button, wherever it's rendered (hero, exec modal, agent status panel)
  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".analyze-btn");
    if (btn && btn.dataset.agent) openAgentModal(btn.dataset.agent);
  });
}

/* ---------------- Live orchestrated analysis: "Analyze All Agents" ---------------- */
/* Does NOT call any agent directly — starts the existing OmniOpsOrchestratorStateMachine
   via POST /analyze, then polls GET /analyze/status until it reaches a terminal state. */

const ORCH_STEPS = [
  { key: "Step0_ObserveMetrics", label: "Observe Metrics" },
  { key: "Step1_SecureArchitect", label: "Secure Architect" },
  { key: "Step2_Accountant", label: "Accountant" },
  { key: "Step3_FireFighter", label: "Fire Fighter" },
  { key: "Step4_BuildAgentResponse", label: "AI Executive Insight" },
];

let analysisPollTimer = null;

function renderProgress(currentStepKey, done) {
  const list = document.getElementById("liveProgressList");
  const activeIdx = done ? ORCH_STEPS.length : ORCH_STEPS.findIndex((s) => s.key === currentStepKey);
  list.innerHTML = ORCH_STEPS.map((s, i) => {
    let icon = "○", cls = "pending";
    if (done || i < activeIdx) { icon = "✓"; cls = "done"; }
    else if (i === activeIdx) { icon = "◉"; cls = "active"; }
    return `<div class="progress-row ${cls}"><span class="progress-icon">${icon}</span>${s.label}</div>`;
  }).join("");
}

function showLiveSection(section) {
  document.getElementById("liveProgressSection").style.display = section === "progress" ? "block" : "none";
  document.getElementById("liveErrorSection").style.display = section === "error" ? "block" : "none";
  document.getElementById("liveResultsSection").style.display = section === "results" ? "block" : "none";
}

function showLiveError(message) {
  showLiveSection("error");
  document.getElementById("liveErrorText").textContent = message;
}

const RISK_COLORS = { LOW: "#2ee6a6", MEDIUM: "#ffb454", HIGH: "#ff5470", CRITICAL: "#ff5470" };

function buildAgentMetrics(key, kpis, agentResult) {
  if (key === "secure_architect") {
    return [
      { label: "Compliance", value: kpis.compliance_percent != null ? `${Math.round(kpis.compliance_percent)}%` : "—" },
      { label: "Resources", value: (kpis.compliant_resources != null && kpis.evaluated_resources != null) ? `${kpis.compliant_resources} / ${kpis.evaluated_resources}` : "—" },
      { label: "Risk", value: agentResult.risk_level || "—" },
    ];
  }
  if (key === "accountant") {
    return [
      { label: "CPU", value: kpis.cpu_avg != null ? `${Number(kpis.cpu_avg).toFixed(2)}%` : "—" },
      { label: "Memory", value: kpis.memory_avg != null ? `${Number(kpis.memory_avg).toFixed(2)}%` : "—" },
      { label: "Utilization", value: kpis.is_underutilized === true ? "Underutilized" : kpis.is_underutilized === false ? "Optimal" : "—" },
      { label: "Confidence", value: agentResult.confidence || kpis.rightsizing_confidence || "—" },
    ];
  }
  if (key === "fire_fighter") {
    return [
      { label: "RTO", value: kpis.rto_seconds != null ? `${Number(kpis.rto_seconds).toFixed(3)}s` : "—" },
      { label: "RPO", value: kpis.rpo_seconds != null ? `${Number(kpis.rpo_seconds)}s` : "—" },
      { label: "Active Region", value: kpis.active_region || "—" },
      { label: "Recovery", value: kpis.recovery_verified === true ? "VERIFIED" : (kpis.recovery_status || "—") },
    ];
  }
  return [];
}

function showLiveResults(result) {
  showLiveSection("results");
  const insight = result.ai_insight || {};
  const risk = (insight.overall_risk || result.status || "—").toUpperCase();
  const riskColor = RISK_COLORS[risk] || "#4dd8e8";

  const badge = document.getElementById("liveRiskBadge");
  badge.textContent = risk;
  badge.style.color = riskColor;
  badge.style.background = `${riskColor}22`;

  const agentSummary = result.agent_summary || {};
  const summaryEl = document.getElementById("liveAgentSummary");
  if (summaryEl) {
    summaryEl.textContent = `${agentSummary.successful_agents ?? "—"}/${agentSummary.total_agents ?? 3} AGENTS SUCCEEDED`;
  }

  document.getElementById("liveInsightText").textContent =
    insight.executive_summary || "No insight returned for this run.";
  document.getElementById("liveStrongestSignal").textContent = insight.strongest_signal || "—";
  document.getElementById("livePrimaryConcern").textContent = insight.primary_concern || "—";

  const findings = insight.key_findings || [];
  document.getElementById("liveKeyFindings").innerHTML = findings.length
    ? findings.map((f) => `<li>${f}</li>`).join("")
    : `<li>No key findings returned.</li>`;

  const actions = insight.recommended_actions || [];
  document.getElementById("liveRecommendedActions").innerHTML = actions.length
    ? actions.map((a) => `<li>${a}</li>`).join("")
    : `<li>No recommended actions returned.</li>`;

  const kpis = result.kpis || {};
  const agents = result.agents || {};
  document.getElementById("liveAgentCards").innerHTML = Object.keys(AGENT_META).map((key) => {
    const meta = AGENT_META[key];
    const agent = agents[key] || {};
    const agentResult = (agent.result && typeof agent.result === "object") ? agent.result : {};
    const metrics = buildAgentMetrics(key, kpis, agentResult);
    const metricRows = metrics
      .map((m) => `<div class="live-card-metric"><span>${m.label}</span><span>${m.value}</span></div>`)
      .join("");
    return `
      <div class="live-agent-card">
        <div class="live-card-head" style="color:${meta.color}">${meta.icon} ${meta.label}</div>
        <div class="live-card-status">Status <strong>${agent.status || "UNKNOWN"}</strong></div>
        ${metricRows || `<p class="empty-state" style="margin:0;">No metrics returned.</p>`}
      </div>`;
  }).join("");
}

function pollAnalysis(executionArn, statusUrl) {
  if (analysisPollTimer) clearInterval(analysisPollTimer);
  analysisPollTimer = setInterval(async () => {
    try {
      const res = await fetch(`${statusUrl}?executionArn=${encodeURIComponent(executionArn)}`, { cache: "no-store" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

      if (data.status === "RUNNING") {
        renderProgress(data.currentStep, false);
      } else if (data.status === "SUCCEEDED") {
        clearInterval(analysisPollTimer);
        analysisPollTimer = null;
        renderProgress(null, true);
        document.getElementById("liveProgressStatus").textContent = "ANALYSIS COMPLETE";
        setTimeout(() => showLiveResults(data), 450);
        refresh(); // pull the freshly written reports into the rest of the dashboard
      } else {
        clearInterval(analysisPollTimer);
        analysisPollTimer = null;
        showLiveError(data.error || `Execution ${data.status}`);
      }
    } catch (err) {
      clearInterval(analysisPollTimer);
      analysisPollTimer = null;
      showLiveError(err.message || String(err));
    }
  }, 2000);
}

async function startLiveAnalysis() {
  document.getElementById("execModalOverlay").style.display = "none";
  document.getElementById("agentModalOverlay").style.display = "none";
  document.getElementById("liveAnalysisModalOverlay").style.display = "flex";
  showLiveSection("progress");
  document.getElementById("liveProgressStatus").textContent = "STARTING…";
  renderProgress(null, false);

  const analyzeUrl = window.OMNIOPS_ANALYZE_URL;
  const statusUrl = window.OMNIOPS_ANALYZE_STATUS_URL;
  if (!analyzeUrl || !statusUrl) {
    showLiveError("The Analyze API isn't configured on this deployment (config.js is missing OMNIOPS_ANALYZE_URL).");
    return;
  }

  try {
    const startRes = await fetch(analyzeUrl, { method: "POST" });
    const startData = await startRes.json();
    if (!startRes.ok || !startData.executionArn) throw new Error(startData.error || `HTTP ${startRes.status}`);
    document.getElementById("liveProgressStatus").textContent = "ANALYSIS IN PROGRESS…";
    pollAnalysis(startData.executionArn, statusUrl);
  } catch (err) {
    showLiveError(err.message || String(err));
  }
}

setupAnalyzeAgents();

/* ---------------- Read-only Bedrock Operations Copilot ---------------- */

async function handleChatQuestion(question) {
  const url = window.OMNIOPS_CHAT_URL;
  if (!url) return "The Operations Copilot API is not configured.";
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data.answer || "No answer returned.";
  } catch (err) {
    console.error("Operations Copilot failed:", err);
    return "The Operations Copilot could not reach Bedrock right now. Check the API/Lambda logs.";
  }
}

function escapeHtml(str) {
  const div = document.createElement("div");
  div.textContent = str;
  return div.innerHTML;
}

function renderChatText(text) {
  return escapeHtml(text).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
}

function addChatMessage(text, from) {
  const el = document.getElementById("chatMessages");
  const div = document.createElement("div");
  div.className = `chat-msg ${from}`;
  div.innerHTML = renderChatText(text);
  el.appendChild(div);
  el.scrollTop = el.scrollHeight;
}

function setupChatWidget() {
  const toggleBtn = document.getElementById("chatToggleBtn");
  const closeBtn = document.getElementById("chatCloseBtn");
  const panel = document.getElementById("chatPanel");
  const form = document.getElementById("chatForm");
  const input = document.getElementById("chatInput");
  if (!toggleBtn || !panel) return;

  let greeted = false;
  toggleBtn.addEventListener("click", () => {
    const showing = panel.style.display !== "none";
    panel.style.display = showing ? "none" : "flex";
    if (!showing && !greeted) {
      addChatMessage("I am the read-only OmniOps Operations Copilot. Ask why an action happened, what the latest RTO was, or what savings are projected.", "bot");
      greeted = true;
    }
  });
  closeBtn.addEventListener("click", () => { panel.style.display = "none"; });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = input.value.trim();
    if (!q) return;
    addChatMessage(q, "user");
    input.value = "";
    addChatMessage("Checking the live OmniOps report feed…", "bot");
    const answer = await handleChatQuestion(q);
    const messages = document.getElementById("chatMessages");
    const last = messages.lastElementChild;
    if (last && last.classList.contains("bot")) last.textContent = answer;
    else addChatMessage(answer, "bot");
  });
}

/* ---------------- Sidebar interactivity (Overview / Evidence Log / Security / Cost / DR are live; others are visual-only) ---------------- */
const VIEW_IDS = ["overviewView", "agentsView", "securityView", "costView", "drView"];
const VIEW_FOR_NAV = {
  overview: "overviewView",
  agents: "agentsView",
  security: "securityView",
  cost: "costView",
  dr: "drView",
};

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", (e) => {
    e.preventDefault();
    document.querySelectorAll(".nav-item").forEach((i) => i.classList.remove("active"));
    item.classList.add("active");

    const view = item.getAttribute("data-view");
    const targetId = VIEW_FOR_NAV[view] || "overviewView";
    VIEW_IDS.forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.style.display = id === targetId ? "block" : "none";
    });
  });
});

setupChatWidget();

/* ---------------- Main refresh loop ---------------- */

async function refresh() {
  const url = window.OMNIOPS_REPORTS_URL || window.OMNIOPS_API_URL;
  if (!url) { setStatus(false); return; }

  try {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    latestData = data;
    const reports = data.reports || [];
    const summary = data.summary || {};

    const secureReports = reports.filter((r) => r.agent === "secure_architect");
    const accountantReports = reports.filter((r) => r.agent === "accountant");
    const fireFighterReports = reports.filter((r) => r.agent === "fire_fighter");
    groupedReports = { secure_architect: secureReports, accountant: accountantReports, fire_fighter: fireFighterReports };
    renderHeroAgents(groupedReports);

    renderKpis(summary, secureReports, accountantReports, fireFighterReports);
    renderTrend(accountantReports);
    renderDonut(secureReports);
    renderDr(fireFighterReports);
    renderRecommendations(accountantReports);
    renderActivity(reports);
    renderAgentStatus(secureReports, accountantReports, fireFighterReports);
    renderStatBar(summary, reports);
    renderAgentsDetail(secureReports, accountantReports, fireFighterReports);

    setStatus(true);
  } catch (err) {
    console.error("OmniOps dashboard fetch failed:", err);
    setStatus(false);
  }
}

refresh();
setInterval(refresh, POLL_INTERVAL_MS);