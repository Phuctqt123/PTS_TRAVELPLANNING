const form = document.getElementById("planForm");
const button = document.getElementById("submitBtn");
const checkKeyBtn = document.getElementById("checkKeyBtn");
const saveKeyBtn = document.getElementById("saveKeyBtn");
const clearKeyBtn = document.getElementById("clearKeyBtn");
const apiKeyInput = document.getElementById("apiKeyInput");
const dataStatusEl = document.getElementById("dataStatus");
const keyBadgeEl = document.getElementById("keyBadge");
const keyDetailEl = document.getElementById("keyDetail");
const statusEl = document.getElementById("status");
const resultEl = document.getElementById("result");

const PIPELINE_STEPS = [
  { name: "Kiểm tra dữ liệu", detail: "Đảm bảo các file CSV trong data/generated đã sẵn sàng." },
  { name: "Parse yêu cầu", detail: "Chuyển câu hỏi tự nhiên thành TravelQuery gồm tuyến đi, số ngày, ngân sách, sở thích." },
  { name: "Mã hóa sở thích", detail: "Đọc review/user CSV để tạo PreferenceProfile: likes, dislikes, summary." },
  { name: "Tìm ứng viên", detail: "Lọc chuyến bay, khách sạn, nhà hàng và điểm tham quan theo thành phố, ngân sách, cuisine." },
  { name: "Rerank điểm tham quan", detail: "Tính similarity, cộng điểm tag phù hợp và giữ top_k điểm tốt nhất." },
  { name: "Tạo 4 phương án", detail: "Bốn chiến lược: đậm sở thích, khám phá, tiết kiệm, đi lại tối ưu." },
  { name: "So sánh & đánh giá", detail: "Tính chi phí, quãng đường, thời gian, ưu/nhược điểm từng phương án." },
];

let progressTimer = null;
let activeStepIndex = 0;
let serverOffline = false;

// Nội bộ tính bằng USD; hiển thị VND (tỷ giá lấy từ /api/key-status).
let USD_TO_VND = 25400;
function fmtMoney(value) {
  const vnd = Math.round((Number(value || 0) * USD_TO_VND) / 1000) * 1000;
  return vnd.toLocaleString("vi-VN") + "₫";
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

// Biến URL (vd. link tra giá vé) thành thẻ <a> bấm được, trên nền text đã escape.
function linkify(escaped) {
  return escaped.replace(
    /(https:\/\/[^\s<]+)/g,
    '<a href="$1" target="_blank" rel="noopener">$1</a>'
  );
}

// Render nội dung lịch trình: escape an toàn rồi mới linkify.
function renderItineraryText(rendered) {
  return linkify(escapeHtml(rendered));
}

function renderProcessSteps(steps) {
  const timeline = document.getElementById("processTimeline");
  if (!timeline) return;
  timeline.innerHTML = steps.map((step, index) => {
    const status = step.status || "pending";
    const stateText = status === "done" ? "xong" : status === "active" ? "đang chạy" : "chờ";
    const source = detectStepSource(step);
    const sourceBadge = source ? `<span class="source-badge ${source.kind}">${source.label}</span>` : "";
    return `
      <div class="step ${status}">
        <div class="step-index">${status === "done" ? "OK" : index + 1}</div>
        <div>
          <div class="step-title">
            <strong>${escapeHtml(step.name)}</strong>
            <span class="step-meta">
              ${sourceBadge}
              <span class="step-state">${stateText}</span>
            </span>
          </div>
          <p class="step-detail">${escapeHtml(step.detail || "")}</p>
        </div>
      </div>
    `;
  }).join("");
}

function detectStepSource(step) {
  const text = `${step.name || ""} ${step.detail || ""}`.toLowerCase();
  if (text.includes("fallback") || text.includes("tfidf") || text.includes("hash")) {
    if (text.includes("fallback_no_key")) return { kind: "fallback", label: "Fallback: chưa có key" };
    if (text.includes("fallback_error")) return { kind: "fallback", label: "Fallback: lỗi API/SSL" };
    if (text.includes("tfidf")) return { kind: "fallback", label: "Fallback: TF-IDF" };
    if (text.includes("hash")) return { kind: "fallback", label: "Fallback: hash" };
    return { kind: "fallback", label: "Fallback" };
  }
  if (text.includes("gemini")) {
    if (text.includes("embedding")) return { kind: "gemini", label: "Gemini Embedding" };
    return { kind: "gemini", label: "Gemini" };
  }
  return null;
}

function startProgressAnimation() {
  activeStepIndex = 0;
  renderSimulatedProgress();
  clearInterval(progressTimer);
  progressTimer = setInterval(() => {
    activeStepIndex = Math.min(activeStepIndex + 1, PIPELINE_STEPS.length - 1);
    renderSimulatedProgress();
  }, 750);
}

function renderSimulatedProgress() {
  const steps = PIPELINE_STEPS.map((step, index) => {
    let status = "pending";
    if (index < activeStepIndex) status = "done";
    else if (index === activeStepIndex) status = "active";
    return { ...step, status };
  });
  renderProcessSteps(steps);
}

function stopProgressAnimation() {
  clearInterval(progressTimer);
  progressTimer = null;
}

async function loadKeyStatus() {
  keyBadgeEl.textContent = "Đang kiểm tra";
  keyBadgeEl.className = "key-badge";
  dataStatusEl.textContent = "Đang kiểm tra API key";
  try {
    const response = await fetch("/api/key-status");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không đọc được trạng thái API key.");
    if (data.usd_to_vnd) USD_TO_VND = data.usd_to_vnd;
    if (data.has_google_api_key) {
      keyBadgeEl.textContent = "Đã nhập";
      keyBadgeEl.className = "key-badge ok";
      keyDetailEl.textContent = data.llm_provider === "gemini_api"
        ? `LLM: Gemini API (${data.llm_model}); embedding: ${data.embedding_model}.`
        : `LLM: Claude CLI (${data.cli_available ? "sẵn sàng" : "không khả dụng"}); Gemini key chỉ dùng cho embedding (${data.embedding_model}).`;
      dataStatusEl.textContent = data.llm_provider === "gemini_api" ? "Gemini API demo đã chọn" : "Claude CLI đã chọn";
    } else {
      keyBadgeEl.textContent = "Chưa có";
      keyBadgeEl.className = "key-badge missing";
      keyDetailEl.textContent = data.llm_provider === "gemini_api"
        ? "Thiếu GOOGLE_API_KEY: LLM và embedding sẽ dùng fallback local."
        : `LLM: Claude CLI (${data.cli_available ? "sẵn sàng" : "không khả dụng"}); embedding dùng fallback local.`;
      dataStatusEl.textContent = data.llm_available ? "LLM đã sẵn sàng" : "Đang dùng fallback local";
    }
  } catch (error) {
    keyBadgeEl.textContent = "Lỗi";
    keyBadgeEl.className = "key-badge missing";
    keyDetailEl.textContent = error.message;
    dataStatusEl.textContent = "Không kiểm tra được API key";
  }
}

function showServerOffline() {
  if (serverOffline) return;
  serverOffline = true;
  clearInterval(progressTimer);
  document.body.innerHTML = `
    <main class="offline-screen">
      <section class="offline-box">
        <h1>Server đã dừng</h1>
        <p>Backend trên host hiện tại không còn phản hồi. Giao diện này đã được đóng để tránh hiển thị dữ liệu cũ.</p>
        <p>Hãy chạy lại server rồi reload trang.</p>
        <code>.\\.venv\\Scripts\\python.exe web_app.py --host 127.0.0.1 --port 8010</code>
      </section>
    </main>
  `;
}

async function heartbeat() {
  if (serverOffline) return;
  try {
    const response = await fetch(`/api/key-status?t=${Date.now()}`, { cache: "no-store" });
    if (!response.ok) throw new Error("Server health check failed.");
  } catch (error) {
    showServerOffline();
  }
}

async function saveApiKey() {
  const key = apiKeyInput.value.trim();
  if (!key) {
    keyDetailEl.textContent = "Vui lòng nhập API key trước khi nạp.";
    keyBadgeEl.textContent = "Thiếu key";
    keyBadgeEl.className = "key-badge missing";
    return;
  }
  saveKeyBtn.disabled = true;
  saveKeyBtn.textContent = "Đang nạp";
  try {
    const response = await fetch("/api/key-status", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: key }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không nạp được API key.");
    apiKeyInput.value = "";
    await loadKeyStatus();
  } catch (error) {
    keyBadgeEl.textContent = "Lỗi";
    keyBadgeEl.className = "key-badge missing";
    keyDetailEl.textContent = error.message;
  } finally {
    saveKeyBtn.disabled = false;
    saveKeyBtn.textContent = "Nạp key";
  }
}

async function clearApiKey() {
  clearKeyBtn.disabled = true;
  clearKeyBtn.textContent = "Đang xóa";
  try {
    const response = await fetch("/api/key-status", { method: "DELETE" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không xóa được API key.");
    await loadKeyStatus();
  } catch (error) {
    keyBadgeEl.textContent = "Lỗi";
    keyBadgeEl.className = "key-badge missing";
    keyDetailEl.textContent = error.message;
  } finally {
    clearKeyBtn.disabled = false;
    clearKeyBtn.textContent = "Xóa key";
  }
}

checkKeyBtn.addEventListener("click", loadKeyStatus);
saveKeyBtn.addEventListener("click", saveApiKey);
clearKeyBtn.addEventListener("click", clearApiKey);
apiKeyInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    saveApiKey();
  }
});

// =====================================================================
// Khảo sát onboarding cho NGƯỜI DÙNG MỚI (null data)
// =====================================================================

const newUserBtn = document.getElementById("newUserBtn");
const surveyBox = document.getElementById("surveyBox");

async function toggleSurvey() {
  if (!surveyBox.hidden) {
    surveyBox.hidden = true;
    newUserBtn.textContent = "Làm khảo sát";
    return;
  }
  newUserBtn.textContent = "Đang tải...";
  try {
    const res = await fetch("/api/survey");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Không tải được khảo sát.");
    renderSurvey(data.questions || []);
    surveyBox.hidden = false;
    newUserBtn.textContent = "Ẩn khảo sát";
  } catch (error) {
    surveyBox.hidden = false;
    surveyBox.innerHTML = `<div class="error">${escapeHtml(error.message)}</div>`;
    newUserBtn.textContent = "Ẩn khảo sát";
  }
}

function renderSurvey(questions) {
  const qs = questions
    .map(
      (q) => `
      <div class="survey-q" data-qid="${escapeHtml(q.id)}">
        <p class="survey-question">${escapeHtml(q.question)}</p>
        ${q.options
          .map(
            (o) => `<label class="survey-opt"><input type="radio" name="${escapeHtml(q.id)}" value="${escapeHtml(o.key)}"> <b>${escapeHtml(o.key)}.</b> ${escapeHtml(o.label)}</label>`
          )
          .join("")}
      </div>`
    )
    .join("");
  surveyBox.innerHTML = `${qs}
    <button class="secondary-btn" id="submitSurveyBtn" type="button">Tạo người dùng mới</button>
    <div id="surveyResult"></div>`;
  document.getElementById("submitSurveyBtn").addEventListener("click", submitSurvey);
}

async function submitSurvey() {
  const answers = {};
  surveyBox.querySelectorAll(".survey-q").forEach((qEl) => {
    const qid = qEl.getAttribute("data-qid");
    const checked = qEl.querySelector("input[type=radio]:checked");
    if (checked) answers[qid] = checked.value;
  });
  const resultEl2 = document.getElementById("surveyResult");
  if (Object.keys(answers).length < 5) {
    resultEl2.innerHTML = `<div class="error">Vui lòng trả lời đủ 5 câu.</div>`;
    return;
  }
  const btn = document.getElementById("submitSurveyBtn");
  btn.disabled = true;
  btn.textContent = "Đang lưu...";
  try {
    const res = await fetch("/api/survey", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answers }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Không tạo được người dùng.");
    // Gán mã người dùng mới vào form lập kế hoạch.
    document.getElementById("userId").value = data.user_id;
    const likes = (data.profile.likes || []).map((t) => `<span class="chip pass">${escapeHtml(t)}</span>`).join("") || "<em>—</em>";
    const dislikes = (data.profile.dislikes || []).map((t) => `<span class="chip fail">${escapeHtml(t)}</span>`).join("") || "<em>—</em>";
    resultEl2.innerHTML = `
      <div class="survey-done">
        <p><b>Đã tạo người dùng #${data.user_id}</b> — mã đã điền sẵn vào ô "Mã người dùng".</p>
        <p>Thích: ${likes}</p>
        <p>Tránh: ${dislikes}</p>
        <p>Ngân sách: <b>${escapeHtml(data.budget_level)}</b> · Ưu tiên: <b>${escapeHtml(data.strategy)}</b></p>
        <p class="key-detail">Trọng số chấm điểm: ${escapeHtml(JSON.stringify(data.weights))}</p>
      </div>`;
  } catch (error) {
    resultEl2.innerHTML = `<div class="error">${escapeHtml(error.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "Tạo người dùng mới";
  }
}

if (newUserBtn) newUserBtn.addEventListener("click", toggleSurvey);

// =====================================================================
// AI chọn giúp — Tournament Selection (trọng tài LLM đấu loại)
// =====================================================================

const smartBtn = document.getElementById("smartBtn");

function planByLabel(data, label) {
  return (data.options || []).find((o) => o.label === label);
}

async function runSmartSelect() {
  const query = document.getElementById("query").value.trim();
  if (!query) {
    resultEl.innerHTML = `<div class="error">Vui lòng nhập yêu cầu lập kế hoạch.</div>`;
    return;
  }
  const user_id = Number(document.getElementById("userId").value) || 1;
  const top_k = Number(document.getElementById("topK").value) || 30;
  smartBtn.disabled = true;
  const jobId = "job-" + Date.now() + "-" + Math.floor(Math.random() * 1e6);
  resultEl.innerHTML =
    '<div class="timeline" id="processTimeline"></div><pre>🏆 <span id="smartStage">Đang bắt đầu...</span><br><span id="smartElapsed">⏱ Đã chạy 0s</span> — thường mất ~60–90s, xin đợi.</pre>';
  startProgressAnimation();
  const started = Date.now();
  const timer = setInterval(async () => {
    const el = document.getElementById("smartElapsed");
    if (el) el.textContent = `⏱ Đã chạy ${Math.round((Date.now() - started) / 1000)}s`;
    try {
      const pr = await fetch(`/api/progress?job=${jobId}`, { cache: "no-store" });
      const p = await pr.json();
      const st = document.getElementById("smartStage");
      if (st && p.stage) st.textContent = `${p.stage} (${p.pct || 0}%)`;
    } catch (e) { /* bỏ qua lỗi poll */ }
  }, 1500);
  try {
    const res = await fetch("/api/smart-select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, user_id, top_k, job_id: jobId }),
    });
    const data = await res.json();
    stopProgressAnimation();
    if (!res.ok) throw new Error(data.error || "Không chọn được phương án.");
    renderSmartSelect(data);
  } catch (error) {
    stopProgressAnimation();
    resultEl.insertAdjacentHTML("beforeend", `<div class="error">${escapeHtml(error.message)}</div>`);
  } finally {
    clearInterval(timer);
    smartBtn.disabled = false;
  }
}

let lastSmartData = null;

async function acceptSmartPlan() {
  if (!lastSmartData) return;
  const rec = planByLabel(lastSmartData, lastSmartData.recommended);
  if (!rec) return;
  const query = document.getElementById("query").value.trim();
  const user_id = Number(document.getElementById("userId").value) || 1;
  const top_k = Number(document.getElementById("topK").value) || 30;
  const btn = document.getElementById("acceptSmartBtn");
  if (btn) { btn.disabled = true; btn.textContent = "Đang chốt..."; }
  try {
    const res = await fetch("/api/accept-plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query, user_id, top_k,
        final_strategy: rec.strategy,
        exclude: rec.exclude || {},
        learned_likes: [],
        learned_dislikes: [],
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Không chốt được.");
    const box = document.getElementById("acceptResult");
    if (box) box.innerHTML = `<div class="survey-done"><p><b>✅ Đã chốt & lưu vào lịch sử.</b> Tổng chi phí: ${fmtMoney(data.summary?.total_cost || 0)}.</p></div>`;
  } catch (error) {
    const box = document.getElementById("acceptResult");
    if (box) box.innerHTML = `<div class="error">${escapeHtml(error.message)}</div>`;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "✅ Chốt phương án này"; }
  }
}

function renderSmartSelect(data) {
  lastSmartData = data;
  const rec = planByLabel(data, data.recommended);
  const others = (data.options || []).filter((o) => o.label !== data.recommended);
  const matchups = (data.tournament?.matchups || [])
    .map((m) => `<li><b>${escapeHtml(m.a)} vs ${escapeHtml(m.b)}</b> → thắng <b>${escapeHtml(m.winner)}</b>: ${escapeHtml(m.reason || "")}</li>`)
    .join("");
  const badges = [];
  if (data.expanded) badges.push('<span class="chip pass">+ sinh thêm ứng viên</span>');
  if (data.refined) badges.push('<span class="chip pass">+ tinh chỉnh winner</span>');
  resultEl.innerHTML = `
    <div class="timeline" id="processTimeline"></div>
    <div class="smart-winner">
      <h3>🏆 Đề xuất: Phương án ${escapeHtml(data.recommended)} — ${escapeHtml(rec?.title || "")}</h3>
      <p class="learn-rationale">${escapeHtml(data.recommended_reason || "")}</p>
      <p class="key-detail">Trọng tài: <b>${escapeHtml(data.tournament?.source || "")}</b> · Xếp hạng: ${escapeHtml((data.tournament?.ranking || []).join(" > "))} ${badges.join(" ")}</p>
      ${rec ? summaryGrid(rec.summary) : ""}
      <details open><summary>Xem lịch trình đề xuất</summary><pre class="option-itinerary">${renderItineraryText(rec?.rendered || "")}</pre></details>
      <button id="acceptSmartBtn" type="button" class="secondary-btn">✅ Chốt phương án này</button>
      <div id="acceptResult"></div>
    </div>
    <details><summary>Biên bản đấu loại (${(data.tournament?.matchups || []).length} trận)</summary><ul class="matchups">${matchups}</ul></details>
    <h4>Các phương án khác</h4>
    ${others
      .map(
        (o) =>
          `<details><summary>Phương án ${escapeHtml(o.label)} — ${escapeHtml(o.title)} (${fmtMoney(o.summary.total_cost)})</summary>${summaryGrid(o.summary)}<pre class="option-itinerary">${renderItineraryText(o.rendered)}</pre></details>`
      )
      .join("")}
  `;
  const acceptBtn = document.getElementById("acceptSmartBtn");
  if (acceptBtn) acceptBtn.addEventListener("click", acceptSmartPlan);
  renderProcessSteps(data.process_steps || []);
}

if (smartBtn) smartBtn.addEventListener("click", runSmartSelect);

// =====================================================================
// W2 — Tournament + Partial Approval + Plan Repair
// =====================================================================

const W2 = {
  request: null,
  options: [],
  winner: null,
  queue: [],
  finalPlan: null,
  finalStrategy: null,
  exclude: {},
  likes: [],
  dislikes: [],
  round: 0,
};
const MAX_REPAIR_ROUNDS = 3;
const CATEGORY_ORDER = ["flight", "hotel", "restaurants", "attractions"];

function mergeUnique(target, items) {
  (items || []).forEach((it) => {
    if (it && !target.includes(it)) target.push(it);
  });
}

function getPlan(label) {
  return W2.options.find((o) => o.label === label);
}

function summaryGrid(s) {
  if (!s) return "";
  return `
    <div class="metric-grid">
      <div class="metric"><span>Chi phí</span><strong>${fmtMoney(s.total_cost)}</strong></div>
      <div class="metric"><span>Quãng đường</span><strong>${Number(s.total_travel_distance_km).toFixed(1)} km</strong></div>
      <div class="metric"><span>Quãng đường TB/ngày</span><strong>${Number(s.avg_travel_distance_km || 0).toFixed(1)} km</strong></div>
      <div class="metric"><span>Thời gian đi lại</span><strong>${Number(s.total_travel_time_min).toFixed(0)} phút</strong></div>
      <div class="metric"><span>Thời gian TB/ngày</span><strong>${Number(s.avg_travel_time_min || 0).toFixed(0)} phút</strong></div>
      <div class="metric"><span>Hợp sở thích</span><strong>${Math.round((s.preference_match || 0) * 100)}%</strong></div>
      <div class="metric"><span>Đạt ràng buộc</span><strong>${Math.round((s.constraint_pass_rate || 0) * 100)}%</strong></div>
      <div class="metric"><span>Đa dạng</span><strong>${Math.round((s.diversity || 0) * 100)}%</strong></div>
    </div>
  `;
}

function prosConsHtml(plan) {
  const pros = (plan.pros || []).map((p) => `<li class="pro">+++ ${escapeHtml(p)}</li>`).join("");
  const cons = (plan.cons || []).map((c) => `<li class="con">--- ${escapeHtml(c)}</li>`).join("");
  if (!pros && !cons) return "";
  return `<ul class="proscons">${pros}${cons}</ul>`;
}

function planCard(plan, selectable) {
  return `
    <div class="option-card" data-label="${plan.label}">
      <div class="option-head">
        <strong>Phương án ${plan.label} — ${escapeHtml(plan.title)}</strong>
        <span class="option-cost">${fmtMoney(plan.summary.total_cost)}</span>
      </div>
      ${summaryGrid(plan.summary)}
      ${prosConsHtml(plan)}
      <details><summary>Xem lịch trình chi tiết</summary><pre class="option-itinerary">${renderItineraryText(plan.rendered)}</pre></details>
      ${selectable ? `<button class="choose-btn" type="button" data-pick="${plan.label}">Chọn phương án ${plan.label}</button>` : ""}
    </div>
  `;
}

function showMatch() {
  if (W2.queue.length === 0) {
    enterPartialApproval(W2.winner);
    return;
  }
  const left = getPlan(W2.winner);
  const right = getPlan(W2.queue[0]);
  const roundNo = W2.options.length - W2.queue.length;
  resultEl.innerHTML = `
    <div class="timeline" id="processTimeline"></div>
    <section class="compare-block">
      <h3>Tournament — vòng ${roundNo}/${W2.options.length - 1}</h3>
      <p>So sánh 2 phương án, chọn cái bạn thích hơn. Người thắng đi tiếp gặp phương án kế.</p>
    </section>
    <div class="options-grid">
      ${planCard(left, true)}
      ${planCard(right, true)}
    </div>
  `;
  renderProcessSteps(W2.processSteps || []);
  resultEl.querySelectorAll(".choose-btn").forEach((btn) => {
    btn.addEventListener("click", () => pickWinner(btn.dataset.pick));
  });
  statusEl.textContent = `Tournament vòng ${roundNo}: chọn phương án tốt hơn`;
}

function pickWinner(label) {
  W2.winner = label;
  W2.queue.shift();
  showMatch();
}

function enterPartialApproval(winnerLabel) {
  const plan = getPlan(winnerLabel);
  W2.finalPlan = plan;
  W2.finalStrategy = plan.strategy;
  // Dùng đúng exclude đã tạo ra plan này (sau khử trùng) để tái dựng nhất quán.
  W2.exclude = plan.exclude || {};
  W2.likes = [];
  W2.dislikes = [];
  W2.round = 0;
  renderApproval(plan, `Phương án ${plan.label} (${plan.title}) đã thắng tournament. Duyệt từng phần bạn hài lòng.`);
}

function renderApproval(plan, note) {
  const rows = CATEGORY_ORDER.map((cat) => {
    const c = plan.categories[cat];
    return `
      <div class="approve-row" data-cat="${cat}">
        <div class="approve-info">
          <strong>${escapeHtml(c.label)}</strong>
          <span>${escapeHtml(c.summary)}</span>
        </div>
        <div class="approve-actions">
          <label class="ok"><input type="radio" name="ap_${cat}" value="approve" checked> Duyệt</label>
          <label class="no"><input type="radio" name="ap_${cat}" value="reject"> Bỏ</label>
        </div>
      </div>
    `;
  }).join("");
  resultEl.innerHTML = `
    <div class="timeline" id="processTimeline"></div>
    <section class="learn-box">
      <h3>Duyệt từng phần (Partial Approval)${W2.round > 0 ? ` — vòng sửa ${W2.round}` : ""}</h3>
      <p class="learn-rationale">${escapeHtml(note)}</p>
      ${summaryGrid(plan.summary)}
      <div class="approve-list">${rows}</div>
      <button class="choose-btn" id="submitApprovalBtn" type="button">Xác nhận duyệt</button>
      <details><summary>Xem lịch trình chi tiết</summary><pre class="option-itinerary">${renderItineraryText(plan.rendered)}</pre></details>
    </section>
  `;
  renderProcessSteps(W2.processSteps || []);
  document.getElementById("submitApprovalBtn").addEventListener("click", submitApproval);
  statusEl.textContent = "Duyệt / bỏ từng phần của plan";
}

async function submitApproval() {
  const approved = [];
  const rejected = [];
  CATEGORY_ORDER.forEach((cat) => {
    const val = document.querySelector(`input[name="ap_${cat}"]:checked`);
    if (val && val.value === "reject") rejected.push(cat);
    else approved.push(cat);
  });
  const btn = document.getElementById("submitApprovalBtn");
  if (btn) { btn.disabled = true; btn.textContent = "Đang xử lý..."; }
  try {
    const response = await fetch("/api/partial-approval", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...W2.request,
        final_strategy: W2.finalStrategy,
        approved,
        rejected,
        exclude: W2.exclude,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không thể xử lý duyệt.");
    mergeUnique(W2.likes, data.learned.new_likes);
    mergeUnique(W2.dislikes, data.learned.new_dislikes);
    W2.exclude = data.exclude || W2.exclude;
    if (data.ready) {
      renderAcceptStage(data.current_plan, data.learned);
    } else {
      W2.round += 1;
      if (W2.round >= MAX_REPAIR_ROUNDS) {
        renderAcceptStage(data.repaired_plan, data.learned, "Đã đạt số vòng sửa tối đa. Bạn có thể chốt plan hiện tại.");
      } else {
        renderApproval(data.repaired_plan, "Đã thay phần bạn bỏ bằng lựa chọn khác. Kiểm tra lại và duyệt tiếp.");
      }
    }
  } catch (error) {
    resultEl.insertAdjacentHTML("beforeend", `<div class="error">${escapeHtml(error.message)}</div>`);
    if (btn) { btn.disabled = false; btn.textContent = "Xác nhận duyệt"; }
  }
}

function renderAcceptStage(plan, learned, extraNote) {
  W2.finalPlan = plan;
  const likes = W2.likes.map((t) => `<span class="chip pass">${escapeHtml(t)}</span>`).join("") || "<em>không có</em>";
  const dislikes = W2.dislikes.map((t) => `<span class="chip fail">${escapeHtml(t)}</span>`).join("") || "<em>không có</em>";
  resultEl.innerHTML = `
    <div class="timeline" id="processTimeline"></div>
    <section class="learn-box">
      <h3>Plan đã sẵn sàng để chốt</h3>
      ${extraNote ? `<p class="learn-rationale">${escapeHtml(extraNote)}</p>` : ""}
      ${summaryGrid(plan.summary)}
      <div class="learn-row"><span>Sẽ học THÍCH:</span><div class="chips">${likes}</div></div>
      <div class="learn-row"><span>Sẽ học TRÁNH:</span><div class="chips">${dislikes}</div></div>
      <button class="choose-btn" id="acceptBtn" type="button">Chốt plan & lưu sở thích</button>
      <details open><summary>Lịch trình cuối</summary><pre class="option-itinerary">${renderItineraryText(plan.rendered)}</pre></details>
    </section>
    <div class="learn-result" id="learnResult"></div>
  `;
  renderProcessSteps(W2.processSteps || []);
  document.getElementById("acceptBtn").addEventListener("click", acceptPlan);
  statusEl.textContent = "Sẵn sàng chốt plan";
}

async function acceptPlan() {
  const btn = document.getElementById("acceptBtn");
  if (btn) { btn.disabled = true; btn.textContent = "Đang lưu..."; }
  try {
    const response = await fetch("/api/accept-plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...W2.request,
        final_strategy: W2.finalStrategy,
        learned_likes: W2.likes,
        learned_dislikes: W2.dislikes,
        exclude: W2.exclude,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không thể chốt plan.");
    const learnEl = document.getElementById("learnResult");
    const updated = data.updated_preferences || {};
    const allLikes = (updated.preferences || []).map((t) => `<span class="chip pass">${escapeHtml(t)}</span>`).join("") || "<em>chưa có</em>";
    const allDislikes = (updated.dislikes || []).map((t) => `<span class="chip fail">${escapeHtml(t)}</span>`).join("") || "<em>chưa có</em>";
    learnEl.innerHTML = `
      <section class="learn-box">
        <h3>Hoàn tất W2 — đã lưu plan & sở thích</h3>
        ${summaryGrid(data.summary)}
        <h4 class="learn-subtitle">Toàn bộ sở thích đã lưu trong users.csv</h4>
        <div class="learn-row"><span>THÍCH (${(updated.preferences || []).length}):</span><div class="chips">${allLikes}</div></div>
        <div class="learn-row"><span>TRÁNH (${(updated.dislikes || []).length}):</span><div class="chips">${allDislikes}</div></div>
        <p class="learn-note">Đã ghi final plan vào final_plans.csv và lịch sử vào feedback_history.csv.</p>
      </section>
    `;
    statusEl.textContent = "Đã chốt plan & cập nhật sở thích";
    learnEl.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    if (btn) { btn.disabled = false; btn.textContent = "Chốt plan & lưu sở thích"; }
    resultEl.insertAdjacentHTML("beforeend", `<div class="error">${escapeHtml(error.message)}</div>`);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  button.disabled = true;
  button.textContent = "Đang tạo phương án...";
  statusEl.textContent = "Đang xử lý";
  resultEl.innerHTML = '<div class="timeline" id="processTimeline"></div><pre>Đang parse yêu cầu và tạo 4 phương án...</pre>';
  startProgressAnimation();
  try {
    const request = {
      query: document.getElementById("query").value,
      user_id: Number(document.getElementById("userId").value || 1),
      top_k: Number(document.getElementById("topK").value || 30),
    };
    const response = await fetch("/api/tournament", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Không thể lập kế hoạch.");
    W2.request = request;
    W2.options = data.options || [];
    W2.processSteps = data.process_steps || [];
    W2.winner = W2.options.length ? W2.options[0].label : null;
    W2.queue = W2.options.slice(1).map((o) => o.label);
    stopProgressAnimation();
    showMatch();
  } catch (error) {
    stopProgressAnimation();
    statusEl.textContent = "Lỗi";
    resultEl.innerHTML = `<div class="timeline" id="processTimeline"></div><div class="error">${escapeHtml(error.message)}</div>`;
  } finally {
    button.disabled = false;
    button.textContent = "Tạo phương án";
  }
});

loadKeyStatus();
setInterval(heartbeat, 2000);
