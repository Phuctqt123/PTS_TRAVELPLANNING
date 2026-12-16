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
    const data = await api("/api/disc-onboarding/quiz");
    questions = data.questions || [];
    if (questions.length !== 7) throw new Error("DISC onboarding quiz phải có 7 câu.");
    const form = $("discForm");
    form.replaceChildren();
    for (const question of questions) {
      const block = document.createElement("div"); block.className = "question";
      const title = document.createElement("strong"); title.textContent = `${question.id}. ${question.text}`; block.append(title);
      const choice = (name, type, value, description) => {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = type; input.name = name; input.value = value;
        if (type === "radio") input.required = true;
        label.append(input, document.createTextNode(description)); block.append(label);
      };
      if (question.input_type === "single_choice" || question.input_type === "multi_choice") {
        for (const option of question.options) choice(question.id,
          question.input_type === "single_choice" ? "radio" : "checkbox", option.id, option.text);
      } else if (question.input_type === "allocation") {
        for (const field of question.fields) {
          const label = document.createElement("label"); label.textContent = `${field} (0–100)`;
          const input = document.createElement("input"); input.type = "number"; input.name = `allocation_${field}`;
          input.min = "0"; input.max = "100"; input.step = "1"; input.required = true;
          label.append(input); block.append(label);
        }
      } else if (question.input_type === "tradeoff_matrix") {
        for (const tradeoff of question.tradeoffs) {
          const title = document.createElement("p"); title.textContent = tradeoff.id; block.append(title);
          choice(tradeoff.id, "radio", "left", tradeoff.left.text);
          choice(tradeoff.id, "radio", "right", tradeoff.right.text);
        }
      } else if (question.input_type === "structured") {
        for (const [field, options] of Object.entries(question.fields)) {
          const label = document.createElement("label"); label.textContent = field;
          let input;
          if (Array.isArray(options)) {
            input = document.createElement("select");
            const blank = document.createElement("option"); blank.value = ""; blank.textContent = "Chọn"; input.append(blank);
            for (const value of options) {
              const option = document.createElement("option"); option.value = value; option.textContent = value; input.append(option);
            }
            input.required = true;
          } else {
            input = document.createElement("input"); input.type = "number";
            input.min = String(options.min); input.max = String(options.max);
          }
          input.name = `activity_${field}`; label.append(input); block.append(label);
        }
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
  const form = $("discForm");
  const disc_answers = {};
  for (const id of ["q1", "q2", "q3"]) disc_answers[id] = form.querySelector(`input[name="${id}"]:checked`)?.value;
  const category_allocation = {};
  for (const field of questions.find((q) => q.id === "q4").fields) {
    category_allocation[field] = Number(form.elements[`allocation_${field}`].value);
  }
  const preserved_categories = [...form.querySelectorAll('input[name="q5"]:checked')].map((item) => item.value);
  const criterion_tradeoffs = {};
  for (const item of questions.find((q) => q.id === "q6").tradeoffs) {
    criterion_tradeoffs[item.id] = form.querySelector(`input[name="${item.id}"]:checked`)?.value;
  }
  const activity = {};
  for (const [field, spec] of Object.entries(questions.find((q) => q.id === "q7").fields)) {
    const value = form.elements[`activity_${field}`].value;
    activity[field] = Array.isArray(spec) ? value : value === "" ? null : Number(value);
  }
  const onboarding = { prompt: $("query").value.trim(), disc_answers, category_allocation,
    preserved_categories, criterion_tradeoffs, activity, user_confirmed: true };
  submissionId ||= crypto.randomUUID();
  const button = $("discForm").querySelector("button[type=submit]"); button.disabled = true;
  $("outputs").hidden = false; $("runStatus").className = "muted";
  $("runStatus").textContent = "Đang tạo DISC profile và chạy Fusion…";
  try {
    const onboard = await api("/api/disc-onboarding", { onboarding, submission_id: submissionId });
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
