"use strict";
const $ = (selector) => document.querySelector(selector);
const statuses = {answered:"查询完成",clarify:"需要补充口径",blocked:"查询已拒绝",unavailable:"服务不可用",no_data:"范围内无数据",stopped:"已停止"};
const labels = {surface:"推荐位置",event_date:"业务日期",impressions:"曝光量",clicks:"点击量",ctr:"CTR",value:"指标值"};
const metrics = {ctr:"点击率 CTR",impressions:"曝光量",clicks:"点击量"};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function showSpec(spec) {
  const target = $("#spec");
  target.replaceChildren();
  target.hidden = !spec;
  if (!spec) return;
  const dimensions = Array.isArray(spec.dimensions) ? spec.dimensions.map(v => labels[v] || v).join("、") : "";
  const cards = [
    ["指标", metrics[spec.metric] || spec.metric || "—"],
    ["时间范围（右端不含）", `${spec.start_date || "—"} 至 ${spec.end_date || "—"}`],
    ["汇总方式", dimensions || "整体汇总"],
    ["业务时区", spec.timezone || "Asia/Shanghai"]
  ];
  for (const [name, value] of cards) {
    const item = element("div", name, "spec-item");
    item.append(element("strong", value));
    target.append(item);
  }
}

function showTable(data) {
  const rows = Array.isArray(data.rows) ? data.rows : [];
  const columns = (Array.isArray(data.columns) && data.columns.length ? data.columns : (rows.length ? Object.keys(rows[0]) : [])).filter(column => column !== "source_rows");
  const head = $("#result-table thead");
  const body = $("#result-table tbody");
  head.replaceChildren(); body.replaceChildren();
  $("#table-wrap").hidden = rows.length === 0;
  if (!rows.length) return;
  const heading = element("tr");
  columns.forEach(column => heading.append(element("th", labels[column] || column, ["ctr","impressions","clicks","value"].includes(column) ? "number" : "")));
  head.append(heading);
  for (const row of rows) {
    const line = element("tr");
    columns.forEach((column, index) => {
      const value = Array.isArray(row) ? row[index] : row[column];
      const isCTR = column === "ctr" || (column === "value" && data.metric_spec?.metric === "ctr");
      const cell = element("td", undefined, ["ctr","impressions","clicks","value"].includes(column) ? "number" : "");
      if (value === null || value === undefined) cell.textContent = isCTR ? "不适用（零分母）" : "—";
      else if (isCTR && Number.isFinite(Number(value))) {
        cell.append(element("span", `${(Number(value) * 100).toFixed(4)}%`));
        cell.append(element("span", `原值 ${value}`, "raw-value"));
      } else if (["impressions","clicks","value"].includes(column) && Number.isFinite(Number(value))) cell.textContent = Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 8});
      else cell.textContent = String(value);
      line.append(cell);
    });
    body.append(line);
  }
}

function showAttempts(attempts) {
  const target = $("#attempts"); target.replaceChildren();
  $("#attempt-detail").hidden = !Array.isArray(attempts) || !attempts.length;
  if (!Array.isArray(attempts)) return;
  attempts.forEach((attempt, index) => {
    const entry = element("div", undefined, "attempt");
    entry.append(element("strong", `第 ${index + 1} 次候选`));
    const status = attempt.status || attempt.error_kind || attempt.validation?.reason || attempt.reason || attempt.message;
    if (status) entry.append(element("p", status));
    if (attempt.sql || attempt.candidate_sql || attempt.candidate) entry.append(element("pre", attempt.sql || attempt.candidate_sql || attempt.candidate));
    // Keep the full structured trace available; textContent prevents HTML injection.
    const detail = element("details");
    detail.append(element("summary", "结构化记录"), element("pre", JSON.stringify(attempt, null, 2)));
    entry.append(detail); target.append(entry);
  });
}

function showResult(data) {
  $("#result").hidden = false;
  $("#message").textContent = data.message || "查询已结束。";
  $("#status").textContent = statuses[data.status] || data.status || "已返回";
  $("#status").className = `status-badge ${Object.hasOwn(statuses, data.status) ? data.status : ""}`;
  showSpec(data.metric_spec); showTable(data); showAttempts(data.attempts);
  $("#truncated").hidden = !data.truncated;
  $("#sql-detail").hidden = !data.sql;
  $("#sql").textContent = data.sql || "";
  const timing = Number(data.timing_ms ?? data.duration_ms);
  $("#timing").textContent = Number.isFinite(timing) ? `耗时 ${(timing / 1000).toFixed(2)} 秒` : "";
  $("#trace").textContent = data.trace_id ? `轨迹 ${data.trace_id}` : "";
}

$("#query-form").addEventListener("submit", async event => {
  event.preventDefault();
  const question = $("#question").value.trim();
  if (!question) return;
  $("#submit").disabled = true;
  $("#submit").textContent = "分析中…";
  $("#progress").hidden = false; $("#error").hidden = true;
  try {
    const response = await fetch("/api/ask", {method:"POST", headers:{"Content-Type":"application/json"},body:JSON.stringify({question})});
    const data = await response.json();
    if (!response.ok && data.error) throw new Error(data.error);
    showResult(data);
  } catch (error) {
    $("#error").hidden = false;
    $("#error").textContent = error.message || "连接失败，请确认本地服务仍在运行。";
  } finally {
    $("#submit").disabled = false; $("#submit").textContent = "开始分析 ↗"; $("#progress").hidden = true;
  }
});

document.querySelectorAll("[data-example]").forEach(button => button.addEventListener("click", () => {
  $("#question").value = button.dataset.example;
  $("#question").focus();
}));

async function loadSource() {
  try {
    const response = await fetch("/api/health");
    const data = await response.json();
    const source = data.dataset || {};
    const name = source.name || source.title || source.dataset;
    const url = source.url || source.source_url || source.download_url || "https://github.com/datawhalechina/torch-rechub/blob/main/examples/matching/data/yidian_news/yidian_news_sampled.csv";
    const target = $("#source-details");
    if (typeof name === "string") target.append(document.createTextNode(`数据集：${name}。 `));
    if (typeof source.description === "string") target.append(document.createTextNode(source.description + " "));
    if (typeof url === "string" && /^https?:\/\//i.test(url)) {
      const link = element("a", "查看公开来源");
      link.href = url; link.target = "_blank"; link.rel = "noreferrer noopener"; target.append(link);
    }
  } catch (_) {
    // The dataset disclosure already remains visible if health metadata is unavailable.
  }
}
loadSource();
