const $ = (id) => document.getElementById(id);
let questions = [];
let submissionId = null;

async function api(path, payload) {
  const response = await fetch(path, payload === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

async function refreshStatus() {
  const status = await api("/api/key-status");
  $("providerStatus").textContent = `Provider: ${status.llm_provider}; model: ${status.llm_model}; key: ${status.has_google_api_key ? "đã nạp" : "chưa có"}.`;
  if (status.sandbox_mode) {
    $("providerStatus").textContent += " SANDBOX: vé bay và giá vé là dữ liệu giả lập, không dùng để đặt chỗ.";
  }
  if (status.llm_provider !== "gemini_api") {
    $("providerStatus").textContent += " Hãy chạy trang này bằng run_gemini_demo.ps1.";
    $("providerStatus").className = "error";
    $("start").disabled = true;
  }
}

$("saveKey").addEventListener("click", async () => {
  const key = $("apiKey").value.trim();
  if (!key) { $("llmResult").textContent = "Nhập key trước khi nạp."; return; }
  $("saveKey").disabled = true;
  try { await api("/api/key-status", { api_key: key }); $("apiKey").value = ""; await refreshStatus(); }
  catch (error) { $("llmResult").textContent = error.message; }
  finally { $("saveKey").disabled = false; }
});

$("checkLlm").addEventListener("click", async () => {
  $("llmResult").textContent = " Đang gọi model…";
  try {
    const result = await api("/api/llm-check");
    $("llmResult").textContent = result.ok ? ` Thành công (${result.source})` : ` Chưa dùng được: ${result.error || result.source}`;
  } catch (error) { $("llmResult").textContent = error.message; }
});

$("start").addEventListener("click", async () => {
  submissionId = null;
  if (!$("query").value.trim()) { $("runStatus").textContent = "Nhập prompt trước."; $("outputs").hidden = false; return; }
  $("start").disabled = true;
  try {
    const data = await api("/api/disc-questionnaire");
    questions = data.questions || [];
    if (questions.length !== 7) throw new Error("DISC questionnaire phải có 7 câu.");
    const form = $("discForm");
    form.replaceChildren();
    for (const question of questions) {
      const block = document.createElement("div"); block.className = "question";
      const title = document.createElement("strong"); title.textContent = `${question.id}. ${question.text}`; block.append(title);
      for (const option of question.options) {
        const label = document.createElement("label");
        const input = document.createElement("input"); input.type = "radio"; input.name = question.id; input.value = option.id; input.required = true;
        label.append(input, document.createTextNode(`${option.id}. ${option.text}`)); block.append(label);
      }
      form.append(block);
    }
    const button = document.createElement("button"); button.type = "submit"; button.textContent = "Chạy DISC và Fusion"; form.append(button);
    $("onboarding").hidden = false; $("onboarding").scrollIntoView({ behavior: "smooth" });
  } catch (error) { $("outputs").hidden = false; $("runStatus").textContent = error.message; $("runStatus").className = "error"; }
  finally { $("start").disabled = false; }
});

$("discForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const answers = {};
  for (const question of questions) {
    const selected = $("discForm").querySelector(`input[name="${question.id}"]:checked`);
    if (!selected) { alert(`Trả lời ${question.id} trước.`); return; }
    answers[question.id] = selected.value;
  }
  submissionId ||= crypto.randomUUID();
  const button = $("discForm").querySelector("button[type=submit]"); button.disabled = true;
  $("outputs").hidden = false; $("runStatus").className = "muted";
  $("runStatus").textContent = "Đang tạo DISC profile và chạy Fusion…";
  try {
    const onboard = await api("/api/disc-onboarding", { answers, preferences: {}, submission_id: submissionId });
    $("discOutput").textContent = JSON.stringify({ user_id: onboard.user_id, ...onboard.profile }, null, 2);
    const result = await api("/api/plan", {
      query: $("query").value.trim(), user_id: onboard.user_id, top_k: Number($("topK").value || 15),
      mode: "disc_fusion", budget_scope: $("budgetScope").value || null,
    });
    const scopeConflict = result.error === "explicit budget scope conflicts with translator evidence";
    const explanation = scopeConflict
      ? "Prompt nói ngân sách cho cả nhóm, nhưng ô Phạm vi ngân sách chọn mỗi người (hoặc ngược lại). Hãy chọn 'Tự nhận từ prompt' hay chọn cùng phạm vi với prompt, rồi chạy lại."
      : result.error;
    const context = result.handoff?.normalized_trip_context || {};
    $("fusionOutput").textContent = JSON.stringify({
      status: result.status, downstream_execution: result.downstream_execution,
      route: result.plan ? `${result.plan.query.origin} → ${result.plan.query.destination}` : context.destination,
      party_size: context.party_size, budget: context.budget,
      readiness: result.compatibility?.readiness,
      unsupported_requirements: result.compatibility?.unsupported_requirements,
      candidate_counts: result.plan?.candidate_counts || result.candidate_counts,
      error: explanation,
    }, null, 2);
    $("fusionRaw").textContent = JSON.stringify({ handoff: result.handoff, compatibility: result.compatibility, ir: result.ir }, null, 2);
    $("planOutput").textContent = result.plan?.rendered || "Chưa tạo kế hoạch; xem trạng thái Fusion và ứng viên ở trên.";
    $("stepsOutput").textContent = (result.plan?.process_steps || result.process_steps || []).map((s) => `${s.name}: ${s.detail}`).join("\n") || "—";
    const incomplete = result.downstream_execution !== "completed";
    $("runStatus").textContent = `DISC user #${onboard.user_id}; ${incomplete ? "kế hoạch chưa hoàn chỉnh" : "đã lập kế hoạch"}. ${explanation || ""}`;
    $("runStatus").className = incomplete ? "error" : "ok";
    $("outputs").scrollIntoView({ behavior: "smooth" });
  } catch (error) { $("runStatus").textContent = error.message; $("runStatus").className = "error"; }
  finally { button.disabled = false; }
});

refreshStatus().catch((error) => { $("providerStatus").textContent = error.message; $("providerStatus").className = "error"; });
