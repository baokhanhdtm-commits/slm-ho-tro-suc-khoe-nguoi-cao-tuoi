(() => {
  "use strict";

  const MAX_RECORDING_SECONDS = 30;
  const DEFAULT_API_PATH = "/v1/stt/transcriptions";
  const HEALTH_PATH = "/health";
  const STORAGE_KEY = "lang-nghe.server-origin.v1";
  const TOKEN_KEY = "lang-nghe.pairing-token.v1";
  const TRANSCRIPT_TERMS = new Map([
    ["spo2", "SpO2"],
    ["spo₂", "SpO₂"],
    ["mmhg", "mmHg"],
    ["bpm", "bpm"],
    ["ecg", "ECG"],
    ["ct", "CT"],
    ["mri", "MRI"],
    ["copd", "COPD"],
    ["hba1c", "HbA1c"],
  ]);

  const $ = (id) => document.getElementById(id);
  const ui = {
    modelSelect: $("processing-model"),
    modelStatus: $("model-status"),
    connectionSettings: $("connection-settings"),
    connectionTitle: $("connection-title"),
    connectionDetail: $("connection-detail"),
    connectionCheck: $("connection-check"),
    state: $("record-state"),
    rings: $("record-rings"),
    recordButton: $("record-button"),
    stopButton: $("stop-button"),
    retakeButton: $("retake-button"),
    uploadButton: $("upload-button"),
    timer: $("timer"),
    recordHint: $("record-hint"),
    recordError: $("record-error"),
    previewArea: $("preview-area"),
    audioPreview: $("audio-preview"),
    transcriptEmpty: $("transcript-empty"),
    transcriptResult: $("transcript-result"),
    transcriptText: $("transcript-text"),
    transcriptNote: $("transcript-note"),
    transcriptBadge: $("transcript-badge"),
    assessmentForm: $("assessment-form"),
    assessmentReview: $("assessment-review"),
    profileForm: $("profile-form"),
    profileDialog: $("profile-dialog"),
    profileSave: $("profile-save"),
    profileStatus: $("profile-status"),
    followUpContext: $("follow-up-context"),
    followUpBpmRow: $("follow-up-bpm-row"),
    followUpUseBpm: $("follow-up-use-bpm"),
    confirmSession: $("confirm-session"),
    useSensorRow: $("use-sensor-row"),
    useSensor: $("use-sensor"),
    useSpo2: $("use-spo2"),
    useSpo2Row: $("use-spo2-row"),
    followUpUseSpo2: $("follow-up-use-spo2"),
    followUpSpo2Row: $("follow-up-spo2-row"),
    assessmentSpo2: $("assessment-spo2"),
    cloudConsentRow: $("cloud-consent-row"),
    cloudConsent: $("cloud-consent"),
    assessButton: $("assess-button"),
    assessmentError: $("assessment-error"),
    assessmentResult: $("assessment-result"),
    assessmentRisk: $("assessment-risk"),
    assessmentReason: $("assessment-reason"),
    assessmentRecommendation: $("assessment-recommendation"),
    assessmentQuestion: $("assessment-question"),
    assessmentDisclaimer: $("assessment-disclaimer"),
    assessmentBpm: $("assessment-bpm"),
    followUp: $("follow-up"),
    followUpRecord: $("follow-up-record"),
    followUpStop: $("follow-up-stop"),
    followUpTimer: $("follow-up-timer"),
    followUpHint: $("follow-up-record-hint"),
    followUpPreview: $("follow-up-preview"),
    followUpAudio: $("follow-up-audio"),
    followUpRetake: $("follow-up-retake"),
    followUpTranscribe: $("follow-up-transcribe"),
    followUpReview: $("follow-up-review"),
    followUpCloudRow: $("follow-up-cloud-row"),
    followUpCloud: $("follow-up-cloud"),
    followUpAnswer: $("follow-up-answer"),
    followUpButton: $("follow-up-button"),
    followUpError: $("follow-up-error"),
    followUpNewSession: $("follow-up-new-session"),
    serverUrl: $("server-url"),
    pairingToken: $("pairing-token"),
    saveServer: $("save-server"),
    toast: $("toast"),
  };

  let activeCapture = null;
  let busy = false;
  let connectionRequest = null;
  let laptopReady = false;
  let toastHandle = null;
  let transcriptionRequestId = null;
  let sttText = "";
  let dialogue = null;
  let followUpTranscriptId = null;
  let sensorDemo = false;
  let deepseekRealAllowed = false;
  let preferredProvider = null;
  let previousSensorSession = null;
  let sensorAssessment = false;
  let profileGeneration = 0;
  let profileSaving = false;
  const profileLabels = {
    age_group: "Nhóm tuổi", gender: "Giới tính", conditions: "Bệnh nền",
    medications: "Thuốc đang dùng", allergies: "Dị ứng", notes: "Ghi chú sức khỏe",
  };
  const firstReview = { excluded: new Set() };
  const followReview = { excluded: new Set() };

  function formatTranscriptForReview(text) {
    const lower = text.toLowerCase();
    if (text === lower || text !== text.toUpperCase()) return text;

    const sentenceCase = lower.replace(
      /(^|[.!?…]["'”’»\)\]]*\s+)([^\p{L}\p{N}]*)(\p{L})/gu,
      (_, boundary, prefix, letter) => boundary + prefix + letter.toUpperCase(),
    );
    return sentenceCase.replace(
      /[\p{L}\p{M}\p{N}]+/gu,
      (word) => TRANSCRIPT_TERMS.get(word.toLowerCase()) ?? word,
    );
  }

  const savedOrigin = localStorage.getItem(STORAGE_KEY);
  const savedToken = localStorage.getItem(TOKEN_KEY);
  ui.serverUrl.value = window.location.origin;
  ui.pairingToken.value = !savedOrigin || savedOrigin === window.location.origin ? savedToken || "" : "";

  function pairingHeaders() {
    const token = ui.pairingToken.value.trim();
    if (!token) throw Object.assign(new Error("Nhập mã trong Cài đặt kết nối laptop."), { code: "missing_pairing" });
    return { Authorization: `Bearer ${token}` };
  }

  function normalizeOrigin(value) {
    const url = new URL(value.trim());
    if ((url.protocol !== "https:" && url.protocol !== "http:") || url.username || url.password) {
      throw new Error("Địa chỉ máy tính phải bắt đầu bằng https:// hoặc http://.");
    }
    return url.origin;
  }

  function apiOrigin() {
    const value = ui.serverUrl.value.trim();
    let origin;
    try {
      origin = normalizeOrigin(value || window.location.origin);
    } catch {
      throw Object.assign(new Error("Nhập địa chỉ HTTPS của laptop trong phần cài đặt."), { code: "invalid_origin" });
    }
    if (origin !== window.location.origin) {
      throw Object.assign(new Error("Mở app tại địa chỉ mới rồi nhập mã ghép nối."), { code: "origin_mismatch" });
    }
    return origin;
  }

  const bpmValue = $("bpm-value");
  const bpmAge = $("bpm-age");
  const bpmState = $("bpm-state");
  const spo2Value = $("spo2-value");
  const spo2State = $("spo2-state");
  const bpmLabels = {
    CHECKING: "Đang kết nối",
    UNPAIRED: "Chờ ghép nối",
    LAPTOP_UNREACHABLE: "Chưa kết nối laptop",
    SENSOR_UNCONFIGURED: "Chưa cấu hình cảm biến",
    NO_CONTACT: "Chưa đặt ngón",
    CONTACT_SETTLING: "Đang ổn định",
    ACQUIRING: "Đang thu tín hiệu",
    BPM_AVAILABLE: "Số đo hợp lệ",
    UPDATING: "Đang cập nhật",
    LOW_QUALITY: "Tín hiệu chưa đủ chất lượng",
    DISCONNECTED: "Mất kết nối cảm biến",
  };
  let bpmPoll = null;
  let bpmExpiry = null;
  let spo2Expiry = null;
  let bpmRequest = null;
  let bpmGeneration = 0;

  function showText(element, value) {
    if (element.textContent !== value) element.textContent = value;
  }

  function setLaptopStatus(title, detail) {
    showText(ui.connectionTitle, title);
    showText(ui.connectionDetail, detail);
  }

  function renderBpm(state, value = null, age = null) {
    showText(bpmState, bpmLabels[state] || "Chưa có dữ liệu");
    showText(bpmValue, value === null ? "--" : value.toLocaleString("vi-VN", { maximumFractionDigits: 1 }));
    bpmAge.hidden = age === null;
    showText(bpmAge, age === null ? "" : age < 1000 ? "Vừa đo" : "Đo " + Math.floor(age / 1000) + " giây trước");
  }

  function renderLiveSpo2(data, elapsed = 0, hrConnected = false) {
    window.clearTimeout(spo2Expiry);
    const remaining = (data?.remaining_ms ?? 0) - elapsed;
    if (data?.state === "SPO2_AVAILABLE" && data.source === "sensor" && data.valid &&
        Number.isFinite(data.spo2_percent) && remaining > 0) {
      showText(spo2Value, data.spo2_percent.toLocaleString("vi-VN", { maximumFractionDigits: 1 }));
      const age = (data.age_ms ?? 0) + elapsed;
      showText(spo2State, age < 1000 ? "MAX30102 · Vừa đo" : "MAX30102 · " + Math.floor(age / 1000) + " giây trước");
      spo2Expiry = window.setTimeout(() => renderLiveSpo2({ state: "UPDATING" }), remaining);
    } else {
      showText(spo2Value, "--");
      const state = data?.state === "SPO2_AVAILABLE" ? "UPDATING" : data?.state;
      const waitingForSpo2 = hrConnected && state === "DISCONNECTED" && data.reason === "stream_timeout";
      showText(spo2State, waitingForSpo2 ? "Đang chờ dữ liệu SpO₂" : (bpmLabels[state] || "Chưa có dữ liệu"));
    }
  }

  function clearVitals(state) {
    window.clearTimeout(bpmExpiry);
    renderBpm(state);
    renderLiveSpo2({ state });
  }

  function showConnectionIssue(error, openSettings = false) {
    laptopReady = false;
    let title = "Chưa kết nối được laptop";
    let detail = "Kiểm tra FastAPI và Wi-Fi của hai thiết bị, rồi bấm Kiểm tra.";
    let state = "LAPTOP_UNREACHABLE";
    if (error.code === "missing_pairing" || error.status === 401) {
      title = "Chưa ghép nối iPhone";
      detail = error.status === 401 ? "Mã ghép nối chưa đúng. Nhập lại mã trên laptop trong phần cài đặt." : error.message;
      state = "UNPAIRED";
    } else if (error.status === 403) {
      title = "IP iPhone chưa được phép";
      detail = "Cập nhật IPv4 của iPhone trong allowed_clients.txt trên laptop.";
      state = "UNPAIRED";
    } else if (error.code === "origin_mismatch" || error.code === "invalid_origin") {
      title = "Kiểm tra địa chỉ laptop";
      detail = error.message;
    } else if (error.status) {
      title = "Laptop báo lỗi cấu hình";
      detail = error.message;
    }
    setLaptopStatus(title, detail);
    clearVitals(state);
    if (openSettings && (state === "UNPAIRED" || error.code === "origin_mismatch" || error.code === "invalid_origin")) {
      ui.connectionSettings.open = true;
      ui.connectionSettings.scrollIntoView({ block: "nearest" });
    }
  }

  async function pollBpm(generation) {
    if (document.hidden || generation !== bpmGeneration || !ui.pairingToken.value.trim()) return;
    const began = performance.now();
    const controller = new AbortController();
    bpmRequest = controller;
    const timeout = window.setTimeout(() => controller.abort(), 2500);
    let delay = 1000;
    try {
      const data = await requestJson("/v1/health/measurements/current", { signal: controller.signal });
      if (generation !== bpmGeneration) return;
      if (!laptopReady && !connectionRequest) checkConnection();
      if (data.enabled !== true) {
        clearVitals("SENSOR_UNCONFIGURED");
        return;
      }
      window.clearTimeout(bpmExpiry);
      const elapsed = performance.now() - began;
      renderLiveSpo2(data.spo2, elapsed, data.state !== "DISCONNECTED");
      const remaining = (data.remaining_ms ?? 0) - elapsed;
      if (data.state === "BPM_AVAILABLE" && data.source === "sensor" && data.valid === true &&
          Number.isFinite(data.bpm) && remaining > 0) {
        renderBpm("BPM_AVAILABLE", data.bpm, (data.age_ms ?? 0) + elapsed);
        bpmExpiry = window.setTimeout(() => renderBpm("UPDATING"), remaining);
      } else {
        renderBpm(data.state === "BPM_AVAILABLE" ? "UPDATING" : data.state);
      }
    } catch (error) {
      if (generation === bpmGeneration) {
        showConnectionIssue(error);
        delay = 3500;
      }
    } finally {
      window.clearTimeout(timeout);
      if (generation === bpmGeneration) {
        bpmRequest = null;
        if (!document.hidden) bpmPoll = window.setTimeout(() => pollBpm(generation), delay);
      }
    }
  }

  function refreshBpmConnection() {
    bpmGeneration++;
    bpmRequest?.abort();
    window.clearTimeout(bpmPoll);
    clearVitals(ui.pairingToken.value.trim() ? "CHECKING" : "UNPAIRED");
    pollBpm(bpmGeneration);
  }

  function showToast(message) {
    window.clearTimeout(toastHandle);
    ui.toast.textContent = message;
    ui.toast.hidden = false;
    toastHandle = window.setTimeout(() => { ui.toast.hidden = true; }, 3400);
  }

  function showRecordingError(message) {
    ui.recordError.textContent = message;
    ui.recordError.hidden = false;
  }

  function clearRecordingError() {
    ui.recordError.textContent = "";
    ui.recordError.hidden = true;
  }

  function setState(label, mode = "idle") {
    ui.state.className = `state-pill state-${mode}`;
    ui.state.innerHTML = '<span class="state-dot"></span>';
    ui.state.append(document.createTextNode(label));
  }

  function createAudioCapture({ record, stop, preview, player, upload, timer, hint, showError, clearError, rings, state }) {
    let recorder = null;
    let stream = null;
    let blob = null;
    let url = null;
    let interval = null;

    function releaseMicrophone() {
      stream?.getTracks().forEach((track) => track.stop());
      stream = null;
    }

    function clear() {
      if (url) {
        URL.revokeObjectURL(url);
        player.removeAttribute("src");
        player.load();
      }
      url = blob = null;
      preview.hidden = true;
      record.hidden = false;
      timer.textContent = "00:00";
    }

    function finish(chunks) {
      window.clearInterval(interval);
      releaseMicrophone();
      stop.hidden = true;
      rings?.classList.remove("is-recording");
      activeCapture = null;
      const type = recorder.mimeType || chunks[0]?.type || "application/octet-stream";
      blob = new Blob(chunks, { type });
      if (!blob.size) {
        state?.("Chưa có âm thanh");
        hint.textContent = "Bản ghi chưa có âm thanh. Bác thử lại nhé.";
      } else {
        url = URL.createObjectURL(blob);
        player.src = url;
        preview.hidden = false;
        record.hidden = true;
        upload.disabled = busy;
        hint.textContent = "Bác có thể nghe lại trước khi gửi.";
        state?.("Đã ghi âm", "ready");
      }
      updateAssessmentButton();
    }

    async function start() {
      if (busy || activeCapture) return;
      clearError();
      if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        showError("Trình duyệt chưa hỗ trợ ghi âm. Hãy mở app bằng HTTPS trên iPhone.");
        return;
      }
      activeCapture = capture;
      updateAssessmentButton();
      try {
        const granted = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (activeCapture !== capture) {
          granted.getTracks().forEach((track) => track.stop());
          return;
        }
        stream = granted;
        const preferredTypes = ["audio/mp4", "audio/webm;codecs=opus", "audio/webm"];
        const mimeType = preferredTypes.find((type) => MediaRecorder.isTypeSupported(type));
        recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
        const chunks = [];
        clear();
        recorder.addEventListener("dataavailable", (event) => {
          if (event.data.size > 0) chunks.push(event.data);
        });
        recorder.addEventListener("stop", () => finish(chunks), { once: true });
        recorder.start(1000);
        stop.hidden = false;
        rings?.classList.add("is-recording");
        hint.hidden = false;
        hint.textContent = "Đang nghe… chạm Dừng khi bác nói xong";
        state?.("Đang ghi âm", "recording");
        let seconds = 0;
        interval = window.setInterval(() => {
          seconds += 1;
          timer.textContent = `00:${String(seconds).padStart(2, "0")}`;
          if (seconds >= MAX_RECORDING_SECONDS) end();
        }, 1000);
      } catch (error) {
        if (activeCapture !== capture) return;
        releaseMicrophone();
        activeCapture = null;
        updateAssessmentButton();
        state?.("Chưa ghi âm được");
        const message = error.name === "NotAllowedError"
          ? "Chưa được cấp quyền microphone. Hãy cho phép Safari dùng microphone rồi thử lại."
          : "Không mở được microphone. Hãy kiểm tra rồi thử lại.";
        showError(message);
      }
    }

    function end() {
      if (activeCapture !== capture) return;
      if (recorder?.state === "recording") {
        recorder.stop();
      } else if (!stream) {
        activeCapture = null;
        updateAssessmentButton();
      }
    }

    const capture = { start, end, clear, get blob() { return blob; } };
    return capture;
  }

  const firstCapture = createAudioCapture({
    record: ui.recordButton, stop: ui.stopButton, preview: ui.previewArea, player: ui.audioPreview,
    upload: ui.uploadButton, timer: ui.timer, hint: ui.recordHint, rings: ui.rings, state: setState,
    showError: showRecordingError, clearError: clearRecordingError,
  });
  const replyCapture = createAudioCapture({
    record: ui.followUpRecord, stop: ui.followUpStop, preview: ui.followUpPreview, player: ui.followUpAudio,
    upload: ui.followUpTranscribe, timer: ui.followUpTimer, hint: ui.followUpHint,
    showError: (message) => showAssessmentError(ui.followUpError, new Error(message)),
    clearError: () => { ui.followUpError.hidden = true; },
  });

  function fileExtension(type) {
    if (type.includes("mp4") || type.includes("aac")) return "m4a";
    if (type.includes("ogg")) return "ogg";
    if (type.includes("wav")) return "wav";
    return "webm";
  }

  function resetTranscript() {
    dialogue = null;
    ui.followUp.hidden = true;
    resetFollowUpDraft();
    ui.transcriptText.value = "";
    ui.transcriptNote.textContent = "";
    ui.transcriptResult.hidden = true;
    ui.assessmentForm.hidden = true;
    ui.assessmentResult.hidden = true;
    ui.assessmentError.hidden = true;
    ui.confirmSession.checked = false;
    ui.assessButton.disabled = true;
    transcriptionRequestId = null;
    sttText = "";
    clearReview(firstReview);
    ui.useSensor.checked = false;
    ui.useSpo2.checked = true;
    ui.cloudConsent.checked = false;
    $("model-home-slot").append($("model-control"));
    $("model-home-slot").hidden = false;
    ui.transcriptEmpty.hidden = false;
    ui.transcriptBadge.textContent = "CHƯA CÓ KẾT QUẢ";
    ui.transcriptBadge.classList.remove("has-result");
  }

  async function transcribeRecording(origin, blob, conversation = null) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 90000);
    try {
      const form = new FormData();
      form.append("audio", blob, `iphone-recording.${fileExtension(blob.type)}`);
      if (conversation) {
        form.append("session_id", conversation.sessionId);
        form.append("turn", String(conversation.turn));
      }
      const response = await fetch(`${origin}${DEFAULT_API_PATH}`, {
        method: "POST", body: form, headers: pairingHeaders(), signal: controller.signal, cache: "no-store",
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok) throw requestError(response, payload);
      if (!payload || typeof payload.request_id !== "string") {
        throw new Error("Laptop trả về kết quả chép lời không đúng định dạng.");
      }
      return payload;
    } finally {
      window.clearTimeout(timeout);
    }
  }

  async function uploadRecording() {
    const blob = firstCapture.blob;
    if (!blob?.size || busy || activeCapture) return;
    clearRecordingError();
    let origin;
    try {
      origin = apiOrigin();
    } catch (error) {
      showRecordingError(error.message || "Địa chỉ laptop chưa hợp lệ.");
      return;
    }

    resetTranscript();

    busy = true;
    ui.uploadButton.disabled = true;
    ui.connectionCheck.disabled = true;
    setState("Đang gửi lên laptop", "sending");
    ui.recordHint.textContent = "Đang chuyển giọng nói thành chữ…";
    ui.connectionTitle.textContent = "Đang xử lý trên laptop";
    ui.connectionDetail.textContent = "Giữ trang này mở trong khi chờ kết quả";
    updateAssessmentButton();

    try {
      const payload = await transcribeRecording(origin, blob);
      const text = typeof payload.text === "string" ? payload.text.trim() : "";
      transcriptionRequestId = payload.request_id;
      sttText = text;

      if (!text) {
        ui.assessmentForm.hidden = true;
        ui.transcriptEmpty.hidden = false;
        ui.transcriptResult.hidden = true;
        ui.transcriptEmpty.querySelector("p").textContent = "Laptop chưa nhận được lời nói rõ. Bác có thể thu lại.";
        ui.transcriptBadge.textContent = "CHƯA NGHE RÕ";
        ui.transcriptBadge.classList.remove("has-result");
        setState("Chưa có bản chép");
      } else {
        ui.transcriptEmpty.hidden = true;
        ui.transcriptResult.hidden = false;
        ui.transcriptText.value = formatTranscriptForReview(text);
        applyAssessmentCapabilities(payload);

        ui.useSensor.checked = false;
        $("model-review-slot").append($("model-control"));
        $("model-home-slot").hidden = true;
        ui.assessmentForm.hidden = false;
        ui.assessmentResult.hidden = true;
        updateModelConsent();
        queueReview(firstReview);
        ui.transcriptNote.textContent = "Bản chép tự động có thể sai. Bác sửa lại nội dung nghe nhầm trước khi xác nhận.";
        ui.transcriptBadge.textContent = "ĐÃ NHẬN BẢN CHÉP";
        ui.transcriptBadge.classList.add("has-result");
        setState("Đã nhận kết quả", "ready");
      }
      ui.connectionTitle.textContent = "Đã nhận phản hồi từ laptop";
      ui.connectionDetail.textContent = "Mô hình STT đã xử lý xong bản ghi";
      ui.recordHint.textContent = "Bản ghi đã được gửi đến máy tính.";
    } catch (error) {
      setState("Gửi chưa thành công");
      ui.connectionTitle.textContent = "Chưa nhận được phản hồi";
      ui.connectionDetail.textContent = "Kiểm tra Wi‑Fi và địa chỉ laptop rồi thử lại";
      ui.recordHint.textContent = "Bản ghi vẫn còn trên điện thoại; bác có thể gửi lại.";
      if (error && error.name === "AbortError") {
        showRecordingError("Đợi laptop quá lâu chưa có phản hồi. Bản ghi vẫn còn; bác có thể gửi lại.");
      } else {
        showRecordingError(error.message || "Không gửi được bản ghi đến laptop.");
      }
    } finally {
      busy = false;
      ui.connectionCheck.disabled = false;
      updateAssessmentButton();
    }
  }

  function updateAssessmentButton() {
    const locked = busy || Boolean(activeCapture);
    ui.recordButton.disabled = ui.retakeButton.disabled = locked;
    ui.uploadButton.disabled = locked || !firstCapture.blob?.size;
    ui.followUpRecord.disabled = ui.followUpRetake.disabled = locked;
    ui.followUpTranscribe.disabled = locked || !replyCapture.blob?.size;
    ui.assessButton.disabled = locked || !firstReview.data || !ui.confirmSession.checked || !ui.transcriptText.value.trim() || !transcriptionRequestId ||
      (!ui.cloudConsentRow.hidden && !ui.cloudConsent.checked);
    ui.followUpButton.disabled = locked || !followReview.data || !dialogue || !followUpTranscriptId || !ui.followUpAnswer.value.trim() ||
      (dialogue?.realCloud && !ui.followUpCloud.checked);
  }

  function applyAssessmentCapabilities(payload) {
    const wasProvider = ui.modelSelect.value;
    const wasDemo = sensorDemo;
    const wasSensor = sensorAssessment;
    const wasAllowed = deepseekRealAllowed;
    sensorDemo = payload.sensor_demo === true;
    sensorAssessment = payload.sensor_assessment === true;
    deepseekRealAllowed = payload.deepseek_real_allowed === true;
    const configured = payload.deepseek_configured === true;
    const enabled = configured && (sensorDemo || deepseekRealAllowed);
    ui.modelSelect.querySelector('option[value="deepseek"]').disabled = !enabled;
    ui.modelSelect.value = enabled ? (preferredProvider || "deepseek") : "qwen";
    showText(ui.modelStatus, enabled ? "DeepSeek đã được cấu hình trên laptop." :
      configured ? "Phiên này chưa bật DeepSeek cho dữ liệu thật." : "Laptop chưa nạp khóa API ViLao.");
    return wasProvider !== ui.modelSelect.value || wasDemo !== sensorDemo ||
      wasSensor !== sensorAssessment || wasAllowed !== deepseekRealAllowed;
  }

  function updateModelConsent() {
    ui.confirmSession.checked = false;
    ui.cloudConsent.checked = false;
    ui.cloudConsentRow.hidden = ui.modelSelect.value !== "deepseek" || sensorDemo || !deepseekRealAllowed;
    updateAssessmentButton();
  }

  async function requestJson(path, { method = "GET", body, signal } = {}) {
    const response = await fetch(apiOrigin() + path, {
      method, cache: "no-store", signal,
      headers: { ...pairingHeaders(), ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok) throw requestError(response, payload);
    if (!payload) throw new Error("Laptop chưa trả dữ liệu.");
    return payload;
  }

  function applyProfile(profile) {
    const name = profile?.display_name?.trim() || "Bác";
    const initial = Array.from(name)[0].toLocaleUpperCase("vi-VN");
    $("avatar-initial").textContent = $("profile-monogram").textContent = initial;
    $("profile-display").textContent = name;
    $("profile-greeting").textContent = profile?.display_name ? "Xin chào " + name : "Xin chào bác";
    for (const field of ui.profileForm.elements) {
      if (field.name === "allowed_groups") field.checked = Boolean(profile?.allowed_groups?.includes(field.value));
      else if (field.name) field.value = profile?.[field.name] ?? "";
    }
  }

  async function loadProfile() {
    const generation = ++profileGeneration;
    ui.profileSave.disabled = true;
    ui.profileStatus.textContent = "Đang tải hồ sơ…";
    try {
      const profile = await requestJson("/v1/health/profile");
      if (generation !== profileGeneration) return;
      applyProfile(profile);
      ui.profileStatus.textContent = "";
      ui.profileSave.disabled = false;
    } catch (error) {
      if (generation !== profileGeneration) return;
      applyProfile(null);
      ui.profileStatus.textContent = error.message;
    }
  }

  async function saveProfile(event) {
    event.preventDefault();
    if (profileSaving) return;
    const form = new FormData(ui.profileForm);
    const fields = Object.fromEntries(form);
    fields.allowed_groups = form.getAll("allowed_groups");
    for (const key of ["age", "birth_year"]) fields[key] = fields[key] === "" ? null : Number(fields[key]);
    fields.gender ||= null;
    if (fields.age !== null && fields.birth_year !== null) {
      ui.profileStatus.textContent = "Bác chỉ cần nhập tuổi hoặc năm sinh.";
      return;
    }
    profileSaving = true;
    ui.profileSave.disabled = true;
    try {
      applyProfile(await requestJson("/v1/health/profile", { method: "PUT", body: fields }));
      ui.profileStatus.textContent = "Đã lưu hồ sơ.";
      queueReview(firstReview);
      queueReview(followReview);
    } catch (error) {
      ui.profileStatus.textContent = error.message;
    } finally {
      ui.profileSave.disabled = false;
      profileSaving = false;
    }
  }

  function element(tag, content, className) {
    const node = document.createElement(tag);
    if (content) node.textContent = content;
    if (className) node.className = className;
    return node;
  }

  function formatTime(value) {
    return value ? new Date(value).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  }

  function formatSpo2(value) {
    return value.toLocaleString("vi-VN", { maximumFractionDigits: 1 }) + "%";
  }

  function readingTime(reading) {
    return { current: "hiện tại", recent: "đã chốt", historical: "phiên được tham chiếu" }[reading.status] || "";
  }

  function bpmText(bpm) {
    return Number(bpm.value).toLocaleString("vi-VN", { maximumFractionDigits: 1 }) + " BPM";
  }

  async function loadHistory() {
    const container = $("profile-history");
    container.textContent = "Đang tải lịch sử…";
    try {
      const { sessions } = await requestJson("/v1/health/history");
      container.replaceChildren();
      if (!sessions.length) container.textContent = "Chưa có phiên đã lưu.";
      for (const session of sessions) {
        const item = element("details", "", "history-item");
        const date = new Date(session.created_at).toLocaleString("vi-VN", { dateStyle: "short", timeStyle: "short" });
        item.append(element("summary", date + (session.simulated ? " · Mô phỏng" : "")));
        const source = session.response_source === "session_measurements" ? "Số đo từ laptop"
          : session.provider === "deepseek" ? "DeepSeek" : session.provider === "qwen" ? "Qwen" : "";
        if (source) item.append(element("p", source, "transcript-note"));
        if (session.bpm) item.append(element("p", bpmText(session.bpm) + " · " + formatTime(session.bpm.sampled_at)));
        if (session.spo2) item.append(element("p", "SpO₂ ước tính " + formatSpo2(session.spo2.value) +
          " · " + formatTime(session.spo2.sampled_at)));
        if (session.summary) item.append(element("p", session.summary));
        for (const [key, value] of Object.entries(session.profile_used)) {
          item.append(element("p", profileLabels[key] + " — " + value, "transcript-note"));
        }
        container.append(item);
      }
    } catch (error) {
      container.textContent = error.message;
    }
  }

  function reviewBody(review) {
    const profile_excluded = [...review.excluded];
    if (review === firstReview) {
      return {
        transcription_request_id: transcriptionRequestId, stt_text: sttText,
        confirmed_text: ui.transcriptText.value.trim(), provider: ui.modelSelect.value,
        use_sensor: sensorAssessment && ui.useSensor.checked, omit_spo2: !ui.useSpo2.checked,
        previous_session_id: previousSensorSession?.origin === apiOrigin() ? previousSensorSession.id : null,
        profile_excluded,
      };
    }
    return {
      turn: dialogue.turn, answer: ui.followUpAnswer.value.trim(), transcription_request_id: followUpTranscriptId,
      omit_bpm: !ui.followUpUseBpm.checked, omit_spo2: !ui.followUpUseSpo2.checked, profile_excluded,
    };
  }

  function reviewContainer(review) {
    return review === firstReview ? ui.assessmentReview : ui.followUpContext;
  }

  function renderReview(review, data) {
    const target = reviewContainer(review);
    const first = review === firstReview;
    const bpm = data.bpm || data.candidate_bpm;
    const oxygen = data.spo2 || data.candidate_spo2;
    const row = first ? ui.useSensorRow : ui.followUpBpmRow;
    row.hidden = first ? !bpm && !oxygen : !bpm;
    (first ? ui.useSpo2Row : ui.followUpSpo2Row).hidden = !oxygen;
    if (!bpm && !oxygen && first && ui.useSensor.checked) {
      ui.useSensor.checked = false;
      queueReview(review);
    }
    const monitoring = element("div", "", "review-vital");
    const status = bpm?.status === "historical" ? "Nhịp tim của phiên được tham chiếu" : "Nhịp tim";
    monitoring.append(element("span", status, "review-caption"));
    monitoring.append(element("strong", bpm ? bpmText(bpm) : "--", "review-number"));
    monitoring.append(element("small", bpm ? "MAX30102 · Đo lúc " + formatTime(bpm.sampled_at) : "Chưa có số đo phù hợp"));
    if (bpm && !data.bpm) monitoring.append(element("small", "Chưa chọn sử dụng số đo này"));
    target.replaceChildren(element("strong", "Số đo dùng cho lượt này"), monitoring);
    const o2 = element("div", "", "review-vital review-line");
    o2.append(element("span", "SpO₂ ước tính thử nghiệm", "review-caption"),
      element("strong", oxygen ? formatSpo2(oxygen.value) : "--", "review-number"));
    if (oxygen) {
      o2.append(element("small", "MAX30102 · Đo lúc " + formatTime(oxygen.sampled_at)));
      if (!data.spo2) o2.append(element("small", "Chưa chọn sử dụng số đo này"));
    } else {
      o2.append(element("small", "Chưa có số đo phù hợp"));
    }
    target.append(o2);
    if (data.measurement_notice) {
      target.append(element("p", data.measurement_notice, "transcript-note"));
    }
    if (data.can_refresh_measurements || data.measurement_notice) {
      const actions = element("div", "", "snapshot-actions");
      if (data.can_refresh_measurements) {
        const refresh = element("button", "Lấy số đo mới", "text-button");
        refresh.type = "button";
        refresh.addEventListener("click", () => {
          refresh.disabled = true;
          clearMeasurementSelection(review);
          queueReview(review, true);
        });
        actions.append(refresh);
      }
      if (data.measurement_notice) {
        const skip = element("button", "Tiếp tục không kèm số đo", "text-button");
        skip.type = "button";
        skip.addEventListener("click", () => {
          clearMeasurementSelection(review);
          queueReview(review);
        });
        actions.append(skip);
      }
      target.append(actions);
    }
    const profile = element("div", "", "review-profile");
    profile.append(element("strong", "Hồ sơ cá nhân"));
    const fields = Object.entries(data.profile);
    if (!fields.length) profile.append(element("small", "Chưa có mục phù hợp được phép dùng"));
    for (const [key, value] of fields) {
      const item = element("div", "", "review-line");
      item.append(element("span", profileLabels[key] + " — " + value));
      const omit = element("button", "Bỏ", "text-button");
      omit.type = "button";
      omit.setAttribute("aria-label", "Bỏ " + profileLabels[key]);
      omit.addEventListener("click", () => {
        review.excluded.add(key);
        queueReview(review);
      });
      item.append(omit);
      profile.append(item);
    }
    if (review.excluded.size) {
      const restore = element("button", "Khôi phục mục đã bỏ", "text-button");
      restore.type = "button";
      restore.addEventListener("click", () => {
        review.excluded.clear();
        queueReview(review);
      });
      profile.append(restore);
    }
    target.append(profile);
    if ((first && !ui.cloudConsentRow.hidden) || (!first && dialogue?.realCloud)) {
      const detail = element("details", "", "share-details");
      detail.append(element("summary", "Xem lời chia sẻ gửi qua ViLao"));
      for (const text of [...data.related_text, data.speech]) detail.append(element("p", text));
      target.append(detail);
    }
  }

  function clearReview(review) {
    window.clearTimeout(review.timer);
    review.request?.abort();
    review.data = null;
    review.excluded.clear();
    reviewContainer(review).replaceChildren();
  }

  function clearMeasurementSelection(review) {
    if (review === firstReview) {
      ui.useSensor.checked = false;
    } else {
      ui.followUpUseBpm.checked = false;
      ui.followUpUseSpo2.checked = false;
    }
  }

  function queueReview(review, refreshMeasurements = false) {
    window.clearTimeout(review.timer);
    review.request?.abort();
    review.data = null;
    const first = review === firstReview;
    if (first) ui.cloudConsent.checked = false;
    else ui.followUpCloud.checked = false;
    updateAssessmentButton();
    if (first ? !transcriptionRequestId || !ui.transcriptText.value.trim()
              : !dialogue || !followUpTranscriptId || !ui.followUpAnswer.value.trim()) return;
    if (sensorDemo) {
      reviewContainer(review).textContent = "Laptop đang ở chế độ mô phỏng. Bác mở chế độ sử dụng thường để nhận định.";
      return;
    }
    review.timer = window.setTimeout(async () => {
      const controller = new AbortController();
      review.request = controller;
      const timeout = window.setTimeout(() => controller.abort("Đợi laptop quá lâu."), 7000);
      try {
        const path = first ? "/v1/health/assess/preview"
          : "/v1/health/assess/" + encodeURIComponent(dialogue.sessionId) + "/follow-up/preview";
        const endpoint = refreshMeasurements ? path + "?refresh_measurements=true" : path;
        const data = await requestJson(endpoint, { method: "POST", body: reviewBody(review), signal: controller.signal });
        if (controller.signal.aborted) return;
        review.data = data;
        renderReview(review, data);
      } catch (error) {
        if (!controller.signal.aborted || controller.signal.reason === "Đợi laptop quá lâu.") {
          const retry = element("button", "Tải lại thông tin", "text-button");
          retry.type = "button";
          retry.addEventListener("click", () => queueReview(review));
          reviewContainer(review).replaceChildren(element("p", error.message, "transcript-note"), retry);
        }
      } finally {
        window.clearTimeout(timeout);
        updateAssessmentButton();
      }
    }, 200);
  }

  function requestError(response, payload) {
    const detail = payload?.detail;
    const error = new Error(typeof detail === "string" ? detail : detail?.message || `Laptop trả về lỗi ${response.status}.`);
    error.status = response.status;
    error.code = detail?.code;
    return error;
  }

  async function sendAssessment(origin, path, body) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 180000);
    try {
      const response = await fetch(`${origin}${path}`, {
        method: "POST",
        headers: { ...pairingHeaders(), "Content-Type": "application/json" },
        cache: "no-store",
        signal: controller.signal,
        body: JSON.stringify(body),
      });
      const payload = await response.json().catch(() => null);
      if (!response.ok) throw requestError(response, payload);
      if (!payload || !payload.assessment || typeof payload.assessment !== "object") {
        throw new Error("Laptop trả về kết quả không đúng định dạng.");
      }
      return payload;
    } finally {
      window.clearTimeout(timeout);
    }
  }

  function renderAssessment(payload, origin) {
    const result = payload.assessment;
    const isReadout = payload.action === "read_measurement";
    const isFallAlert = payload.response_source === "simulated_fall";
    const deepseek = payload.inference_backend?.startsWith("vilao:");
    const used = payload.bpm_used;
    const usedLabel = { current: "lúc gửi", recent: "đã chốt", historical: "từ phiên được tham chiếu" }[used?.status];
    const recordedAt = used?.sampled_at == null ? "" : ` · ${new Date(used.sampled_at).toLocaleTimeString("vi-VN")}`;
    const bpm = used?.value != null ? Number(used.value).toLocaleString("vi-VN", { maximumFractionDigits: 1 }) : null;
    ui.assessmentBpm.textContent = payload.bpm_source === "sensor"
      ? bpm === null ? "Phiên này không dùng BPM từ MAX30102" : `MAX30102 · ${bpm} nhịp/phút ${usedLabel}${recordedAt}`
      : payload.bpm_source === "manual" && bpm !== null ? `Nhập tay · ${bpm} nhịp/phút` : "";
    ui.assessmentBpm.hidden = !ui.assessmentBpm.textContent;
    const oxygen = payload.spo2_used;
    ui.assessmentSpo2.textContent = oxygen ? "MAX30102 · SpO₂ ước tính " + formatSpo2(oxygen.value) +
       " · " + (oxygen.status === "current" ? "lúc gửi" : readingTime(oxygen)) +
      " · " + formatTime(oxygen.sampled_at) : "";
    ui.assessmentSpo2.hidden = !oxygen;
    dialogue = result.follow_up_question && payload.follow_up_turn
      ? { sessionId: payload.session_id, turn: payload.follow_up_turn, origin,
        realCloud: payload.provider === "deepseek" && !payload.measurements } : null;
    resetFollowUpDraft();
    ui.assessmentResult.classList.toggle("simulated-fall-alert", isFallAlert);
    ui.assessmentRisk.textContent = isFallAlert ? "CẢNH BÁO TÉ NGÃ MÔ PHỎNG"
      : isReadout ? "SỐ ĐO PHIÊN NÀY" : result.risk_level
      ? `MỨC CẢNH BÁO: ${result.risk_level}`
      : dialogue ? "CẦN NÓI RÕ THÊM" : "MỨC CẢNH BÁO: CHƯA ĐỦ CĂN CỨ";
    ui.assessmentReason.textContent = isReadout ? "" : result.risk_reason || "";
    ui.assessmentRecommendation.textContent = result.recommendation || "";
    ui.assessmentQuestion.textContent = result.follow_up_question || "";
    ui.assessmentQuestion.hidden = !result.follow_up_question;
    const source = isFallAlert ? "Sự kiện do bộ mô phỏng trên laptop tạo."
      : isReadout ? "Số đo do laptop lấy từ phiên."
      : payload.response_source === "model" ? (deepseek ? "Kết quả từ DeepSeek." : "Kết quả từ Qwen.")
      : "Phản hồi dự phòng từ laptop.";
    ui.assessmentDisclaimer.textContent = [source, payload.disclaimer].filter(Boolean).join(" ");
    ui.assessmentResult.hidden = false;
    ui.followUp.hidden = !dialogue;
    ui.followUpCloudRow.hidden = !dialogue?.realCloud;
  }

  function showAssessmentError(element, error) {
    element.textContent = error.name === "AbortError"
      ? "Laptop chưa trả lời. Bác có thể gửi lại."
      : (error.message || "Không gửi được yêu cầu nhận định.");
    element.hidden = false;
  }

  async function submitHealthAssessment() {
    if (busy || activeCapture || !firstReview.data || !ui.confirmSession.checked || !transcriptionRequestId ||
        (!ui.cloudConsentRow.hidden && !ui.cloudConsent.checked)) return;
    const confirmedText = ui.transcriptText.value.trim();
    if (!confirmedText) return;
    let origin;
    try {
      origin = apiOrigin();
    } catch (error) {
      ui.assessmentError.textContent = error.message || "Địa chỉ laptop chưa hợp lệ.";
      ui.assessmentError.hidden = false;
      return;
    }

    const provider = ui.modelSelect.value;
    const body = {
      ...reviewBody(firstReview), review_id: firstReview.data.review_id,
      confirmed: true, cloud_consent: !ui.cloudConsentRow.hidden && ui.cloudConsent.checked,
    };
    busy = true;
    updateAssessmentButton();
    ui.modelSelect.disabled = true;
    ui.assessmentError.hidden = true;
    ui.assessmentResult.hidden = true;
    ui.assessButton.textContent = provider === "deepseek" ? "DeepSeek đang xử lý…" : "Qwen đang xử lý…";
    try {
      const payload = await sendAssessment(origin, "/v1/health/assess", body);
      transcriptionRequestId = null;
      if (payload.bpm_used?.source === "sensor" || payload.spo2_used?.source === "sensor") previousSensorSession = { id: payload.session_id, origin };
      renderAssessment(payload, origin);
      showToast("Laptop đã xử lý và lưu phiên trong lịch sử cục bộ.");
    } catch (error) {
      if (error.status === 410) transcriptionRequestId = null;
      if (["review_changed", "snapshot_expired", "snapshot_contact_changed"].includes(error.code)) queueReview(firstReview);
      showAssessmentError(ui.assessmentError, error);
    } finally {
      busy = false;
      ui.modelSelect.disabled = false;
      ui.assessButton.textContent = "Gửi nhận định";
      updateAssessmentButton();
    }
  }

  function resetFollowUpDraft() {
    replyCapture.clear();
    followUpTranscriptId = null;
    clearReview(followReview);
    ui.followUpUseBpm.checked = true;
    ui.followUpUseSpo2.checked = true;
    ui.followUpSpo2Row.hidden = true;
    ui.followUpBpmRow.hidden = true;
    ui.followUpAnswer.value = "";
    ui.followUpCloud.checked = false;
    ui.followUpReview.hidden = true;
    ui.followUpError.hidden = true;
    ui.followUpHint.hidden = true;
    ui.followUpTranscribe.hidden = false;
    ui.followUpNewSession.hidden = true;
  }

  function showFollowUpError(error) {
    if (error.status === 410) {
      dialogue = null;
      ui.followUp.hidden = true;
      resetFollowUpDraft();
      ui.followUpNewSession.hidden = false;
      showAssessmentError(ui.assessmentError, error);
    } else {
      showAssessmentError(ui.followUpError, error);
    }
  }

  async function transcribeFollowUp() {
    const blob = replyCapture.blob;
    if (busy || activeCapture || !dialogue || !blob?.size) return;
    busy = true;
    updateAssessmentButton();
    ui.followUpError.hidden = true;
    ui.followUpTranscribe.textContent = "Đang chép lời…";
    try {
      const payload = await transcribeRecording(dialogue.origin, blob, dialogue);
      const text = typeof payload.text === "string" ? payload.text.trim() : "";
      if (!text) {
        throw new Error("Laptop chưa nghe rõ câu trả lời. Bác có thể thu lại.");
      }
      followUpTranscriptId = payload.request_id;
      ui.followUpAnswer.value = formatTranscriptForReview(text);
      ui.followUpTranscribe.hidden = true;
      ui.followUpReview.hidden = false;
      queueReview(followReview);
    } catch (error) {
      showFollowUpError(error);
    } finally {
      busy = false;
      ui.followUpTranscribe.textContent = "Chép lời";
      updateAssessmentButton();
    }
  }

  async function submitFollowUp() {
    const answer = ui.followUpAnswer.value.trim();
    if (busy || activeCapture || !followReview.data || !dialogue || !followUpTranscriptId || !answer ||
        (dialogue.realCloud && !ui.followUpCloud.checked)) return;
    const { sessionId, origin } = dialogue;
    busy = true;
    updateAssessmentButton();
    ui.followUpAnswer.readOnly = true;
    ui.followUpError.hidden = true;
    ui.followUpButton.textContent = "Đang xử lý câu trả lời…";
    try {
      const payload = await sendAssessment(origin, `/v1/health/assess/${encodeURIComponent(sessionId)}/follow-up`, {
        ...reviewBody(followReview), review_id: followReview.data.review_id,
        cloud_consent: dialogue.realCloud && ui.followUpCloud.checked,
      });
      renderAssessment(payload, origin);
    } catch (error) {
      if (error.code === "follow_up_transcription_expired") {
        followUpTranscriptId = null;
        ui.followUpTranscribe.hidden = false;
      }
      if (["review_changed", "snapshot_expired", "snapshot_contact_changed"].includes(error.code)) queueReview(followReview);
      showFollowUpError(error);
    } finally {
      busy = false;
      ui.followUpAnswer.readOnly = false;
      ui.followUpButton.textContent = "Gửi câu trả lời";
      updateAssessmentButton();
    }
  }

  async function checkConnection(event) {
    if (connectionRequest || document.hidden) return;
    const manual = Boolean(event);
    try {
      apiOrigin();
      pairingHeaders();
    } catch (error) {
      showConnectionIssue(error, manual);
      return;
    }
    const controller = new AbortController();
    connectionRequest = controller;
    ui.connectionCheck.disabled = true;
    if (!laptopReady || manual) setLaptopStatus("Đang kiểm tra laptop…", window.location.origin);
    const timeout = window.setTimeout(() => controller.abort(), 7000);
    try {
      const response = await fetch(apiOrigin() + HEALTH_PATH, {
        cache: "no-store", headers: pairingHeaders(), signal: controller.signal,
      });
      const payload = await response.json().catch(() => ({}));
      if (connectionRequest !== controller) return;
      const sttUnavailable = response.status === 503 && payload.status === "unavailable";
      if (!response.ok && !sttUnavailable) throw requestError(response, payload);
      const wasReady = laptopReady;
      laptopReady = true;
      setLaptopStatus("Đã kết nối laptop", sttUnavailable ?
        "Đã ghép nối. Mô hình chép lời trên laptop chưa sẵn sàng." :
        payload.engine_label || "Sẵn sàng gửi bản ghi.");
      if (applyAssessmentCapabilities(payload)) {
        updateModelConsent();
        queueReview(firstReview);
      }
      if (!wasReady && !ui.profileDialog.open) loadProfile();
      if (manual) showToast("Đã kết nối được với laptop.");
    } catch (error) {
      if (connectionRequest === controller) showConnectionIssue(error, manual);
    } finally {
      window.clearTimeout(timeout);
      if (connectionRequest === controller) {
        connectionRequest = null;
        ui.connectionCheck.disabled = false;
      }
    }
  }

  function saveServer() {
    try {
      const origin = normalizeOrigin(ui.serverUrl.value || window.location.origin);
      if (origin !== window.location.origin) {
        window.location.assign(origin);
        return;
      }
      const token = ui.pairingToken.value.trim();
      if (!token) throw new Error("Hãy nhập mã ghép nối đọc trực tiếp trên laptop.");
      localStorage.setItem(STORAGE_KEY, origin);
      localStorage.setItem(TOKEN_KEY, token);
      ui.serverUrl.value = origin;
      connectionRequest?.abort();
      connectionRequest = null;
      laptopReady = false;
      showToast("Đã lưu mã ghép nối trên iPhone này.");
      refreshBpmConnection();
      checkConnection();
    } catch (error) {
      showToast(error.message || "Địa chỉ máy tính chưa hợp lệ.");
    }
  }

  function stopForPageExit() {
    activeCapture?.end();
  }

  ui.modelSelect.addEventListener("change", () => {
    preferredProvider = ui.modelSelect.value;
    updateModelConsent();
    queueReview(firstReview);
  });
  updateModelConsent();

  ui.recordButton.addEventListener("click", firstCapture.start);
  ui.stopButton.addEventListener("click", firstCapture.end);
  ui.uploadButton.addEventListener("click", uploadRecording);
  ui.assessButton.addEventListener("click", submitHealthAssessment);
  ui.followUpRecord.addEventListener("click", replyCapture.start);
  ui.followUpStop.addEventListener("click", replyCapture.end);
  ui.followUpRetake.addEventListener("click", () => {
    if (busy || activeCapture) return;
    resetFollowUpDraft();
    updateAssessmentButton();
  });
  ui.followUpTranscribe.addEventListener("click", transcribeFollowUp);
  ui.followUpButton.addEventListener("click", submitFollowUp);
  ui.followUpAnswer.addEventListener("input", () => queueReview(followReview));
  ui.followUpUseBpm.addEventListener("change", () => queueReview(followReview));
  ui.followUpUseSpo2.addEventListener("change", () => queueReview(followReview));
  ui.confirmSession.addEventListener("change", updateAssessmentButton);
  ui.cloudConsent.addEventListener("change", updateAssessmentButton);
  ui.followUpCloud.addEventListener("change", updateAssessmentButton);
  ui.useSensor.addEventListener("change", () => queueReview(firstReview));
  ui.useSpo2.addEventListener("change", () => queueReview(firstReview));
  ui.transcriptText.addEventListener("input", () => {
    ui.confirmSession.checked = false;
    queueReview(firstReview);
  });
  $("profile-open").addEventListener("click", () => {
    ui.profileDialog.showModal();
    if (ui.profileSave.disabled && !profileSaving) loadProfile();
  });
  $("profile-close").addEventListener("click", () => ui.profileDialog.close());
  ui.profileDialog.addEventListener("close", () => $("profile-open").focus());
  ui.profileForm.addEventListener("submit", saveProfile);
  $("profile-history-panel").addEventListener("toggle", (event) => {
    if (event.target.open) loadHistory();
  });
  ui.connectionCheck.addEventListener("click", checkConnection);
  ui.saveServer.addEventListener("click", saveServer);
  ui.retakeButton.addEventListener("click", () => {
    if (busy || activeCapture) return;
    clearRecordingError();
    firstCapture.clear();
    ui.recordHint.textContent = "Chạm nút để bắt đầu nói";
    ui.transcriptEmpty.querySelector("p").textContent = "Bản chép sẽ hiện ở đây sau khi laptop xử lý xong.";
    resetTranscript();
    setState("Sẵn sàng");
    updateAssessmentButton();
  });
  window.addEventListener("pagehide", stopForPageExit);
  document.addEventListener("visibilitychange", refreshBpmConnection);
  window.addEventListener("online", () => {
    refreshBpmConnection();
    checkConnection();
  });
  window.addEventListener("offline", refreshBpmConnection);
  refreshBpmConnection();
  checkConnection();

  if ("serviceWorker" in navigator && location.protocol === "https:") {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./service-worker.js", { updateViaCache: "none" }).catch(() => {});
    });
  }
})();
