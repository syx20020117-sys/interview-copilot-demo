"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const $$ = (selector) => [...document.querySelectorAll(selector)];
  const profileFields = ["name", "company", "role", "resume", "jd", "company_notes", "materials", "source_notes", "custom_prompt"];
  const settingInputs = {
    deepseek_model: "deepseek-model", asr_provider: "asr-provider", whisper_model: "whisper-model",
    asr_language: "asr-language", asr_quality: "asr-quality", asr_vocabulary: "asr-vocabulary",
    asr_aliases: "asr-aliases", qwen_quiet_ms: "qwen-quiet-ms",
    cloud_asr_url: "cloud-asr-url", cloud_asr_model: "cloud-asr-model",
    silence_ms: "silence-ms", min_speech_ms: "min-speech-ms", max_segment_s: "max-segment-s",
    energy_threshold: "energy-threshold", answer_language: "answer-language", answer_style: "answer-style",
  };
  const defaults = { deepseek_model: "deepseek-flash", asr_provider: "local", whisper_model: "base", asr_language: "auto", asr_quality: "balanced", asr_vocabulary: "general", cloud_asr_url: "", cloud_asr_model: "", silence_ms: 700, qwen_quiet_ms: 800, min_speech_ms: 300, max_segment_s: 12, energy_threshold: .008, answer_language: "auto", answer_style: "concise" };
  const viewNames = { live: "实时面试", prepare: "面试准备", cards: "智能速答库", history: "会话记录", settings: "连接与设置" };
  let state = { settings: {}, profiles: [], active_profile_id: null, session: { listening: false, transcripts: [], answers: [] }, capabilities: {} };
  let currentView = "live";
  let editorId = null;
  let profileDirty = false;
  let profileInitialized = false;
  let settingsDirty = false;
  let settingsInitialized = false;
  let selectedAnswerId = null;
  let generatingId = null;
  let feedbackAnswerId = null;
  let archive = null;
  let socket = null;
  let reconnectTimer = null;
  let reconnectDelay = 1500;
  let deviceList = [];
  let devicesReady = false;
  let lastStartShortcut = null;
  let globalStartRegistered = null;
  let answerRenderQueued = false;
  let isClosing = false;
  let pendingGeneration = false;
  let overlayOpened = false;
  let overlayOpening = false;
  let finishingQuestion = false;
  let savingSpeakerTracking = false;
  let voiceprintRequest = false;
  let voiceprintTimer = null;
  let voiceprintTestMode = null;
  const voiceprintTests = { self: null, other: null };
  const roleNames = { interviewer: "面试官语音", candidate: "用户语音", unknown: "待判断" };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  function setText(id, text) { $(id).textContent = text == null ? "" : String(text); }
  function cleanSession(session = {}) {
    return { ...session, transcripts: Array.isArray(session.transcripts) ? session.transcripts : [], answers: Array.isArray(session.answers) ? session.answers : [] };
  }
  function activeProfile() { return state.profiles.find((profile) => profile.id === state.active_profile_id); }
  function currentAnswer() { return state.session.answers.find((answer) => answer.id === selectedAnswerId); }
  function dateValue(value) {
    if (!value) return null;
    const result = new Date(typeof value === "number" && value < 100000000000 ? value * 1000 : value);
    return Number.isNaN(result.getTime()) ? null : result;
  }
  function formatTime(value, full = false) {
    const date = dateValue(value);
    if (!date) return full ? "时间未记录" : "刚刚";
    return date.toLocaleString("zh-CN", full ? { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }
  function latency(ms) {
    const value = Number(ms);
    if (ms === null || ms === undefined || !Number.isFinite(value)) return "";
    return value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(1)} s`;
  }
  function toast(message, type = "success") {
    if (!message) return;
    const item = el("div", `toast ${type}`, message);
    if (type === "error") item.setAttribute("role", "alert");
    $("toast-region").append(item);
    setTimeout(() => item.remove(), type === "error" ? 9000 : 5200);
  }
  async function api(path, options = {}) {
    const { body, ...rest } = options;
    const request = { credentials: "same-origin", cache: "no-store", ...rest };
    if (body instanceof FormData) request.body = body;
    else if (body !== undefined) { request.body = JSON.stringify(body); request.headers = { "Content-Type": "application/json", ...(request.headers || {}) }; }
    let response;
    try { response = await fetch(path, request); }
    catch { throw new Error("暂时连接不到本机服务，请确认面试伴航仍在运行。"); }
    let data;
    try { data = await response.json(); } catch { data = {}; }
    if (!response.ok) {
      let message = data.detail || data.error || `操作未完成（${response.status}）`;
      if (Array.isArray(message)) message = message.map((item) => item.msg || "请检查输入内容").join("；");
      if (response.status === 401 || response.status === 403) message = "本机连接已失效，请通过桌面启动器重新打开面试伴航。";
      const error = new Error(typeof message === "string" ? message : "操作未完成，请检查输入内容。");
      error.status = response.status;
      throw error;
    }
    return data;
  }
  function post(path, body = {}) { return api(path, { method: "POST", body }); }
  async function busy(button, action) {
    if (button.disabled) return;
    button.disabled = true;
    try { return await action(); }
    catch (error) { toast(error.message, "error"); }
    finally { button.disabled = isClosing; }
  }
  async function refreshState() { applyState(await api("/api/state")); }
  function applyState(data) {
    if (data.state && !data.session) data = data.state;
    const priorSessionId = state.session.id;
    state = { ...state, ...data, settings: { ...state.settings, ...(data.settings || {}) }, profiles: Array.isArray(data.profiles) ? data.profiles : state.profiles, session: data.session ? cleanSession(data.session) : state.session };
    if (state.session.id !== priorSessionId) setPartialTranscript("");
    const activeGeneration = state.session.answers.findLast((answer) => ["streaming", "generating", "pending"].includes(answer.status));
    generatingId = activeGeneration?.id || null;
    if (!state.session.answers.some((answer) => answer.id === selectedAnswerId)) selectedAnswerId = state.session.answers.at(-1)?.id || null;
    renderProfiles();
    renderLiveContext();
    renderTranscripts();
    renderAnswer();
    renderPlatformHelp();
    cards.sync();
    if (!profileInitialized) { if (!profileDirty) loadProfile(activeProfile() || null); profileInitialized = true; }
    if (!settingsDirty) fillSettings();
    renderSecretStatus();
    settingsInitialized = true;
    $("auto-answer").checked = Boolean(state.settings.auto_answer);
    if (deviceList.length && !$("audio-device").value.startsWith("mic:")) $("audio-device").value = state.settings.device_id == null ? "" : String(state.settings.device_id);
    renderAudio();
    if ($("voiceprint-dialog").open) renderVoiceprintDialog();
    if (state.components?.asr?.message) setText("warmup-status", state.components.asr.message);
    if (state.components?.audio?.message && !generatingId) setText("live-status-message", state.components.audio.message);
  }
  function navigate(view) {
    if (!(view in viewNames)) view = "live";
    currentView = view;
    syncStartShortcut();
    $$(".view").forEach((node) => { const active = node.id === `view-${view}`; node.hidden = !active; node.classList.toggle("active", active); });
    $$(".nav-item").forEach((node) => { const active = node.dataset.view === view; node.classList.toggle("active", active); if (active) node.setAttribute("aria-current", "page"); else node.removeAttribute("aria-current"); });
    setText("breadcrumb-current", viewNames[view]);
    document.title = `${viewNames[view]} · 面试伴航`;
    if (window.location.hash !== `#${view}`) history.replaceState(null, "", `#${view}`);
    if (view === "history") loadHistory().catch((error) => toast(error.message, "error"));
    if (view === "cards") cards.sync();
  }
  function renderLiveContext() {
    const profile = activeProfile();
    setText("live-context-title", profile ? [profile.company, profile.role].filter(Boolean).join(" · ") || profile.name : "先准备一份属于你的面试资料");
    const parts = profile ? [profile.resume && "简历已添加", profile.jd && "岗位已添加", profile.company_notes && "公司背景已添加"].filter(Boolean) : [];
    setText("context-completeness", parts.length ? parts.join(" · ") : "简历 · 岗位 · 公司背景");
  }
  function renderProfiles() {
    const select = $("active-profile");
    select.replaceChildren();
    if (!state.profiles.length) { const option = el("option", "", "暂无面试资料"); option.value = ""; select.append(option); }
    for (const profile of state.profiles) {
      const option = el("option", "", profile.name || "未命名资料"); option.value = profile.id; select.append(option);
    }
    select.value = state.active_profile_id || "";
    setText("profile-count", state.profiles.length);
    const list = $("profile-list"); list.replaceChildren();
    for (const profile of state.profiles) {
      const button = el("button", `profile-entry${profile.id === editorId ? " active" : ""}`); button.type = "button";
      button.append(el("strong", "", profile.name || "未命名资料"), el("span", "", [profile.company, profile.role].filter(Boolean).join(" · ") || "补充公司与岗位"));
      button.addEventListener("click", () => switchProfile(profile.id)); list.append(button);
    }
  }
  function profileInput(name) { return $("profile-form").elements.namedItem(name); }
  function loadProfile(profile) {
    editorId = profile?.id || null;
    for (const field of profileFields) profileInput(field).value = profile?.[field] || "";
    profileDirty = false;
    setText("profile-editor-title", profile ? "编辑面试资料" : "新建面试资料");
    setText("profile-save-status", profile ? "已保存到本机" : "尚未保存");
    $("delete-profile").hidden = !editorId;
    renderProfiles();
  }
  function mayDiscardProfile() { return !profileDirty || window.confirm("这份资料有未保存的修改。放弃修改并切换吗？"); }
  async function switchProfile(id) {
    if (id === editorId) return;
    if (!mayDiscardProfile()) { $("active-profile").value = state.active_profile_id || ""; return; }
    try {
      await post("/api/profiles/active", { id });
      await refreshState();
      loadProfile(state.profiles.find((profile) => profile.id === id));
    } catch (error) { toast(error.message, "error"); $("active-profile").value = state.active_profile_id || ""; }
  }
  function markProfileDirty() { profileDirty = true; setText("profile-save-status", "有未保存的修改"); }
  async function saveProfile() {
    if (!$("profile-form").reportValidity()) return null;
    if (state.session.listening && (!editorId || editorId !== state.active_profile_id)) throw new Error("请先停止监听，再保存并切换到新的面试资料。");
    const profile = {};
    for (const field of profileFields) profile[field] = profileInput(field).value.trim();
    if (!profile.name) throw new Error("请先填写资料名称。");
    if (editorId) profile.id = editorId;
    const result = await post("/api/profiles", profile);
    const saved = result.profile || result;
    const id = saved.id || editorId;
    if (id && id !== state.active_profile_id) await post("/api/profiles/active", { id });
    await refreshState();
    loadProfile(state.profiles.find((item) => item.id === id) || activeProfile());
    toast("资料已保存，并用于当前面试。");
    return id || state.active_profile_id;
  }
  function activateMaterial(name) {
    $$("[data-material]").forEach((button) => { const active = button.dataset.material === name; button.classList.toggle("active", active); button.setAttribute("aria-selected", String(active)); button.tabIndex = active ? 0 : -1; });
    $$("[data-pane]").forEach((node) => { node.hidden = node.dataset.pane !== name; });
    $("import-target").value = name;
  }
  async function importFile() {
    const file = $("import-file").files[0];
    if (!file) return;
    const target = $("import-target").value;
    const button = $("import-file-button");
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "正在导入…";
    const help = $("import-help");
    help.className = "field-help import-help";
    help.setAttribute("role", "status");
    setText("import-help", `正在读取 ${file.name}，请稍候…`);
    const timeout = new AbortController();
    const timeoutId = setTimeout(() => timeout.abort(), 60000);
    try {
      if (!/\.(pdf|docx|txt|md)$/i.test(file.name)) throw new Error("暂不支持这个文件格式。请使用带文字的 PDF、Word (.docx)、TXT 或 Markdown；旧版 .doc 请另存为 .docx。");
      if (!file.size) throw new Error("所选文件为空，请重新选择。");
      if (file.size > 8 * 1024 * 1024) throw new Error("文件超过 8 MB，请压缩 PDF 或只保留简历正文后重试。");
      const body = new FormData(); body.append("file", file);
      const result = await api("/api/import", { method: "POST", body, signal: timeout.signal });
      const input = profileInput(target);
      if (!result.text?.trim()) throw new Error("没有提取到文字。扫描版简历需要先转成文字，或直接粘贴内容。");
      input.value = [input.value.trim(), result.text].filter(Boolean).join("\n\n");
      markProfileDirty(); activateMaterial(target);
      setText("import-help", `已导入 ${result.filename || file.name}（${result.text.length} 字符），请检查内容后点击“保存并用于面试”。${result.warning || ""}`);
      help.classList.add("success-text");
      toast(result.warning || "文件内容已导入，请检查后保存。", result.warning ? "warning" : "success");
    } catch (error) {
      const message = timeout.signal.aborted ? "导入超过 60 秒，请重试或改用文字版简历。" : error.message;
      help.className = "field-help import-help error-text";
      help.setAttribute("role", "alert");
      setText("import-help", `导入失败：${message}`);
      toast(message, "error");
    } finally {
      clearTimeout(timeoutId);
      button.disabled = isClosing;
      button.textContent = "选择文件";
      $("import-file").value = "";
    }
  }
  function setPartialTranscript(text) {
    const value = typeof text === "string" ? text.trim() : "";
    setText("transcript-partial", value ? `正在识别：${value}` : "");
    $("transcript-partial").hidden = !value;
  }
  function speakerName(item) {
    if (item.role_source === "enrolled") return "我";
    const number = item.speaker_number ?? item.speaker_id;
    return Number.isInteger(number) && number > 0 ? `说话人 ${number}` : "";
  }
  function transcriptHeading(item) {
    const role = roleNames[item.role] || "待判断";
    const inferred = item.role === "candidate" || item.role === "interviewer";
    const source = item.role_source === "manual" ? "手动" : inferred && item.role_source !== "enrolled" ? "推测" : "";
    return [formatTime(item.at), speakerName(item), role, source].filter(Boolean).join(" · ");
  }
  function speechFilter(list, getSession) {
    const controls = el("div", "speech-filter");
    const label = el("label");
    const onlyUser = el("input");
    onlyUser.type = "checkbox";
    const count = el("span");
    const download = el("button", "text-button", "导出用户发言");
    download.type = "button";
    download.addEventListener("click", () => {
      const session = getSession();
      const turns = session.transcripts.filter((turn) => turn.role === "candidate");
      const lines = ["# 用户语音转写", "", session.name || "面试会话", "", ...turns.map((turn) => `- ${transcriptHeading(turn)} ${turn.text}`)];
      downloadMarkdown(lines, "用户语音", session.id);
    });
    label.append(onlyUser, count);
    controls.append(label, download);
    const empty = el("div", "speech-empty", "暂无用户语音。取消筛选后可查看全部发言。");
    let sessionId;
    function update() {
      const session = getSession();
      if (session.id !== sessionId) onlyUser.checked = false;
      sessionId = session.id;
      const total = session.transcripts.filter((turn) => turn.role === "candidate").length;
      count.textContent = `只看用户语音（${total}）`;
      download.disabled = !total;
      list.classList.toggle("user-only", onlyUser.checked);
      empty.hidden = !onlyUser.checked || total > 0;
      controls.hidden = !session.transcripts.length;
    }
    onlyUser.addEventListener("change", () => {
      update();
      list.scrollTop = list.id === "transcript-list" ? list.scrollHeight : 0;
    });
    list.before(controls, empty);
    return update;
  }
  const updateSpeechFilter = speechFilter($("transcript-list"), () => state.session);
  function rolePicker(item) {
    const select = el("select", "transcript-role");
    const speaker = speakerName(item);
    const manual = item.role_source === "manual";
    const scope = speaker ? "修改只同步这次监听中同编号的发言" : "未分配编号，仅修改这一句";
    const source = manual ? "已手动标记" : item.role_source === "enrolled" ? "匹配到我的声纹" : item.speaker_uncertain ? "未能确认说话人，未自动回答，可按 F2 手动提交" : item.role_source === "voice" ? "结合声纹和文字推测" : "根据文字推测";
    select.title = `${source}。${scope}。`;
    select.setAttribute("aria-label", `${speaker || formatTime(item.at)}的角色，${scope}`);
    const auto = el("option", "", manual ? "恢复自动判断" : `自动 · ${roleNames[item.role]}`);
    auto.value = "auto";
    select.append(auto);
    for (const value of ["interviewer", "candidate"]) {
      const option = el("option", "", roleNames[value]);
      option.value = value;
      select.append(option);
    }
    const previous = manual ? item.role : "auto";
    select.value = previous;
    select.addEventListener("change", async () => {
      select.disabled = true;
      try {
        const result = await post("/api/transcript/role", { id: item.id, role: select.value });
        updateTranscripts(result.items);
      } catch (error) {
        select.value = previous;
        toast(error.message, "error");
      } finally {
        select.disabled = isClosing;
      }
    });
    return select;
  }
  function showOriginal(parent, turn) {
    if (!turn.original_text || turn.original_text === turn.text) return;
    const original = el("details", "transcript-original");
    original.append(el("summary", "", "已纠正术语 · 查看原文"), el("div", "", turn.original_text));
    parent.append(original);
  }
  function transcriptRow(transcript) {
    const item = el("div", "transcript-item");
    if (roleNames[transcript.role]) {
      item.dataset.role = transcript.role;
      const meta = el("div", "transcript-meta");
      const speaker = speakerName(transcript);
      if (speaker) meta.append(el("strong", "", speaker));
      if (transcript.id && transcript.role_source) meta.append(rolePicker(transcript));
      else meta.append(el("span", "transcript-role", roleNames[transcript.role]));
      if (transcript.role === "interviewer" && transcript.question) meta.append(el("span", "question-tag", "提问"));
      item.append(meta);
    }
    const time = el("time", "", `${formatTime(transcript.at)}${transcript.asr_ms != null ? ` · 识别 ${latency(transcript.asr_ms)}` : ""}`);
    if (transcript.asr_ms != null) time.title = "本段声音转为文字的耗时，不包含等待问题结束的停顿。";
    if (dateValue(transcript.at)) time.dateTime = dateValue(transcript.at).toISOString();
    const add = el("button", "", transcript.question && transcript.question !== transcript.text ? "加入提取的问题 ↗" : "加入问题 ↗");
    add.type = "button";
    add.title = transcript.question || "加入问题，编辑后回答";
    add.addEventListener("click", () => {
      const input = $("manual-question");
      input.value = [input.value.trim(), transcript.question || transcript.text].filter(Boolean).join("\n");
      input.focus();
      setText("live-status-message", "已加入问题框。可以合并其他片段、纠正识别文字，再生成回答。");
    });
    const actions = el("div", "transcript-actions");
    actions.append(time, add);
    item.append(el("p", "", transcript.text));
    showOriginal(item, transcript);
    item.append(actions);
    return item;
  }
  function updateTranscripts(items) {
    const updated = new Map(items.map((item) => [item.id, item]));
    const list = $("transcript-list");
    const scrollTop = list.scrollTop;
    state.session.transcripts.forEach((old, index) => {
      const item = updated.get(old.id);
      if (!item) return;
      state.session.transcripts[index] = item;
      list.children[index].replaceWith(transcriptRow(item));
    });
    list.scrollTop = scrollTop;
    updateSpeechFilter();
  }
  function renderTranscripts(append = false) {
    updateSpeechFilter();
    setText("transcript-count", `${state.session.transcripts.length} 条`);
    const list = $("transcript-list");
    if (!state.session.transcripts.length) {
      if (!list.querySelector(".empty-transcript")) {
        const empty = el("div", "empty-transcript");
        const wave = el("div", "wave-illustration"); for (let i = 0; i < 7; i++) wave.append(el("i"));
        empty.append(wave, el("strong", "", "等待对话开始"), el("p", "", "开启监听后，对话会显示在这里。"), el("span", "", "选择转写片段可编辑问题")); list.replaceChildren(empty);
      }
      return;
    }
    const nearBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
    // Keep existing controls in place while another turn arrives.
    if (append && state.session.transcripts.length > 1) list.append(transcriptRow(state.session.transcripts.at(-1)));
    else list.replaceChildren(...state.session.transcripts.map(transcriptRow));
    if (nearBottom) list.scrollTop = list.scrollHeight;
  }
  function renderLiveQuestions() {
    const { pending = [], queued = [] } = state.live_questions || {};
    const cutting = state.session.listening && state.capabilities.audio_status?.cutting;
    const list = $("transcript-list");
    const pinned = list.scrollHeight - list.scrollTop - list.clientHeight < 8;
    $("live-questions").hidden = !pending.length && !queued.length;
    $("pending-group").hidden = !pending.length;
    $("queued-questions").hidden = !queued.length;
    const action = state.settings.auto_answer
      ? (pending.length > 1 ? "自动合并回答" : "自动回答")
      : (pending.length > 1 ? "F2 一起回答" : "F2 回答");
    for (const [id, entries, label] of [
      ["pending-questions", pending, `${pending.length} 段待答 · ${action}`],
      ["queued-questions", queued, `${queued.length} 组追问排队中 · 依次回答`],
    ]) {
      const group = $(id);
      if (!entries.length) group.open = false;
      const summary = group.querySelector("summary");
      if (summary.textContent !== label) summary.textContent = label;
      group.querySelector("ol").replaceChildren(...entries.map((text) => el("li", "", text)));
    }
    setText("cut-action", cutting ? "正在识别…" : pending.length > 1 ? "一起回答" : "回答面试官问题");
    if (pinned) list.scrollTop = list.scrollHeight;
  }
  function selectedAudio() {
    const value = $("audio-device").value;
    const microphone = value.startsWith("mic:");
    return { device_id: value === "" ? null : Number(microphone ? value.slice(4) : value), microphone, speaker_tracking: $("speaker-tracking").checked };
  }
  function syncStartShortcut(force = false) {
    // The native overlay also starts listening with this page's audio selection.
    if (socket?.readyState !== WebSocket.OPEN || !["Windows", "macOS"].includes(state.capabilities.platform)) return;
    const active = devicesReady && currentView === "live" && !isClosing && !savingSpeakerTracking && !document.querySelector("dialog[open]");
    const config = active ? JSON.stringify(selectedAudio()) : "";
    if (!force && lastStartShortcut === config) return;
    socket.send("start-shortcut:" + config);
    lastStartShortcut = config;
  }
  function renderAudio() {
    const listening = Boolean(state.session.listening);
    const status = state.capabilities.audio_status || {};
    const mic = listening ? status.microphone : $("audio-device").value.startsWith("mic:");
    const tracking = listening && status.speaker_mode ? status.speaker_mode !== "off" : state.settings.speaker_tracking !== false;
    const voice = state.capabilities.voiceprint || {};
    const mode = listening ? status.speaker_mode : state.capabilities.speaker_engine;
    const counter = $("speaker-count");
    counter.hidden = !tracking || !voice.speaker_limit || mode === "text" || mode === "unavailable";
    if (!counter.hidden) {
      const prefix = listening && mode === "voice" ? "本轮 " + voice.speaker_count + " / " : "最多 ";
      counter.textContent = prefix + voice.speaker_limit + " 人";
    }
    $("open-voiceprint").hidden = state.capabilities.platform !== "Windows";
    $("open-voiceprint").disabled = listening;
    $("open-voiceprint").classList.toggle("saved", Boolean(voice.saved));
    $("open-voiceprint").title = listening ? "请先停止监听，再管理我的声纹" : voice.saved ? "声纹已保存，可重新录制或删除" : "录制一次，下次自动识别我";
    const speakerSwitch = $("speaker-tracking");
    if (!savingSpeakerTracking) speakerSwitch.checked = tracking;
    speakerSwitch.disabled = listening || savingSpeakerTracking || isClosing;
    speakerSwitch.parentElement.title = listening ? "停止监听后可切换" : "按声音区分说话人，按提问和作答推测角色";
    const cutting = listening && status.cutting;
    $("answer-current").disabled = !listening || finishingQuestion || Boolean(cutting);
    renderLiveQuestions();
    let hint = mic ? "共用麦克风 · 根据文字推测提问和作答" : "按需选择电脑声音或麦克风";
    if (tracking) {
      if (mode === "download") hint = "首次监听联网下载约 27 MB 声纹模型，下载期间按文字判断。";
      else if (mode === "loading") hint = "正在准备声纹模型，暂按文字判断角色。";
      else if (mode === "text" || mode === "unavailable") hint = "声纹识别不可用，仅按文字推测角色。可逐句修改。";
      else if (voice.saved) hint = listening
        ? (voice.active ? (state.settings.asr_provider === "qwen" && state.settings.auto_answer
          ? "识别到我的声音时，立即检查并提交上一段完整提问。"
          : "已启用我的声纹。标为「我」的发言不会自动回答。") : "个人声纹未加载，本次使用临时编号。")
        : "已保存我的声纹。开始监听后自动识别我。";
      else hint = "临时声纹仅用于本轮监听，重新监听时从 1 开始编号。";
    }
    const mutedCapture = $("audio-device").selectedOptions[0]?.dataset.processLoopback === "true";
    if (mutedCapture) {
      const guidance = "可静音 Windows，请保持网页或会议声音开启。其他应用的声音也会被采集。";
      hint = tracking ? guidance + hint : guidance;
    }
    setText("input-hint", hint);
    setText("auto-answer-label", tracking ? "仅自动回答面试官的提问" : "问题结束后自动回答");
    $("auto-answer").parentElement.title = state.settings.asr_provider === "qwen"
      ? `完整问题稳定 200 毫秒且连续静音 ${state.settings.qwen_quiet_ms ?? defaults.qwen_quiet_ms} 毫秒时，可用千问临时转写提前回答。可在「连接与设置」调整。` : "";
    $("qwen-quiet-ms").disabled = listening;
    const windows = state.capabilities.platform === "Windows";
    const scope = status.global_f2 ? "全局 F2" : windows ? "F2 全局注册失败，仅页内可用" : "页内 F2";
    const startScope = globalStartRegistered ? "全局 Alt + Q" : windows && lastStartShortcut && globalStartRegistered === false
      ? "Alt + Q 全局注册失败，仅页内可用" : "页内 Alt + Q";
    const note = state.settings.auto_answer && mic && !tracking ? "仅自动回答疑似提问" : "无需等待停顿";
    setText("auto-answer-note", listening ? `${scope} · ${note}` : `${startScope} 开始监听 · F2 回答问题`);
    syncStartShortcut();
    $("answer-current").title = listening ? "提交本轮提问，已有回答正在生成时会排队" : "请先开始监听";
    $("toggle-listening").classList.toggle("listening", listening);
    if (listening) $("toggle-listening").removeAttribute("aria-keyshortcuts");
    else $("toggle-listening").setAttribute("aria-keyshortcuts", "Alt+Q");
    $("toggle-listening").querySelector("kbd").hidden = listening;
    $("toggle-listening").querySelector("span").textContent = listening ? "停止监听" : "开始监听";
    $("toggle-listening").querySelector("use").setAttribute("href", listening ? "#i-stop" : "#i-wave");
    $("listening-dot").classList.toggle("on", listening);
    $("audio-device").disabled = listening;
    $("refresh-devices").disabled = listening;
    $("warmup").hidden = state.settings.asr_provider !== "local";
    if (!listening) { setPartialTranscript(""); $("level-fill").style.width = "0%"; setText("audio-status-label", "尚未监听"); }
    else setText("audio-status-label", "正在倾听");
  }
  function voiceprintStatus(text, failed = false) {
    setText("voiceprint-status", text);
    $("voiceprint-status").classList.toggle("error-text", failed);
  }
  function renderVoiceprintTests() {
    const labels = { match: "识别为本人", uncertain: "无法确认", different: "未匹配本人" };
    for (const mode of ["self", "other"]) {
      const result = voiceprintTests[mode];
      const item = $(`voiceprint-test-${mode}-result`);
      item.hidden = !result;
      if (!result) continue;
      item.classList.toggle("failed", !result.passed);
      const name = mode === "self" ? "本人测试" : "他人测试";
      const advice = result.passed ? (mode === "self" ? "两段均识别为本人。" : "两段均未匹配本人。") :
        (mode === "self" ? "存在漏识别或不确定的片段，建议更换环境或重新录制声纹。" : "存在可能误识别的片段，建议在安静环境重新录制本人声纹后复测。");
      item.replaceChildren(
        el("strong", "", `${name}：${result.passed ? "通过" : "未通过"}`),
        el("p", "", result.segments.map((s, i) => `片段 ${i + 1}：${s.score.toFixed(3)}（${labels[s.label]}）`).join(" · ")),
        el("p", "", `判断阈值：≥ ${result.match_threshold.toFixed(2)} 匹配，低于 ${result.uncertain_threshold.toFixed(2)} 不匹配，其余不确定。`),
        el("p", "", advice)
      );
    }
    $("voiceprint-test-results").hidden = !voiceprintTests.self && !voiceprintTests.other;
  }
  function renderVoiceprintDialog() {
    const { saved, phase } = state.capabilities.voiceprint || {};
    const recording = phase === "recording";
    const pending = voiceprintRequest || (phase && phase !== "idle");
    const device = $("voiceprint-device");
    const unavailable = state.capabilities.speaker_engine === "unavailable";
    device.disabled = pending;
    $("record-voiceprint").hidden = pending;
    $("record-voiceprint").disabled = !device.value || unavailable || state.session.listening;
    $("cancel-voiceprint").hidden = !pending;
    $("delete-voiceprint").hidden = !saved || pending;
    $("voiceprint-test-panel").hidden = !saved;
    for (const mode of ["self", "other"]) {
      $(`test-voiceprint-${mode}`).disabled = pending || !device.value || unavailable || state.session.listening;
    }
    renderVoiceprintTests();
    setText("record-voiceprint", saved ? "重新录制并保存" : "录制并保存");
    setText("voiceprint-info", saved ? "已保存一份声纹，请通过下方验证确认匹配效果。重新录制成功后会替换原声纹。" : "开启「区分说话人」后，匹配的发言会标为「我」，不会触发自动回答。");
    setText("voiceprint-reading-title", voiceprintTestMode === "other" ? "请由另一位已同意测试的人独自朗读约 8 秒" : voiceprintTestMode === "self" ? "请由本人独自朗读约 8 秒" : "请独自朗读约 8 秒");
    setText("voiceprint-reading-text", voiceprintTestMode ? "今天我想介绍一次实际遇到的问题，以及我是怎样分析原因、解决问题并验证结果的。" : "你好，我正在准备下一场面试。我会结合自己做过的项目，介绍遇到的困难、解决的过程和最后的收获。");
    const progress = $("voiceprint-progress");
    progress.hidden = !recording;
    if (!recording) {
      clearInterval(voiceprintTimer);
      voiceprintTimer = null;
    }
    if (recording && !voiceprintTimer) {
      const started = performance.now();
      progress.value = 0;
      voiceprintTimer = setInterval(() => {
        progress.value = Math.min(8, (performance.now() - started) / 1000);
      }, 100);
    }
    if (recording) voiceprintStatus("正在录制，请开始朗读…");
    else if (phase === "processing") voiceprintStatus(voiceprintTestMode ? "正在本机比较声纹…" : "正在本机提取声纹…");
    else if (pending) voiceprintStatus("正在准备本地模型，请等待录制提示…");
    else if (unavailable) voiceprintStatus("未安装声纹组件，请安装 Windows 语音依赖。", true);
    else if (!device.value) voiceprintStatus("请先选择一个麦克风。");
    else if (state.capabilities.speaker_engine === "download") voiceprintStatus("首次录制会先下载约 27 MB 的声纹模型。");
    else voiceprintStatus("准备好后再开始，录制期间请让周围的人保持安静。");
  }
  function openVoiceprint() {
    const device = $("voiceprint-device");
    const empty = el("option", "", "选择麦克风");
    empty.value = "";
    device.replaceChildren(empty);
    for (const mic of deviceList.filter((d) => d.source === "microphone")) {
      const option = el("option", "", mic.name);
      option.value = String(mic.id);
      device.append(option);
    }
    const selected = $("audio-device").value;
    if (selected.startsWith("mic:")) device.value = selected.slice(4);
    renderVoiceprintDialog();
    $("voiceprint-dialog").showModal();
  }
  async function recordVoiceprint(expected = null) {
    const id = $("voiceprint-device").value;
    if (!id || voiceprintRequest) return;
    voiceprintRequest = true;
    voiceprintTestMode = expected;
    if (expected) voiceprintTests[expected] = null;
    renderVoiceprintDialog();
    let message, failed = false;
    try {
      const result = await post(expected ? "/api/voiceprint/test" : "/api/voiceprint", { microphone: true, device_id: Number(id), ...(expected ? { expected } : {}) });
      if (expected && !result.cancelled) {
        voiceprintTests[expected] = result;
        state.capabilities.speaker_engine = "ready";
        message = result.passed ? "测试通过，可继续进行另一项测试。" : "测试未通过，请查看下方结果。";
        failed = !result.passed;
      } else if (result.saved) {
        voiceprintTests.self = voiceprintTests.other = null;
        state.capabilities.voiceprint.saved = true;
        state.capabilities.speaker_engine = "ready";
        message = "声纹已保存。建议先进行本人测试，确认能正确匹配你的声音。";
      } else message = "已取消录制，原有声纹未变。";
    } catch (error) {
      message = error.message;
      failed = true;
    } finally {
      voiceprintRequest = false;
      voiceprintTestMode = null;
      state.capabilities.voiceprint.phase = "idle";
      renderVoiceprintDialog();
      renderAudio();
      voiceprintStatus(message, failed);
    }
  }
  async function cancelVoiceprint() {
    voiceprintStatus("正在取消录制…");
    try { await post("/api/voiceprint/cancel"); }
    catch (error) { voiceprintStatus(error.message, true); }
  }
  async function deleteVoiceprint() {
    if (!window.confirm("删除本机保存的个人声纹？所有面试档案将停止使用它，历史记录会保留。")) return;
    try {
      await api("/api/voiceprint", { method: "DELETE" });
      state.capabilities.voiceprint.saved = false;
      voiceprintTests.self = voiceprintTests.other = null;
      renderVoiceprintDialog();
      renderAudio();
      voiceprintStatus("声纹已删除。");
    } catch (error) { voiceprintStatus(error.message, true); }
  }
  function renderAnswer() {
    const answer = currentAnswer();
    const titles = { prepare: "面试准备", review: "面试复盘" };
    setText("answer-type", titles[answer?.mode] || "口述回答");
    const streaming = Boolean(generatingId || pendingGeneration);
    $("stop-answer").hidden = !streaming;
    $("generate-answer").disabled = streaming;
    $("answer-empty").hidden = Boolean(answer);
    $("answer-article").hidden = !answer;
    $("answer-tools").hidden = !answer?.text;
    $("card-from-answer").hidden = !answer?.text || answer.status !== "done" || answer.mode !== "answer";
    $("generation-state").classList.toggle("generating", streaming);
    setText("generation-state", streaming ? "正在生成" : answer?.status === "error" ? "生成未完成" : answer ? answer.cancelled || answer.status === "cancelled" ? "已停止" : "已完成" : "等待问题");
    setText("answer-latency", answer?.first_token_ms != null ? `首字 ${latency(answer.first_token_ms)}` : "");
    if (answer) {
      const modeLabels = { answer: "当前问题", prepare: "面试准备", review: "面试复盘" };
      $("answer-article").querySelector(".question-label").textContent = modeLabels[answer.mode] || "当前问题";
      setText("answer-question", answer.question || (answer.mode === "prepare" ? "面试准备清单" : answer.mode === "review" ? "本场面试复盘" : "口述回答"));
      setText("answer-body", answer.text || (answer.status === "error" ? answer.error || "生成未完成，请检查连接后重试。" : "正在结合你的资料组织回答……"));
      $("answer-body").classList.toggle("streaming", answer.id === generatingId);
      const sources = (answer.sources || []).map((source) => typeof source === "string" ? source : source.label || source.name || source.title || "面试资料");
      setText("answer-sources", sources.length ? `参考资料：${sources.join(" · ")}` : "");
      const rating = typeof answer.feedback === "string" ? answer.feedback : answer.feedback?.rating;
      $("feedback-useful").classList.toggle("selected", rating === "useful");
      $("feedback-improve").classList.toggle("selected", rating === "improve");
      $("feedback-useful").setAttribute("aria-pressed", String(rating === "useful"));
      $("feedback-improve").setAttribute("aria-pressed", String(rating === "improve"));
      setText("answer-footnote", answer.total_ms != null ? `本次生成 ${latency(answer.total_ms)} · 以真实经历为依据` : "以真实经历为依据 · 由你决定如何表达");
    } else setText("answer-footnote", "以真实经历为依据 · 由你决定如何表达");
    const select = $("answer-select");
    const existing = [...select.options].map((option) => option.value).join(",");
    const wanted = state.session.answers.map((item) => item.id).join(",");
    if (existing !== wanted) {
      select.replaceChildren();
      state.session.answers.forEach((item, index) => { const option = el("option", "", `${String(index + 1).padStart(2, "0")} · ${(item.question || (item.mode === "prepare" ? "面试准备清单" : "面试复盘")).slice(0, 65)}`); option.value = item.id; select.append(option); });
    }
    select.value = selectedAnswerId || "";
    $("previous-answers").hidden = state.session.answers.length < 2;
  }
  function queueAnswerRender() {
    if (answerRenderQueued) return;
    answerRenderQueued = true;
    requestAnimationFrame(() => { answerRenderQueued = false; renderAnswer(); });
  }
  async function generateAnswer(mode = "answer") {
    if (generatingId || pendingGeneration) { toast("当前回答仍在生成，可以先停止生成。", "warning"); return; }
    let question = $("manual-question").value.trim();
    if (mode === "answer" && !question) { toast("先输入问题，或从左侧选择面试官的话。", "warning"); $("manual-question").focus(); return; }
    if (mode !== "answer") {
      if (profileDirty || !editorId) { const saved = await saveProfile(); if (!saved) return; }
      else if (editorId !== state.active_profile_id) { await post("/api/profiles/active", { id: editorId }); await refreshState(); }
      question = mode === "prepare" ? "请结合我的简历、岗位要求和公司资料，整理一份重点明确、可以直接练习的面试准备清单。" : "请结合本场面试的问题、我的资料和回答反馈，复盘表达质量、知识缺口以及下一步练习建议。";
    }
    navigate("live"); pendingGeneration = true; renderAnswer();
    setText("live-status-message", "正在结合当前资料生成回答，文字会逐步显示。");
    try {
      const result = await post("/api/answer", { question, mode });
      if (result.id && !state.session.answers.some((answer) => answer.id === result.id)) {
        state.session.answers.push({ id: result.id, question, mode, text: "", status: "streaming", at: new Date().toISOString() });
        generatingId = result.id; selectedAnswerId = result.id;
      }
      if (mode === "answer") $("manual-question").value = "";
    } catch (error) { setText("live-status-message", error.message); throw error; }
    finally { pendingGeneration = false; renderAnswer(); }
  }
  async function loadDevices() {
    const result = await api("/api/audio/devices");
    deviceList = result.devices || [];
    const select = $("audio-device"); const prior = select.value;
    const option = el("option", "", state.capabilities?.platform === "macOS" ? "系统播放声音（所有应用）" : "系统默认播放设备"); option.value = ""; select.replaceChildren(option);
    for (const device of deviceList) {
      const mic = device.source === "microphone";
      const prefix = device.process_loopback ? "" : mic ? "麦克风 · " : "电脑声音 · ";
      const item = el("option", "", `${prefix}${device.name}${device.is_default ? " · 默认" : ""}`);
      if (device.process_loopback) item.dataset.processLoopback = "true";
      item.value = (mic ? "mic:" : "") + String(device.id);
      select.append(item);
    }
    // Microphones are deliberately not persisted; a device refresh also
    // clears a previous microphone selection to avoid stale device indices.
    const selected = state.settings.device_id == null ? (prior.startsWith("mic:") ? "" : prior) : String(state.settings.device_id);
    select.value = [...select.options].some((item) => item.value === selected) ? selected : "";
    // Reflect an already running microphone on reconnect without restoring
    // microphone consent in the settings for future sessions.
    const current = state.capabilities.audio_status;
    if (state.session.listening && current?.microphone) select.value = `mic:${current.device_id}`;
    devicesReady = true;
    renderAudio();
    if (result.error) { toast(result.error, "warning"); setText("live-status-message", result.error); }
  }
  function updateVocabularyHelp() {
    const mode = $("asr-vocabulary").value;
    const sample = $("term-sample");
    const reliabilitySample = "松岩动力的 Dora 做过哪些测试？你们主要做赛摩和飞摩吗？";
    if (sample.value === sample.defaultValue || sample.value === reliabilitySample) {
      sample.value = mode === "reliability" ? reliabilitySample : sample.defaultValue;
    }
    const help = {
      general: "通用面试不向千问发送预设词表。你仍可在下方设置本地纠错。",
      robotics: "向千问发送机器人测试词表，并在本机结合语境纠正命令、型号和协议名。可在转写中展开查看原文。",
      reliability: "向千问发送 35 个预设词，包括松延动力、Dora、沃德检测和氯化钠溶液。本机结合语境纠错，转写中可查看原文。",
    };
    setText("vocabulary-help", help[mode]);
  }
  function showQuietTime() {
    const control = $("qwen-quiet-ms");
    const label = `${control.value} 毫秒`;
    control.setAttribute("aria-valuetext", label);
    setText("qwen-quiet-value", label);
  }
  function settingValue(input) {
    return ["range", "number"].includes(input.type) ? input.valueAsNumber : input.value.trim();
  }
  function fillSettings() {
    const settings = { ...defaults, ...state.settings };
    for (const [name, id] of Object.entries(settingInputs)) $(id).value = settings[name] ?? defaults[name] ?? "";
    showQuietTime();
    updateVocabularyHelp();
    $("deepseek-key").value = ""; $("cloud-asr-key").value = "";
    $("delete-deepseek-key").checked = false; $("delete-cloud-key").checked = false;
    settingsDirty = false; setText("settings-save-status", "设置保存在本机"); toggleAsrFields();
  }
  function renderPlatformHelp() {
    let note = $("audio-platform-help");
    if (!note) {
      note = el("p", "field-help", "");
      note.id = "audio-platform-help";
      $("audio-device").closest(".audio-bar").after(note);
    }
    note.textContent = state.capabilities?.audio_note || "";
    note.hidden = !note.textContent;
  }
  function renderSecretStatus() {
    const failed = Boolean(state.capabilities?.secret_error);
    const notice = $("secret-read-error");
    if (notice && state.capabilities?.platform === "macOS") {
      notice.textContent = "已保存的 API 密钥暂时无法读取。请确认当前 Mac 的登录钥匙串已解锁，并允许面试伴航访问；简历和资料仍保存在本机。";
    }
    if (notice) notice.hidden = !failed;
    for (const [name, id] of [["deepseek_key_set", "deepseek-key-status"], ["cloud_asr_key_set", "cloud-key-status"]]) {
      const unreadable = failed && !state.settings[name];
      setText(id, state.settings[name] ? "已保存" : unreadable ? "读取失败" : "尚未配置");
      $(id).classList.toggle("error-text", unreadable);
    }
    $("deepseek-key").placeholder = state.settings.deepseek_key_set ? "已保存密钥；留空保持不变" : failed ? "已保存密钥暂时无法读取" : "输入你的 DeepSeek API Key";
    $("cloud-asr-key").placeholder = state.settings.cloud_asr_key_set ? "已保存语音密钥；切换平台时请填写新密钥" : failed ? "已保存密钥暂时无法读取" : $("asr-provider").value === "qwen" ? "输入阿里云百炼 API Key" : "输入语音服务密钥";
  }
  function toggleAsrFields() {
    const localOption = $("asr-provider").querySelector('option[value="local"]');
    if (localOption) {
      localOption.hidden = Boolean(state.capabilities?.cloud_edition);
      localOption.disabled = Boolean(state.capabilities?.cloud_edition);
    }
    const provider = $("asr-provider").value;
    const local = provider === "local";
    const qwen = provider === "qwen";
    $("local-asr-fields").hidden = !local;
    $("cloud-asr-fields").hidden = provider !== "cloud";
    $("qwen-asr-fields").hidden = !qwen;
    $("remote-asr-fields").hidden = local;
    $("qwen-key-help").hidden = !qwen;
    $("asr-advanced-settings").hidden = qwen;
    setText("cloud-key-label", qwen ? "阿里云百炼 API Key" : "语音服务 API Key");
    renderSecretStatus();
    setText("remote-audio-note", qwen ? "开启监听后，所选电脑声音或麦克风音频会实时发送给阿里云进行识别。费用以服务商为准。" : "开启监听后，所选音频片段会发送给这里配置的语音服务。费用以服务商为准。");
  }
  async function saveSettings(quiet = false) {
    for (const input of $$("#settings-form input[type='number']")) if (!input.reportValidity()) throw new Error("请检查停顿与延迟调节中的数值。");
    if ($("asr-provider").value === "cloud" && !$("cloud-asr-url").reportValidity()) throw new Error("请填写有效的云端识别接口地址。");
    const settings = {};
    for (const [name, id] of Object.entries(settingInputs)) {
      const value = settingValue($(id));
      if (value !== (state.settings[name] ?? defaults[name] ?? "")) settings[name] = value;
    }
    if ($("deepseek-key").value.trim()) settings.deepseek_key = $("deepseek-key").value.trim();
    if ($("cloud-asr-key").value.trim()) settings.cloud_asr_key = $("cloud-asr-key").value.trim();
    if ($("delete-deepseek-key").checked) settings.delete_deepseek_key = true;
    if ($("delete-cloud-key").checked) settings.delete_cloud_asr_key = true;
    await post("/api/settings", settings);
    settingsDirty = false;
    await refreshState(); fillSettings();
    if (!quiet) toast("设置已保存。");
  }
  async function applyChinesePreset() {
    const status = $("asr-preset-status");
    const preset = { asr_language: "zh", asr_quality: "accurate", silence_ms: 900, min_speech_ms: 200, energy_threshold: .003 };
    status.className = "field-help";
    status.setAttribute("role", "status");
    if (state.session.listening) {
      status.className = "field-help error-text";
      status.setAttribute("role", "alert");
      setText("asr-preset-status", "请先停止监听，再应用中文面试优化。");
      return;
    }
    setText("asr-preset-status", "正在应用中文面试优化…");
    const priorValues = Object.fromEntries(Object.keys(preset).map((name) => [name, $(settingInputs[name]).value]));
    settingsDirty = true; // Keep other settings and API key drafts intact during state broadcasts.
    try {
      await post("/api/settings", preset);
      state.settings = { ...state.settings, ...preset };
      for (const [name, value] of Object.entries(preset)) {
        const input = $(settingInputs[name]);
        if (input.value === priorValues[name]) input.value = String(value);
      }
      setText("asr-preset-status", "中文面试优化已保存。英文或中英混合面试，请将对话语言切回“自动（中英）”并保存。");
      status.className = "field-help success-text";
      toast("中文面试优化已保存。准确模式会增加一些识别等待时间。");
    } catch (error) {
      setText("asr-preset-status", error.message);
      status.className = "field-help error-text";
      status.setAttribute("role", "alert");
      throw error;
    } finally {
      settingsDirty = Object.entries(settingInputs).some(([name, id]) => {
        const input = $(id);
        const value = settingValue(input);
        return value !== (state.settings[name] ?? defaults[name] ?? "");
      }) || Boolean($("deepseek-key").value.trim() || $("cloud-asr-key").value.trim() || $("delete-deepseek-key").checked || $("delete-cloud-key").checked);
      setText("settings-save-status", settingsDirty ? "有未保存的修改" : "设置保存在本机");
    }
  }
  async function openOverlay() {
    if (overlayOpening) return;
    overlayOpening = true;
    $$(".overlay-open").forEach((button) => { button.disabled = true; });
    const status = $("overlay-status");
    status.className = "overlay-status field-help";
    status.setAttribute("role", "status");
    setText("overlay-status", "正在打开回答悬浮窗…");
    try {
      const result = await post("/api/overlay/open", { answer_id: selectedAnswerId || null });
      if (!result.opened) throw new Error("悬浮窗未能打开，请稍后重试。");
      overlayOpened = true;
      setText("overlay-status", "悬浮窗会同步最新回答。拖动顶部可移动，点击最小化左侧的箭头可折叠或展开。");
      toast("回答悬浮窗已打开。点击顶部向上箭头可折叠，收听会继续。");
    } catch (error) {
      setText("overlay-status", error.message);
      status.className = "overlay-status field-help error-text";
      status.setAttribute("role", "alert");
      throw error;
    } finally {
      overlayOpening = false;
      $$(".overlay-open").forEach((button) => { button.disabled = false; });
    }
  }
  async function warmup(saveFirst = false) {
    if (saveFirst) await saveSettings(true);
    const local = state.settings.asr_provider === "local";
    const message = local ? "正在预热识别，首次使用可能需要下载模型。" : "云端识别无需本地模型预热。保存密钥后即可开始监听。";
    setText("warmup-status", message);
    setText("live-status-message", message);
    if (local) await post("/api/audio/warmup");
    toast(local ? "已开始预热识别，状态会显示在这里。" : message);
  }
  async function loadHistory() {
    const result = await api("/api/sessions");
    const sessions = Array.isArray(result) ? result : result.sessions || result.archives || [];
    const list = $("history-list"); list.replaceChildren();
    setText("history-count", `${sessions.length} 场`);
    if (!sessions.length) { list.append(el("div", "history-empty", "还没有归档会话。\n新建会话后，可在这里回看。")); return; }
    for (const session of sessions) {
      const button = el("button", `history-entry${session.id === archive?.id ? " active" : ""}`); button.type = "button"; button.dataset.sessionId = session.id;
      button.append(el("strong", "", session.title || session.profile_name || session.name || `面试会话 · ${formatTime(session.created_at || session.at || session.started_at, true)}`));
      const answers = session.answer_count ?? session.answers_count ?? session.answers?.length;
      button.append(el("span", "", [formatTime(session.created_at || session.at || session.started_at, true), session.transcript_count != null ? `${session.transcript_count} 条转写` : null, answers != null ? `${answers} 次回答` : null].filter(Boolean).join(" · ")));
      button.addEventListener("click", () => busy(button, async () => {
        const result = await api(`/api/sessions/${encodeURIComponent(session.id)}`); archive = cleanSession(result.session || result);
        $$(".history-entry").forEach((item) => item.classList.toggle("active", item.dataset.sessionId === session.id)); renderArchive();
      })); list.append(button);
    }
  }
  function renderArchive() {
    if (!archive) return;
    const detail = $("history-detail"); detail.replaceChildren();
    setText("history-detail-title", archive.title || archive.profile_name || archive.name || "面试会话详情");
    $("export-history").hidden = false;
    detail.scrollTop = 0;
    if (archive.transcripts.length) {
      const transcripts = el("details", "history-transcripts");
      transcripts.open = true;
      transcripts.append(el("summary", "", `会话转写 · ${archive.transcripts.length} 条`));
      const turns = el("div", "history-turns");
      transcripts.append(turns);
      const updateFilter = speechFilter(turns, () => archive);
      updateFilter();
      for (const turn of archive.transcripts) {
        const row = el("div", "history-turn");
        row.dataset.role = turn.role || "unknown";
        row.append(el("strong", "", transcriptHeading(turn)), document.createTextNode(turn.text));
        showOriginal(row, turn);
        turns.append(row);
      }
      detail.append(transcripts);
    }
    if (!archive.answers.length) {
      detail.append(el("p", "field-help", "本场暂无生成的回答。"));
      return;
    }
    const header = el("div", "history-answer-header");
    header.append(el("h3", "history-answer-title", "问题与辅助回答"));
    const starredCount = archive.answers.filter((answer) => answer.starred === true).length;
    if (starredCount) {
      const label = el("label");
      const onlyStarred = el("input");
      onlyStarred.type = "checkbox";
      onlyStarred.addEventListener("change", () => {
        for (const row of detail.querySelectorAll(".history-answer:not(.is-starred)")) row.hidden = onlyStarred.checked;
      });
      label.append(onlyStarred, `只看收藏（${starredCount}）`);
      header.append(label);
    }
    detail.append(header);
    for (const answer of archive.answers) {
      const item = el("article", "history-answer");
      const metadata = [formatTime(answer.at), answer.first_token_ms != null ? `首字 ${latency(answer.first_token_ms)}` : null].filter(Boolean).join(" · ");
      const meta = el("div", "history-meta", metadata);
      if (answer.starred === true) {
        item.classList.add("is-starred");
        meta.append(el("span", "history-star", "★ 已收藏"));
      }
      item.append(meta, el("h3", "", answer.question || "回答思路"), el("div", "answer-body", answer.text || "未生成回答内容"));
      if (answer.feedback?.rating) item.append(el("p", "field-help", `反馈：${answer.feedback.rating === "useful" ? "有帮助" : "待改进"}${answer.feedback.note ? ` · ${answer.feedback.note}` : ""}`));
      detail.append(item);
    }
  }
  function exportArchive() {
    if (!archive) return;
    const lines = ["# 面试伴航 · 会话记录", "", `会话：${archive.title || archive.profile_name || archive.name || archive.id || "面试会话"}`, ""];
    if (archive.transcripts.length) {
      lines.push("## 会话转写", "");
      for (const item of archive.transcripts) {
        lines.push(`- ${transcriptHeading(item)} ${item.text}`);
        if (item.original_text) lines.push("  - 纠错前原文　" + item.original_text);
      }
    }
    if (archive.answers.length) lines.push("", "## 问题与辅助回答", "");
    for (const answer of archive.answers) { lines.push(`### ${answer.question || "回答思路"}`, "", answer.text || "", ""); if (answer.feedback?.rating) lines.push(`反馈：${answer.feedback.rating === "useful" ? "有帮助" : "待改进"} ${answer.feedback.note || ""}`, ""); }
    downloadMarkdown(lines, "面试记录", archive.id);
  }
  function downloadMarkdown(lines, title, sessionId) {
    const url = URL.createObjectURL(new Blob(["\ufeff", lines.join("\n")], { type: "text/markdown;charset=utf-8" }));
    const anchor = el("a"); anchor.href = url; anchor.download = `${title}-${String(sessionId || "archive").replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 40)}.md`; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }
  async function feedback(rating, note = "", id = selectedAnswerId) {
    if (!id) return;
    await post("/api/feedback", { answer_id: id, rating, note });
    const answer = state.session.answers.find((item) => item.id === id);
    if (answer) answer.feedback = { rating, note };
    renderAnswer(); toast("反馈已保存，面试复盘时会参考。");
  }
  function handleMessage(message) {
    const type = message.type;
    if (type === "start_shortcut") {
      // A slower initial /api/state response may predate this registration.
      globalStartRegistered = message.global_alt_q;
      renderAudio();
      return;
    }
    if (type === "snapshot") { applyState(message); return; }
    if (type === "auto_answer") {
      state.settings.auto_answer = message.enabled;
      $("auto-answer").checked = message.enabled;
      renderAudio();
      return;
    }
    if (type === "voiceprint") {
      const changed = state.capabilities.voiceprint?.phase !== message.phase || state.capabilities.voiceprint?.saved !== message.saved;
      state.capabilities.voiceprint = message;
      if (changed && $("voiceprint-dialog").open) renderVoiceprintDialog();
      renderAudio();
      return;
    }
    if (type === "level") { $("level-fill").style.width = `${Math.min(100, Math.max(0, Number(message.value) || 0) * 100)}%`; return; }
    if (type === "status") {
      if (message.speaker_mode) {
        state.capabilities.audio_status = { ...state.capabilities.audio_status, speaker_mode: message.speaker_mode };
        if (message.speaker_mode === "voice") state.capabilities.speaker_engine = "ready";
        if (message.component === "speaker") renderAudio();
      }
      if (message.component === "audio") {
        if (message.state === "listening") state.session.listening = true;
        if (["idle", "error"].includes(message.state)) state.session.listening = false;
        state.capabilities.audio_status = { ...state.capabilities.audio_status, microphone: message.microphone, global_f2: message.global_f2, cutting: false };
        renderAudio();
      }
      if (message.component === "asr") {
        if (["idle", "error"].includes(message.state)) setPartialTranscript("");
        setText("warmup-status", message.message || ({ ready: "识别已就绪", loading: "正在加载识别模型", transcribing: "正在识别音频" })[message.state] || "");
        if (message.state === "transcribing") setText("audio-status-label", "正在识别");
        if (message.state === "ready" && state.session.listening) setText("audio-status-label", "正在倾听");
      }
      if (message.message) setText("live-status-message", message.message);
      if (message.state === "error") toast(message.message || "服务暂时不可用，请检查设置。", "error");
      return;
    }
    if (type === "transcript_partial") {
      if (state.session.listening) setPartialTranscript(message.text);
      return;
    }
    if (type === "live_questions") {
      state.live_questions = { pending: message.pending, queued: message.queued };
      renderLiveQuestions();
      return;
    }
    if (type === "question_cut") {
      state.capabilities.audio_status = { ...state.capabilities.audio_status, cutting: message.pending };
      if (message.pending) setText("live-status-message", "本轮提问将在转写完成后提交。");
      renderAudio();
      return;
    }
    if (type === "transcript_update") {
      updateTranscripts(message.items);
      return;
    }
    if (type === "transcript") {
      setPartialTranscript("");
      if (!state.session.transcripts.some((item) => item.id === message.id)) {
        state.session.transcripts.push(message);
        renderTranscripts(true);
      }
      if (state.session.listening) setText("audio-status-label", "正在倾听"); return;
    }
    if (type === "answer_start") {
      let answer = state.session.answers.find((item) => item.id === message.id);
      if (!answer) { answer = { ...message, text: "", status: "streaming" }; state.session.answers.push(answer); }
      else Object.assign(answer, message, { status: "streaming" });
      selectedAnswerId = message.id; generatingId = message.id; pendingGeneration = false;
      $("answer-content").scrollTop = 0; renderAnswer(); return;
    }
    if (type === "answer_delta") {
      let answer = state.session.answers.find((item) => item.id === message.id);
      if (!answer) { answer = { id: message.id, text: "", status: "streaming" }; state.session.answers.push(answer); selectedAnswerId = message.id; }
      answer.text = (answer.text || "") + (message.text || "");
      if (message.first_token_ms != null) answer.first_token_ms = message.first_token_ms;
      generatingId = message.id; queueAnswerRender(); return;
    }
    if (type === "answer_done") {
      const answer = state.session.answers.find((item) => item.id === message.id);
      if (answer) Object.assign(answer, message, { status: message.status === "error" ? "error" : message.cancelled ? "cancelled" : "done" });
      if (generatingId === message.id) generatingId = null;
      pendingGeneration = false; renderAnswer();
      setText("live-status-message", message.status === "error" ? message.error || "生成未完成，请检查连接后重试。" : message.cancelled ? "已停止生成。可以调整问题后重新生成。" : "回答已整理完成。结合你的真实经历，选择适合自己的表达。"); return;
    }
    if (type === "answer_error") {
      const answer = state.session.answers.find((item) => item.id === message.id);
      if (answer) { answer.status = "error"; answer.error = message.message; }
      if (!message.id || generatingId === message.id) generatingId = null;
      pendingGeneration = false; renderAnswer(); toast(message.message || "回答生成失败，请检查服务连接。", "error"); return;
    }
    if (type === "session_reset") { setPartialTranscript(""); state.live_questions = null; state.session = cleanSession(message.session); selectedAnswerId = null; generatingId = null; pendingGeneration = false; renderTranscripts(); renderAnswer(); renderAudio(); return; }
    if (type === "auto_pending") { setText("live-status-message", `正在等待问题完整：${message.text || ""}`); return; }
    if (type === "error" || type === "warning") { if (type === "error") setPartialTranscript(""); toast(message.message, type); if (message.message) setText("live-status-message", message.message); }
  }
  function connectSocket() {
    clearTimeout(reconnectTimer);
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    socket = new WebSocket(`${protocol}//${location.host}/ws`);
    socket.addEventListener("open", () => {
      lastStartShortcut = null;
      syncStartShortcut();
      reconnectDelay = 1500; $("connection-status").className = "connection-status connected"; setText("connection-text", "本机已连接");
      refreshState().catch((error) => toast(error.message, "error"));
    });
    socket.addEventListener("message", (event) => { try { handleMessage(JSON.parse(event.data)); } catch (error) { console.warn("无法处理本机状态更新", error); } });
    socket.addEventListener("close", () => {
      lastStartShortcut = null;
      globalStartRegistered = null;
      renderAudio();
      setPartialTranscript("");
      if (isClosing) return;
      $("connection-status").className = "connection-status disconnected"; setText("connection-text", "正在重新连接");
      const closedSocket = socket;
      api("/api/state").catch((error) => {
        if (isClosing || socket !== closedSocket || socket.readyState === WebSocket.OPEN) return;
        setText("connection-text", error.status === 401 || error.status === 403 ? "请从启动器重新打开" : "本机服务已断开");
        $("connection-status").title = error.message;
      });
      reconnectTimer = setTimeout(connectSocket, reconnectDelay); reconnectDelay = Math.min(reconnectDelay * 1.7, 15000);
    });
    socket.addEventListener("error", () => socket.close());
  }

  $$(".nav-item").forEach((button) => { button.setAttribute("aria-label", viewNames[button.dataset.view]); button.title = viewNames[button.dataset.view]; button.addEventListener("click", () => navigate(button.dataset.view)); });
  $$("[data-go]").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.go)));
  window.addEventListener("hashchange", () => navigate(location.hash.slice(1)));
  $("edit-context").addEventListener("click", () => navigate("prepare"));
  $("active-profile").addEventListener("change", (event) => { if (event.target.value) switchProfile(event.target.value); });
  $("profile-form").addEventListener("input", markProfileDirty);
  $("profile-form").addEventListener("submit", (event) => { event.preventDefault(); busy($("save-profile"), saveProfile); });
  $("create-profile").addEventListener("click", () => { if (mayDiscardProfile()) { loadProfile(null); activateMaterial("resume"); $("profile-name").focus(); } });
  $("delete-profile").addEventListener("click", () => busy($("delete-profile"), async () => {
    if (!editorId || !window.confirm("删除这份面试资料？已归档的会话记录会保留。")) return;
    await api(`/api/profiles/${encodeURIComponent(editorId)}`, { method: "DELETE" });
    profileDirty = false; await refreshState(); loadProfile(activeProfile() || null); toast("面试资料已删除。");
  }));
  $$("[data-material]").forEach((button, index, buttons) => {
    button.id = `tab-${button.dataset.material}`;
    button.setAttribute("aria-controls", `pane-${button.dataset.material}`);
    button.tabIndex = button.classList.contains("active") ? 0 : -1;
    const pane = document.querySelector(`[data-pane="${button.dataset.material}"]`);
    pane.id = `pane-${button.dataset.material}`; pane.setAttribute("role", "tabpanel"); pane.setAttribute("aria-labelledby", button.id);
    button.addEventListener("click", () => activateMaterial(button.dataset.material));
    button.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
      activateMaterial(buttons[next].dataset.material); buttons[next].focus();
    });
  });
  $("import-file-button").addEventListener("click", () => $("import-file").click());
  $("import-file").addEventListener("change", importFile);
  $("generate-prepare").addEventListener("click", () => busy($("generate-prepare"), () => generateAnswer("prepare")));
  $("generate-review").addEventListener("click", () => busy($("generate-review"), () => generateAnswer("review")));
  $("generate-answer").addEventListener("click", async () => { try { await generateAnswer(); } catch (error) { toast(error.message, "error"); } });
  $("skip-pending").addEventListener("click", () => busy($("skip-pending"), async () => {
    await post("/api/answer/skip-pending");
    if (socket?.readyState !== WebSocket.OPEN) await refreshState();
    setText("live-status-message", "已跳过本轮提问，继续监听。");
  }));
  $("answer-current").addEventListener("click", async () => {
    if (!state.session.listening || finishingQuestion) return;
    finishingQuestion = true;
    renderAudio();
    try {
      await post("/api/answer/current");
      if (socket?.readyState !== WebSocket.OPEN) await refreshState();
    } catch (error) {
      toast(error.message, "warning");
      setText("live-status-message", error.message);
    } finally {
      finishingQuestion = false;
      renderAudio();
    }
  });
  window.addEventListener("focus", () => syncStartShortcut(true));
  const modalObserver = new MutationObserver(() => syncStartShortcut());
  for (const dialog of $$("dialog")) modalObserver.observe(dialog, { attributes: true, attributeFilter: ["open"] });
  window.addEventListener("keydown", (event) => {
    if (isClosing || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
    if (event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.altKey && (event.code === "KeyQ" || event.key.toLowerCase() === "q")) {
      if (currentView !== "live" || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      if (!event.repeat && !state.session.listening) $("toggle-listening").click();
      return;
    }
    if (event.altKey || event.key !== "F2" || !state.session.listening) return;
    event.preventDefault();
    if (!event.repeat) $("answer-current").click();
  });
  $("manual-question").addEventListener("keydown", (event) => { if ((event.ctrlKey || event.metaKey) && event.key === "Enter") { event.preventDefault(); $("generate-answer").click(); } });
  $("stop-answer").addEventListener("click", () => busy($("stop-answer"), async () => { await post("/api/answer/stop"); generatingId = null; pendingGeneration = false; await refreshState(); setText("live-status-message", "已停止生成，声音监听可独立继续。"); }));
  $("answer-select").addEventListener("change", (event) => {
    selectedAnswerId = event.target.value; renderAnswer(); $("answer-content").scrollTop = 0;
    if (overlayOpened) post("/api/overlay/select", { id: selectedAnswerId }).catch((error) => {
      setText("overlay-status", error.message);
      $("overlay-status").className = "overlay-status field-help error-text";
      $("overlay-status").setAttribute("role", "alert");
    });
  });
  $$(".overlay-open").forEach((button) => {
    button.addEventListener("click", () => busy(button, openOverlay));
  });
  $("copy-answer").addEventListener("click", () => busy($("copy-answer"), async () => { const answer = currentAnswer(); if (answer?.text) { await navigator.clipboard.writeText(answer.text); toast("回答已复制。"); } }));
  $("feedback-useful").addEventListener("click", () => busy($("feedback-useful"), () => feedback("useful")));
  $("feedback-improve").addEventListener("click", () => { feedbackAnswerId = selectedAnswerId; $("feedback-note").value = currentAnswer()?.feedback?.note || ""; $("feedback-dialog").showModal(); });
  $("close-feedback").addEventListener("click", () => $("feedback-dialog").close());
  $("feedback-form").addEventListener("submit", (event) => { event.preventDefault(); busy(event.submitter, async () => { await feedback("improve", $("feedback-note").value.trim(), feedbackAnswerId); $("feedback-dialog").close(); }); });
  $("refresh-devices").addEventListener("click", () => busy($("refresh-devices"), loadDevices));
  $("open-voiceprint").addEventListener("click", openVoiceprint);
  $("voiceprint-device").addEventListener("change", renderVoiceprintDialog);
  $("record-voiceprint").addEventListener("click", () => recordVoiceprint());
  $("test-voiceprint-self").addEventListener("click", () => recordVoiceprint("self"));
  $("test-voiceprint-other").addEventListener("click", () => recordVoiceprint("other"));
  $("cancel-voiceprint").addEventListener("click", cancelVoiceprint);
  $("delete-voiceprint").addEventListener("click", deleteVoiceprint);
  $("close-voiceprint").addEventListener("click", () => $("voiceprint-dialog").close());
  $("voiceprint-dialog").addEventListener("close", () => {
    if (voiceprintRequest) cancelVoiceprint();
    clearInterval(voiceprintTimer);
    voiceprintTimer = null;
  });
  $("audio-device").addEventListener("change", () => busy($("refresh-devices"), async () => {
    const value = $("audio-device").value;
    renderAudio();
    if (value.startsWith("mic:")) return; // Explicitly selected for this page only.
    await post("/api/settings", { device_id: value === "" ? null : Number(value) });
    state.settings.device_id = value === "" ? null : Number(value);
  }));
  $("toggle-listening").addEventListener("click", () => busy($("toggle-listening"), async () => {
    setText("live-status-message", state.session.listening ? "正在停止监听…" : "正在连接所选音频设备，请稍候…");
    $("speaker-tracking").disabled = true;
    try {
      if (state.session.listening) await post("/api/audio/stop");
      else {
        await post("/api/audio/start", selectedAudio());
      }
      await refreshState();
    } catch (error) { setText("live-status-message", error.message); throw error; }
    finally { renderAudio(); }
  }));
  $("speaker-tracking").addEventListener("change", async (event) => {
    const value = event.target.checked;
    savingSpeakerTracking = true;
    $("toggle-listening").disabled = true;
    renderAudio();
    try {
      await post("/api/settings", { speaker_tracking: value });
      state.settings.speaker_tracking = value;
    } catch (error) {
      toast(error.message, "error");
    } finally {
      savingSpeakerTracking = false;
      $("toggle-listening").disabled = isClosing;
      renderAudio();
    }
  });
  $("auto-answer").addEventListener("change", async () => {
    const input = $("auto-answer"); const value = input.checked; input.disabled = true;
    try {
      const saved = await post("/api/settings", { auto_answer: value });
      state.settings.auto_answer = input.checked = saved.auto_answer;
      renderAudio();
    }
    catch (error) { input.checked = Boolean(state.settings.auto_answer); toast(error.message, "error"); }
    finally { input.disabled = false; }
  });
  $("warmup").addEventListener("click", () => busy($("warmup"), () => warmup()));
  $("settings-warmup").addEventListener("click", () => busy($("settings-warmup"), () => warmup(true)));
  $("chinese-asr-preset").addEventListener("click", () => busy($("chinese-asr-preset"), applyChinesePreset));
  $("settings-form").addEventListener("input", (event) => {
    setText("term-result", "");
    if (event.target.id === "term-sample") return;
    settingsDirty = true;
    setText("settings-save-status", "有未保存的修改");
  });
  $("preview-terms").addEventListener("click", () => busy($("preview-terms"), async () => {
    const text = $("term-sample").value.trim();
    if (!text) throw new Error("请先输入一句转写。");
    const result = await post("/api/settings/preview-terms", {
      text, asr_vocabulary: $("asr-vocabulary").value, asr_aliases: $("asr-aliases").value.trim(),
    });
    setText("term-result", result.text === text ? "没有匹配到纠错规则，保留原文。" : result.text);
  }));
  $("asr-provider").addEventListener("change", toggleAsrFields);
  $("qwen-quiet-ms").addEventListener("input", showQuietTime);
  $("asr-vocabulary").addEventListener("change", updateVocabularyHelp);
  $("sensevoice-preset").addEventListener("click", () => {
    $("cloud-asr-url").value = "https://api.siliconflow.cn/v1/audio/transcriptions";
    $("cloud-asr-model").value = "FunAudioLLM/SenseVoiceSmall";
    settingsDirty = true;
    setText("settings-save-status", "有未保存的修改");
    setText("cloud-preset-status", "已填入 SenseVoice 地址和模型，该服务会自动判断语种。请填写硅基流动的语音 API Key，再点击“保存设置”；费用以服务商为准。");
  });
  $("settings-form").addEventListener("submit", (event) => { event.preventDefault(); busy($("save-settings"), () => saveSettings()); });
  $("test-connection").addEventListener("click", () => busy($("test-connection"), async () => {
    setText("connection-test-result", "正在保存设置并测试连接……"); $("connection-test-result").className = "field-help";
    try { await saveSettings(true); const result = await post("/api/settings/test"); setText("connection-test-result", result.message || `连接成功${result.latency_ms != null ? ` · ${latency(result.latency_ms)}` : ""}`); $("connection-test-result").className = "field-help success-text"; toast("DeepSeek 连接测试成功。"); }
    catch (error) { setText("connection-test-result", error.message); $("connection-test-result").className = "field-help error-text"; throw error; }
  }));
  $("new-session").addEventListener("click", () => busy($("new-session"), async () => {
    if (generatingId || pendingGeneration) { toast("请先停止当前回答生成，再新建会话。", "warning"); return; }
    if ((state.session.answers.length || state.session.transcripts.length) && !window.confirm("新建会话并将当前记录归档？")) return;
    await post("/api/session/new"); await refreshState(); $("manual-question").value = ""; toast("新会话已就绪，原有记录可在会话记录中查看。");
  }));
  $("refresh-history").addEventListener("click", () => busy($("refresh-history"), loadHistory));
  $("export-history").addEventListener("click", exportArchive);
  $("shutdown-app").addEventListener("click", () => busy($("shutdown-app"), async () => {
    if ((profileDirty || settingsDirty) && !window.confirm("还有未保存的修改。退出应用并放弃这些修改吗？")) return;
    await post("/api/shutdown");
    isClosing = true; clearTimeout(reconnectTimer); socket?.close();
    state.session.listening = false; state.live_questions = null; generatingId = null; pendingGeneration = false;
    profileDirty = false; settingsDirty = false;
    renderAudio(); renderAnswer();
    $("connection-status").className = "connection-status disconnected";
    setText("connection-text", "应用已退出");
    setText("live-status-message", "声音监听和回答服务已停止，可关闭此窗口。下次请通过启动器重新打开。");
    setText("settings-save-status", "应用已退出，可以关闭此窗口");
    $$("main button, main input, main select, main textarea").forEach((input) => { input.disabled = true; });
    toast("应用已退出，声音监听和回答已停止。可以关闭此窗口。");
  }));
  const cards = createQuickCards({ $, el, setText, activeProfile, currentAnswer, post, toast });
  window.addEventListener("beforeunload", (event) => { if (profileDirty || settingsDirty || cards.unsaved()) { event.preventDefault(); event.returnValue = ""; } });
  window.addEventListener("pagehide", () => { isClosing = true; clearTimeout(reconnectTimer); socket?.close(); });
  navigate(location.hash.slice(1) || "live");
  fillSettings();
  refreshState().then(loadDevices).catch((error) => { toast(error.message, "error"); setText("live-status-message", error.message); });
  connectSocket();
})();
