"use strict";

function createQuickCards({ $, el, setText, activeProfile, currentAnswer, post, toast }) {
  const edit = $("card-dialog"), importer = $("cards-import-dialog");
  const fields = ["question", "aliases", "answer", "cue", "source"];
  const capacity = 300;
  const normalize = (value) => value.toLowerCase().replace(/\s+/g, "").replace(/[?？。!！]+$/, "");
  let deck = [], selected = -1, owner = null, dirty = false, saving = false;
  let draft = null, upload = null, trial = 0;

  function clearTrial() {
    trial++;
    $("cards-results").replaceChildren();
    $("cards-run").disabled = false;
  }
  function sync() {
    const profile = activeProfile();
    const changed = owner !== profile?.id;
    if (changed || JSON.stringify(deck) !== JSON.stringify(profile?.quick_cards || [])) {
      clearTrial();
      owner = profile?.id;
      deck = profile?.quick_cards || [];
      if (changed) {
        selected = -1;
        $("cards-filter").value = $("cards-query").value = "";
      }
      render();
    }
    setText("cards-profile", profile?.name || "正在加载");
    $("cards-legacy").hidden = !/【速答[｜|]/.test(profile?.materials || "");
    for (const id of ["cards-new", "cards-import", "cards-sample"]) $(id).disabled = !owner || saving;
  }
  function render() {
    const list = $("cards-list");
    const filter = normalize($("cards-filter").value);
    const shown = deck.map((_, i) => i).filter(i =>
      !filter || fields.some(key => normalize(deck[i][key] || "").includes(filter)));
    if (!shown.includes(selected)) selected = shown[0] ?? -1;
    setText("cards-count", filter ? `${shown.length} / ${deck.length} 张` : `${deck.length} 张`);
    list.replaceChildren();
    if (!shown.length) list.append(el("p", "history-empty", deck.length ? "没有找到符合条件的速答卡" : "还没有速答卡，可新建或导入 TXT。"));
    for (const i of shown) {
      const card = deck[i];
      const item = el("button", "cards-entry");
      item.type = "button";
      item.setAttribute("aria-pressed", String(selected === i));
      item.append(el("strong", "", card.question), el("span", "", card.cue || card.answer));
      item.onclick = () => {
        list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
        item.setAttribute("aria-pressed", "true");
        selected = i;
        showCard();
      };
      list.append(item);
    }
    showCard();
  }
  function showCard() {
    const card = deck[selected];
    $("cards-empty").hidden = deck.length > 0;
    $("cards-article").hidden = !card;
    $("cards-article").parentElement.hidden = !card && deck.length > 0;
    if (!card) return;
    setText("cards-question", card.question);
    const aliases = (card.aliases || "").split(/\r?\n/).filter(Boolean);
    $("cards-variants").replaceChildren(...aliases.map(alias => el("span", "", alias)));
    setText("cards-cue", card.cue || "小窗将从完整回答中自动提取提词。");
    setText("cards-answer", card.answer);
    setText("cards-source", card.source ? "资料来源 · " + card.source : "");
    $("cards-source").hidden = !card.source;
  }
  function snapshot() {
    return { owner, deck };
  }
  function fresh(snapshot) {
    return snapshot.owner && snapshot.owner === activeProfile()?.id && snapshot.deck === deck;
  }
  async function save(snapshot, cards, index) {
    if (!fresh(snapshot)) throw new Error("资料或速答库已有变化，请重新打开后再保存。");
    if (cards.length > capacity) throw new Error("每份档案最多保存 300 张速答卡。");
    if (saving) throw new Error("正在保存，请稍候。");
    saving = true;
    try {
      const result = await post("/api/quick-cards", { profile_id: snapshot.owner, cards });
      if (activeProfile()?.id === snapshot.owner) {
        deck = activeProfile().quick_cards = result.cards;
        selected = index;
        $("cards-filter").value = "";
        clearTrial();
        render();
        const item = $("cards-list").querySelector('[aria-pressed="true"]');
        if (item) $("cards-list").scrollTop = item.offsetTop;
      }
      toast("速答库已保存到本机。");
    } finally {
      saving = false;
      sync();
    }
  }
  function openEditor(card = {}, index = -1) {
    if (!owner || saving) return;
    draft = { ...snapshot(), index };
    dirty = index < 0 && Boolean(card.question);
    setText("card-title", index < 0 ? "新建速答卡" : "编辑速答卡");
    setText("card-target", "保存至 " + activeProfile().name + " · 请核对回答中的经历和数字。");
    setText("card-error", "");
    for (const key of fields) {
      const input = $("card-" + key);
      const value = card[key] || "";
      input.value = key === "question" ? value.replace(/[\r\n]+/g, " ") : value;
    }
    edit.showModal();
    $("card-question").focus();
  }
  function dismissEditor() {
    if (!saving && (!dirty || window.confirm("放弃尚未保存的速答卡修改？"))) edit.close();
  }
  $("card-close").onclick = $("card-cancel").onclick = dismissEditor;
  edit.oncancel = event => { event.preventDefault(); dismissEditor(); };
  $("card-form").oninput = () => { dirty = true; setText("card-error", ""); };
  $("card-form").onsubmit = async event => {
    event.preventDefault();
    if (saving) return;
    const card = { ...draft.deck[draft.index] };
    try {
      for (const key of fields) {
        const input = $("card-" + key);
        card[key] = input.value.trim();
        if (input.required && !card[key]) throw new Error("请填写标准问题和完整回答。");
        if (card[key].length > input.maxLength) throw new Error(input.labels[0].textContent + "最多 " + input.maxLength + " 个字符，请精简后保存。");
      }
      if (draft.deck.some((c, i) => i !== draft.index && normalize(c.question) === normalize(card.question))) {
        throw new Error("已有相同的标准问题，请编辑原卡或修改问题。");
      }
      const cards = draft.deck.slice();
      const index = draft.index < 0 ? cards.length : draft.index;
      cards[index] = card;
      for (const control of $("card-form").elements) control.disabled = true;
      await save(draft, cards, index);
      edit.close();
    } catch (error) { setText("card-error", error.message); }
    finally { for (const control of $("card-form").elements) control.disabled = false; }
  };
  $("cards-new").onclick = () => openEditor();
  $("cards-edit").onclick = () => openEditor(deck[selected], selected);
  $("cards-sample").onclick = () => openEditor({
    question: "如何计算扭矩衰减？", aliases: "扭矩下降了百分之几？\n力矩衰减怎么算？",
    answer: "我会在相同工况下复测。初始扭矩减去复测扭矩，再除以初始扭矩，就是衰减率。比如从 10 降到 9.5 牛米，衰减率是 5%。",
    cue: "同工况复测 → 差值除以初始值\n示例：10 降至 9.5 牛米，衰减 5%", source: "假设算例"
  });
  $("card-from-answer").onclick = () => {
    const answer = currentAnswer();
    if (answer?.text && answer.status === "done") openEditor({ question: answer.question, answer: answer.text, cue: answer.cue, source: "本场面试 · 回答建议" });
  };
  $("cards-delete").onclick = async () => {
    if (saving || !deck[selected] || !window.confirm("确定从当前档案删除这张速答卡？\n" + deck[selected].question)) return;
    try { await save(snapshot(), deck.filter((_, index) => index !== selected), Math.min(selected, deck.length - 2)); }
    catch (error) { toast(error.message, "error"); }
  };
  $("cards-filter").oninput = render;
  $("cards-query").oninput = clearTrial;
  $("cards-test").onsubmit = async event => {
    event.preventDefault();
    const question = $("cards-query").value.trim();
    if (!owner || !question) return;
    clearTrial();
    const request = trial;
    const results = $("cards-results");
    $("cards-run").disabled = true;
    try {
      const { matches } = await post("/api/quick-cards/preview", { profile_id: owner, question });
      if (request !== trial) return;
      for (const match of matches) {
        const row = el("div", "cards-match");
        row.append(el("strong", "", match.question));
        if (match.card) {
          row.append(el("span", "", "命中 · " + match.card.question), el("p", "", match.card.answer));
        } else row.append(el("span", "cards-miss", "未命中，正式提问时可由 DeepSeek 回答。"));
        results.append(row);
      }
      if (!matches.length) results.append(el("p", "", "未识别到完整问题，请补充问法。"));
    } catch (error) { if (request === trial) setText("cards-results", error.message); }
    finally { if (request === trial) $("cards-run").disabled = false; }
  };

  function importStatus(message, error = false) {
    $("cards-import-status").classList.toggle("error-text", error);
    setText("cards-import-status", message);
  }
  function resetImport() {
    upload = null;
    $("cards-import-list").replaceChildren();
    $("cards-import-save").disabled = true;
    importStatus("");
  }
  $("cards-import").onclick = () => {
    resetImport();
    $("cards-file").value = "";
    setText("cards-import-target", "保存至 " + activeProfile().name + " · 导入前可预览，不会覆盖已有卡片。");
    importer.showModal();
  };
  $("cards-import-close").onclick = $("cards-import-cancel").onclick = () => { if (!saving) importer.close(); };
  importer.oncancel = event => { if (saving) event.preventDefault(); };
  importer.onclose = resetImport;
  $("cards-file").onchange = async event => {
    resetImport();
    const file = event.target.files[0];
    if (!file) return;
    const batch = upload = snapshot();
    try {
      if (file.size > 1024 * 1024 || !/\.txt$/i.test(file.name)) throw new Error("请选择不超过 1 MB 的 TXT 文件。");
      importStatus("正在解析…");
      let text;
      try { text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer()); }
      catch { throw new Error("文件无法读取，请另存为 UTF-8 编码的 TXT 后重试。"); }
      if (!text.trim() || text.length > 1000000) throw new Error("请检查文件内容，导入文本不可为空或超过 100 万字符。");
      if (batch !== upload) return;
      const { cards } = await post("/api/quick-cards/import", { text });
      if (batch !== upload) return;
      const questions = new Set(batch.deck.map(card => normalize(card.question)));
      batch.cards = cards.filter(card => {
        const key = normalize(card.question);
        if (questions.has(key)) return false;
        questions.add(key);
        return true;
      });
      const skipped = cards.length - batch.cards.length;
      if (batch.deck.length + batch.cards.length > capacity) throw new Error("导入后会超过 300 张，请精简文件后重试。");
      importStatus(`可导入 ${batch.cards.length} 张` + (skipped ? `，跳过重复问题 ${skipped} 张，保留原回答。` : "。"));
      for (const card of batch.cards) {
        const row = el("details");
        row.append(el("summary", "", card.question), el("p", "", card.answer));
        $("cards-import-list").append(row);
      }
      $("cards-import-save").disabled = !batch.cards.length;
    } catch (error) { if (batch === upload) importStatus(error.message, true); }
  };
  $("cards-import-save").onclick = async () => {
    if (saving || !upload?.cards?.length) return;
    $("cards-file").disabled = $("cards-import-save").disabled = true;
    try {
      await save(upload, upload.deck.concat(upload.cards), upload.deck.length);
      importer.close();
    } catch (error) { importStatus(error.message, true); }
    finally { $("cards-file").disabled = $("cards-import-save").disabled = false; }
  };
  return { sync, unsaved: () => saving || (edit.open && dirty) };
}
