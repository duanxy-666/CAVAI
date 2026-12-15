const $ = (id) => document.getElementById(id);
let sessionId = null;
let currentFileId = null;
let uploading = false;
let busy = false;
let reportVersions = []; // immutable local Agent report references, newest last
let displayedReportId = null;
let resumeGoal = '';

function updateReviewButton() {
  const input = $("messageInput");
  $("sendBtn").disabled = busy || uploading || !currentFileId || !(input.value.trim() || resumeGoal);
  $("sendBtn").querySelector("span").textContent = busy ? "评测中" : (!input.value.trim() && resumeGoal ? "继续评测" : "发送");
  input.placeholder = resumeGoal ? "留空继续原任务，或输入新的评测问题"
    : reportVersions.length ? "接着追问、补充尺寸或要求复核…" : "描述要核查的尺寸、功能或装配条件";
}

function toast(message) {
  const el = $("toast");
  el.textContent = message;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2800);
}

function addMessage(role, text) {
  $("welcomeBlock")?.remove();
  const row = document.createElement("div");
  row.className = "message-row " + role;
  const avatar = document.createElement("div");
  avatar.className = "message-avatar";
  avatar.textContent = role === "user" ? "我" : "C";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = text;
  row.appendChild(avatar);
  row.appendChild(bubble);
  $("messages").appendChild(row);
  $("messages").scrollTop = $("messages").scrollHeight;
}


// All text comes from actual model output or local work records. DOM text
// nodes are used instead of injecting model-generated HTML.
function element(tag,cls,text) {
  const el=document.createElement(tag);
  if(cls) el.className=cls;
  if(text!==undefined) el.textContent=String(text);
  return el;
}
function appendMarkdownText(el,text) {
  // Minimal, safe Markdown formatting for headings, paragraphs, bullets and
  // emphasis; code/other syntax remains literal in the complete original.
  String(text||"").split(/\n/).forEach(line=>{
    if(!line.trim())return;
    const m=line.match(/^(#{1,4})\s+(.*)$/);
    const item=element(m?"h"+Math.min(5,m[1].length+2):"p","report-line");
    let content=m?m[2]:line.replace(/^[-*]\s+/,"• ");
    content.split(/(\*\*[^*]+\*\*)/).forEach(part=>{
      if(part.startsWith("**")&&part.endsWith("**")) item.append(element("strong","",part.slice(2,-2)));
      else item.append(document.createTextNode(part));
    });
    el.append(item);
  });
}
function addReviewResult(state,raw,reportId) {
  $("welcomeBlock")?.remove();
  const row=element("div","message-row assistant");
  row.append(element("div","message-avatar","C"));
  const box=element("div","bubble review-result");
  const completed=state.execution==="completed";
  const rows=Array.isArray(state.findings)?state.findings:[];
  const conflicts=rows.filter(x=>x.status==="contradicted" && (x.finding_kind||"necessary_condition")==="necessary_condition");
  const measured=rows.filter(x=>x.finding_kind==="observation"&&x.status==="supported");
  const other=rows.filter(x=>x.status!=="contradicted"&&!measured.includes(x));
  const header=element("div","review-result-header");
  header.append(element("strong","",completed?"工程评测结果":"阶段成果 · 本轮已结束"));
  const stateText=completed?(state.coverage?.review_status==="partial"?"部分验证":"已返回报告"):"未完成全部评测";
  header.append(element("span","review-state-label",stateText));
  box.append(header);
  box.append(element("p","review-result-meta",`${conflicts.length} 项条件矛盾 · ${state.evidence_count||0} 条本地证据`));
   if(state.review_context?.purpose){
     box.append(element("p","review-purpose","用途："+state.review_context.purpose));
     if(state.review_context.principle) box.append(element("p","review-result-meta",state.review_context.principle));
   }
  if(!completed && state.stop_reason)box.append(element("p","review-stop",state.stop_reason));
  const truncated=state.coverage?.truncated_readings||[];
  if(truncated.length)box.append(element("p","review-stop",`几何阅读正文截断 ${truncated.length} 包：${truncated.join("、")}。原始字段已送达，但阅读尚不完整。`));
  const statusLabels={contradicted:"条件不成立",supported:"条件支持",insufficient:"未验证",not_applicable:"不适用"};
  function card(f){
    const c=element("section","review-issue");
    const label=f.finding_kind==="observation"?"测量结论":f.finding_kind==="risk"?"工程风险":f.finding_kind==="optimization"?"优化建议":statusLabels[f.status]||f.status;
    c.append(element("span","review-issue-status",label));
    c.append(element("h4","review-issue-title",f.title||f.condition));
    if(f.location)c.append(element("p","review-location",`位置：${f.location}`));
    if(f.consequence)c.append(element("p","review-consequence",f.consequence));
    if(f.recommendation)c.append(element("p","review-recommendation",`建议：${f.recommendation}`));
    const d=element("details","review-evidence");
    d.append(element("summary","","完整条件与证据"));
    d.append(element("p","",f.condition||""));
    d.append(element("p","",f.basis==="user_requirement"?"依据：用户明确要求":"依据：用途假设下的条件"));
    d.append(element("p","",f.reasoning||""));
    d.append(element("p","",`证据：${(f.evidence_ids||[]).join("、")}`));
    c.append(d);return c;
  }
  for(const f of [...conflicts,...measured])box.append(card(f));
  if(other.length){
    const d=element("details","review-evidence");
    d.append(element("summary","",`其他 ${other.length} 项判断与未验证条件`));
    other.forEach(f=>d.append(card(f)));box.append(d);
  }
  if(raw && !reportId){
    const d=element("details","review-original");
    d.open=rows.length===0;
    d.append(element("summary","","查看运行说明"));
    const body=element("div","review-original-text");body.textContent=raw;d.append(body);box.append(d);
  }
  const actions = element("div","review-actions");
  if (reportId) {
    const report = element("button","primary-btn","查看完整工程报告");
    report.type = "button";
    report.addEventListener("click",() => viewReportVersion(reportId));
    actions.append(report);
  }
  if (state.stage_download_url) {
    const stage = element("a","review-download","下载阶段成果");
    stage.href = state.stage_download_url;
    actions.append(stage);
  }
  if (actions.childElementCount) box.append(actions);
  row.append(box);$("messages").append(row);$("messages").scrollTop=$("messages").scrollHeight;
}
async function localRead(url,timeout=4000) {
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),timeout);
  try {
    const response=await fetch(url,{cache:"no-store",signal:controller.signal});
    if(!response.ok)return null;
    return await response.json();
  } finally {clearTimeout(timer);}
}

// This panel shows observable Agent actions, not private/unavailable model thoughts.
function newTraceId() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
}

const traceLabels = {running:"执行中",ok:"完成",error:"失败",warning:"注意",stopped:"停止"};
let activeTrace = null;
let runningTrace = null;

function resetTrace() {
  activeTrace = null;
  $("traceRows").replaceChildren();
  $("traceSummary").hidden = true;
  $("traceUsage").hidden = true;
  $("exportTrace").hidden = true;
  $("followTrace").hidden = true;
  $("copyTrace").disabled = true;
  renderTraceDetail();
}

function showTrace(id, status, usage) {
  const state = {id, rows:new Map(), rev:0, selected:null, tab:"summary", follow:true, pending:null};
  activeTrace = state;
  $("traceRows").replaceChildren();
  $("traceSummary").hidden = true;
  $("traceUsage").hidden = true;
  $("followTrace").hidden = true;
  const link = $("exportTrace");
  link.href = "/api/traces/" + encodeURIComponent(id);
  link.download = "CAVAI-trace-" + id.slice(0, 8) + ".json";
  link.hidden = true;
  if (usage) renderTraceUsage(usage);
  renderTraceDetail();
  refreshTrace(state, status !== "running");
  return state;
}

function selectTraceRow(id, follow = false) {
  if (!activeTrace) return;
  activeTrace.selected = id;
  activeTrace.follow = follow;
  for (const entry of activeTrace.rows.values()) {
    entry.button.setAttribute("aria-pressed", String(entry.row.id === id));
  }
  $("followTrace").hidden = follow || activeTrace.rows.size < 2;
  renderTraceDetail();
}

function renderTraceDetail() {
  const state = activeTrace;
  const row = state?.rows.get(state.selected)?.row;
  const tab = state?.tab || "summary";
  $("traceTabs").querySelectorAll("[data-tab]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.tab === tab)));
  const panel = $("traceDetail");
  panel.replaceChildren();
  $("copyTrace").disabled = !row;
  if (!row) {
    panel.append(element("p","muted",state ? "等待执行记录…" : "发送问题后可查看每一步的输入、输出和耗时。"));
    return;
  }
  $("copyTrace").disabled = tab !== "summary" && row[tab] == null;
  if (tab !== "summary") {
    if (row[tab] != null) panel.append(element("pre","",JSON.stringify(row[tab],null,2)));
    else panel.append(element("p","muted",tab === "output" && row.status === "running" ? "正在等待返回…" : "此步骤没有记录该字段。"));
    return;
  }
  const time = Number.isFinite(row.ms) ? " · " + Math.round(row.ms) + " ms" : "";
  panel.append(element("h3","",row.title),element("p","muted",(traceLabels[row.status] || row.status) + time));
  if (row.note) panel.append(element("p",row.status === "error" ? "trace-error" : "",row.note));
  if (row.output && row.kind === "tool") {
    const ref = row.output.evidence_id || row.output.id;
    if (ref) panel.append(element("p","muted","记录编号 " + ref));
  }
  // Match entity IDs only from tool arguments/returns and only against the same CAD source.
  const source = [...state.rows.values()].find(({row}) => row.kind === "agent" && row.output?.source_sha256)?.row.output.source_sha256;
  const faces = row.kind === "tool" ? faceIds([row.input,row.output]) : [];
  if (source && faces.length && currentFileId) {
    const locate = element("button","secondary-btn","定位关联面");
    locate.type = "button";
    locate.addEventListener("click",() => locateFaces(currentFileId,faces,source));
    panel.append(locate);
  }
}

async function refreshTrace(state, final = false) {
  if (state !== activeTrace) return;
  if (state.pending) {
    if (!final) return;
    await state.pending;
    if (state !== activeTrace) return;
  }
  state.pending = (async () => {
    try {
      const result = await localRead("/api/traces/" + encodeURIComponent(state.id) + "?after=" + state.rev);
      if (!result || state !== activeTrace) return;
      if (result.missing && final && !state.rows.size) {
        $("traceDetail").replaceChildren(element("p","muted","此轮没有保存的调用明细。"));
        return;
      }
      state.rev = result.rev || state.rev;
      const updated = new Set();
      for (const row of result.rows || []) {
        updated.add(row.id);
        let entry = state.rows.get(row.id);
        if (!entry) {
          const button = element("button","trace-entry");
          const item = element("li","");
          button.type = "button";
          button.setAttribute("aria-pressed","false");
          button.addEventListener("click",() => selectTraceRow(row.id));
          item.append(button);
          $("traceRows").append(item);
          entry = {button};
          state.rows.set(row.id,entry);
        }
        entry.row = row;
        entry.button.dataset.status = row.status;
        entry.button.title = row.title + " · " + (traceLabels[row.status] || row.status);
        entry.button.replaceChildren(element("span","trace-dot"),element("span","trace-label",row.title));
      }
      if (!state.rows.size) return;
      $("exportTrace").hidden = false;
      if ((state.follow || state.selected === null) && updated.size) {
        const lastId = Math.max(...state.rows.keys());
        selectTraceRow(lastId,true);
        $("traceRows").scrollTop = $("traceRows").scrollHeight;
      } else if (updated.has(state.selected)) renderTraceDetail();
    } catch (_) {
      if (final && state === activeTrace && !state.rows.size)
        $("traceDetail").replaceChildren(element("p","trace-error","无法读取调用明细。"));
    }
  })();
  try { await state.pending; }
  finally { state.pending = null; }
}

function renderTraceUsage(u) {
  if (!u) return;
  const label = $("traceUsage");
  label.hidden = false;
  label.textContent = `API ${u.calls || 0} 次 · 输入 ${fmtNum(u.prompt_tokens || 0)} / 输出 ${fmtNum(u.completion_tokens || 0)} Token · 缓存 ${fmtNum(u.cached_input_tokens || 0)}`;
}

function renderProgress(snapshot, trace) {
  refreshTrace(trace);
  renderTraceUsage(snapshot.usage);
  const label = $("traceSummary");
  const pending = snapshot.pending_request;
  const latest = snapshot.events?.at(-1);
  label.hidden = !pending && !latest;
  label.textContent = pending
    ? `等待第 ${pending.round} 次 API 响应 · ${pending.elapsed_seconds} 秒`
    : latest?.label || "";
  $("stopBtn").disabled = Boolean(snapshot.done || snapshot.stop_requested);
}

function setRunState(status) {
  const labels = {idle:"待评测",running:"评测中",completed:"已完成",partial:"部分完成",
                  incomplete:"未完成",failed:"失败",unknown:"状态待确认"};
  $("runState").dataset.status = status;
  $("runState").textContent = labels[status] || labels.unknown;
}

$("traceTabs").addEventListener("click", event => {
  const tab = event.target.closest("[data-tab]");
  if (tab && activeTrace) {
    activeTrace.tab = tab.dataset.tab;
    renderTraceDetail();
  }
});
$("followTrace").addEventListener("click",() => {
  if (activeTrace?.rows.size) selectTraceRow(Math.max(...activeTrace.rows.keys()),true);
});
$("copyTrace").addEventListener("click",async () => {
  const row = activeTrace?.rows.get(activeTrace.selected)?.row;
  if (!row) return;
  const tab = activeTrace.tab;
  try {
    await navigator.clipboard.writeText(JSON.stringify(tab === "summary" ? row : row[tab],null,2));
    toast("已复制");
  } catch (_) { toast("未能写入剪贴板，可以选中详情文字手动复制。"); }
});
$("stopBtn").addEventListener("click",async () => {
  if (!runningTrace) return;
  $("stopBtn").disabled = true;
  try {
    const response = await fetch("/api/runs/" + encodeURIComponent(runningTrace) + "/stop",{method:"POST"});
    if (!response.ok) throw Error("本轮尚未就绪或已结束");
    $("stopBtn").textContent = "正在停止";
  } catch (error) {
    $("stopBtn").disabled = false;
    toast(error.message);
  }
});

function faceIds(value) {
  return [...new Set(JSON.stringify(value).match(/\bF\d{6}\b/g) || [])];
}

let meshViewer = null;
let loadedMesh = null;
let previewGeneration = 0;
let previewPending = null;

function getMeshViewer() {
  if (meshViewer) return meshViewer;
  if (typeof PartViewer !== "function") return null;
  try {
    meshViewer = new PartViewer($("meshCanvas"),$("meshSelection"));
    meshViewer.onselect = ids => {
      $("isolateMesh").disabled = !ids.length;
      $("isolateMesh").setAttribute("aria-pressed","false");
      $("isolateMesh").textContent = "隔离选中面";
    };
    return meshViewer;
  } catch (_) {
    return null;
  }
}

function resetPreview(message = "上传模型后在这里查看三维几何") {
  previewGeneration++;
  previewPending = null;
  loadedMesh = null;
  meshViewer?.load({faces:[]});
  $("meshSelection").textContent = "";
  $("meshStatus").hidden = false;
  $("meshStatus").textContent = message;
  $("resetMesh").disabled = true;
  $("topMesh").disabled = true;
  $("meshUnits").hidden = true;
  $("autoViewLink").hidden = true;
  $("geometryJsonLink").hidden = true;
}

function loadPreview(fileId) {
  resetPreview("正在生成本地三维预览…");
  const viewer = getMeshViewer();
  if (!viewer) {
    $("meshStatus").textContent = "三维预览组件加载失败。可刷新页面后重试，也可继续评测。";
    return;
  }
  const generation = previewGeneration;
  previewPending = (async () => {
    try {
      const route = "/api/models/" + encodeURIComponent(fileId);
      const response = await fetch(route + "/mesh",{cache:"no-store"});
      const mesh = await response.json();
      if (generation !== previewGeneration || fileId !== currentFileId) return;
      if (!response.ok) throw Error(mesh.detail || "三维预览不可用");
      loadedMesh = {fileId, sha:mesh.sha, faces:new Set(mesh.faces.map(f => f.id))};
      viewer.load(mesh);
      $("meshStatus").hidden = true;
      $("meshUnits").hidden = false;
      $("resetMesh").disabled = false;
      $("topMesh").disabled = false;
      $("geometryJsonLink").href = route + "/geometry";
      $("geometryJsonLink").hidden = false;
      $("autoViewLink").href = route + "/preview";
      $("autoViewLink").hidden = !mesh.preview_available;
    } catch (error) {
      if (generation === previewGeneration) $("meshStatus").textContent = error.message;
    } finally {
      if (generation === previewGeneration) previewPending = null;
    }
  })();
  return previewPending;
}

async function locateFaces(fileId,faces,expectedSha) {
  if (!fileId || fileId !== currentFileId) return toast("请从历史中打开该证据对应的模型。");
  if (!loadedMesh) await (previewPending || loadPreview(fileId));
  if (!loadedMesh || loadedMesh.fileId !== fileId) return toast("当前没有可定位的三维预览。");
  if (loadedMesh.sha !== expectedSha) return toast("模型来源与证据不一致，无法定位原面编号。");
  const selected = faces.filter(id => loadedMesh.faces.has(id));
  if (!selected.length) return toast("当前模型未找到对应面。");
  $("reportReaderModal").classList.add("hidden");
  meshViewer.select(selected);
  $("meshTitle").scrollIntoView({block:"nearest"});
}

$("resetMesh").addEventListener("click",() => meshViewer?.reset());
$("topMesh").addEventListener("click",() => meshViewer?.reset(true));
$("isolateMesh").addEventListener("click",() => {
  if (!meshViewer) return;
  meshViewer.isolated = !meshViewer.isolated;
  $("isolateMesh").setAttribute("aria-pressed",String(meshViewer.isolated));
  $("isolateMesh").textContent = meshViewer.isolated ? "显示全部面" : "隔离选中面";
  meshViewer.draw();
});

function setBusy(value) {
  busy = value;
  $("fileInput").disabled = value || uploading;
  $("viewInput").disabled = value || uploading;
  $("newChatBtn").disabled = value || uploading;
  $("removeFile").disabled = value || uploading;
  $("stopBtn").hidden = !value;
  $("stopBtn").disabled = true;
  if (value) $("stopBtn").textContent = "停止";
  updateReviewButton();
}

function showModel(name, status) {
  $("uploadedName").textContent = name || "未上传模型";
  $("uploadedName").title = name || "";
  $("modelState").textContent = status || "STEP · STL · CATIA · ZIP";
  $("removeFile").hidden = !currentFileId;
}

function resetConversation() {
  sessionId = null;
  reportVersions = [];
  resumeGoal = "";
  displayedReportId = null;
  $("messageInput").value = "";
  $("messages").replaceChildren(createWelcome());
  setRunState("idle");
  resetTrace();
  renderVersionButtons();
  updateReviewButton();
}

$("fileInput").addEventListener("change",async event => {
  const file = event.target.files[0];
  if (!file || busy || uploading) return;
  const priorStatus = $("modelState").textContent;
  uploading = true;
  setBusy(false);
  $("modelState").textContent = "正在上传 " + file.name;
  const form = new FormData();
  form.append("file",file);
  try {
    const response = await fetch("/api/upload",{method:"POST",body:form});
    const data = await response.json();
    if (!response.ok) throw Error(data.detail || "上传失败");
    currentFileId = data.file_id;
    showModel(data.filename,(data.model_type || "CAD") + " · 已上传");
    resetConversation();
    loadPreview(currentFileId);
    $("messageInput").focus();
  } catch (error) {
    $("modelState").textContent = priorStatus;
    toast(error.message);
  } finally {
    uploading = false;
    $("fileInput").value = "";
    setBusy(false);
  }
});

$("removeFile").addEventListener("click",() => {
  currentFileId = null;
  showModel();
  resetPreview();
  resetConversation();
});
$("newChatBtn").addEventListener("click",() => {
  resetConversation();
  $("messageInput").focus();
});

async function sendMessage() {
  if (busy || uploading) return;
  if (!currentFileId) return toast("请先上传要评测的 CAD 模型。");
  const input = $("messageInput");
  const draft = input.value.trim();
  const message = draft || resumeGoal;
  if (!message) return;
  const mode = sessionId && reportVersions.length && !resumeGoal ? "continue" : "review";
  addMessage("user",message);
  input.value = "";
  setBusy(true);
  setRunState("running");

  const traceId = newTraceId();
  const trace = showTrace(traceId,"running");
  if (previewPending) {
    $("traceSummary").textContent = "正在等待本地几何预览完成";
    $("traceSummary").hidden = false;
    await previewPending;
  }
  runningTrace = traceId;
  let polling = false;
  let closed = false;
  let outcome = "unknown";
  let resolveTerminal;
  const terminal = new Promise(resolve => {resolveTerminal = resolve;});
  const controller = new AbortController();
  async function readProgress() {
    if (polling || closed) return;
    polling = true;
    try {
      const snapshot = await localRead("/api/runs/" + traceId + "/events");
      if (closed || !snapshot) return;
      renderProgress(snapshot,trace);
      if (snapshot.done) {
        const data = await localRead("/api/runs/" + traceId + "/result");
        if (!closed && data) resolveTerminal({ok:true,data});
      }
    } catch (_) {} finally { polling = false; }
  }
  const timer = setInterval(readProgress,650);
  try {
    const post = fetch("/api/chat",{
      method:"POST",headers:{"Content-Type":"application/json"},signal:controller.signal,
      body:JSON.stringify({session_id:sessionId,file_id:currentFileId,mode,message,trace_id:traceId})
    }).then(async response => ({ok:response.ok,data:await response.json()}));
    const {ok,data} = await Promise.race([post,terminal]);
    if (!ok) throw Error(data.detail || "请求失败");
    outcome = data.usage?.status || "completed";
    sessionId = data.session_id;
    resumeGoal = data.resume_goal || "";
    if (Array.isArray(data.report_versions)) reportVersions = data.report_versions;
    if (data.report_id) displayedReportId = data.report_id;
    renderVersionButtons();
    if (["cavai-harness-work-1","cavai-harness-work-2"].includes(data.review_result?.schema))
      addReviewResult(data.review_result,data.reply,data.report_id);
    else addMessage("assistant",data.reply);
    if (data.inspection && data.inspection.status !== "ok")
      $("modelState").textContent = data.inspection.error || "模型解析失败";
    renderTraceUsage(data.usage);
    if (data.history_save_error) toast(data.history_save_error);
  } catch (error) {
    addMessage("assistant","本次请求未完成。"+error.message);
    if (draft) input.value = draft;
  } finally {
    closed = true;
    clearInterval(timer);
    controller.abort();
    runningTrace = null;
    $("traceSummary").hidden = true;
    setRunState(outcome);
    await refreshTrace(trace,true);
    setBusy(false);
    input.focus();
  }
}

$("viewInput").addEventListener("change",async event => {
  $("moreMenu").open = false;
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = "";
  if (!currentFileId) return toast("请先上传 CAD 模型，再补充视图。");
  const form = new FormData();
  form.append("file",file);
  try {
    const response = await fetch("/api/models/" + encodeURIComponent(currentFileId) + "/view",{method:"POST",body:form});
    const info = await response.json();
    if (!response.ok) throw Error(info.detail || "视图上传失败");
    toast(info.vision_usable ? "视图已保存，将用于本次模型的视觉评测。" : "视图已保存，当前 API 使用文本几何证据。");
  } catch (error) { toast(error.message); }
});

$("composer").addEventListener("submit",event => {
  event.preventDefault();
  sendMessage();
});
$("messageInput").addEventListener("keydown",event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    sendMessage();
  }
});
$("messageInput").addEventListener("input",updateReviewButton);

function appendReportField(parent,label,value){
  if(!value)return;
  const row=element("div","report-field");
  row.append(element("strong","",label),element("p","",value));
  parent.append(row);
}
function renderReadableDocument(host,doc,report){
  host.replaceChildren();
  const head=element("section","report-hero");
  head.append(element("p","report-eyebrow","CAVAI / 工程评测"));
  head.append(element("h3","",doc.headline||"工程评测结果"));
  head.append(element("p","report-meta",`${doc.filename||""} · ${doc.created_at_beijing||""}`));
  const metrics=element("div","report-metrics");
  for(const [key,label] of [["contradicted","条件不满足"],["insufficient","未验证"],["supported","有证据支持"],["not_applicable","不适用"]]){
    const m=element("div","report-metric");
    m.append(element("strong","",doc.counts?.[key]??0),element("small","",label));metrics.append(m);
  }
  head.append(element("p","",doc.summary||""),metrics);host.append(head);
  for(const warning of doc.warnings||[])host.append(element("p","report-warning",warning));
  const purpose=element("section","report-section");
  purpose.append(element("h3","","用途与工作原理"));
  appendReportField(purpose,"用途",`${doc.purpose||"未登记"}（${doc.purpose_basis||"用途未确认"}）`);
  appendReportField(purpose,"工作原理",doc.principle);
  appendReportField(purpose,"适用假设",doc.assumptions);
  appendReportField(purpose,"未验证范围",doc.limitations);
  host.append(purpose);
  const evidence=new Map((doc.evidence||[]).map(e=>[e.id,e]));
  const dimensions=doc.dimension_counts||[];
  if(dimensions.length)host.append(element("p","report-meta","已登记判断涉及："+dimensions.map(d=>`${d.label} ${d.registered} 项`).join("；")+"。未列维度不表示已通过。"));
  const groups=[["contradicted","已判定不满足的必要条件"],["risk","工程风险"],["insufficient","待验证条件"],["supported","已有证据支持的条件"],["optimization","优化建议"],["not_applicable","不适用条件"],["observation","测量结论"]];
  for(const [status,title] of groups){
    const rows=(doc.issues||[]).filter(f=>(f.group_key||f.status)===status);
    if(!rows.length)continue;
    host.append(element("h3","report-section-title",`${title} · ${rows.length} 项`));
    for(const f of rows){
      const c=element("article","report-issue-card "+status);
      c.append(element("p","report-eyebrow",`${String(f.number||(doc.issues.indexOf(f)+1)).padStart(2,"0")} · ${f.dimension_label||""} · ${f.status_label||""} · ${f.basis_label||""} · ${f.severity_label||""}`));
      c.append(element("h4","",f.title||f.condition));
      appendReportField(c,"位置",f.location||"未定位");
      appendReportField(c,(f.finding_kind||"necessary_condition")==="necessary_condition"?"必要条件":"评测事项",f.condition);
      appendReportField(c,"判断依据",f.reasoning);
      appendReportField(c,"功能影响",f.consequence);
      appendReportField(c,"修改或复核建议",f.recommendation);
      const details=element("details","review-evidence");
      details.append(element("summary","","查看原始证据与测量参数"));
      const summaries=element("ul","report-measurements");
      for(const id of f.evidence_ids||[]){
        const e=evidence.get(id);
        if(e?.summary)summaries.append(element("li","",e.summary+" ["+id+"]"));
        details.append(element("b","report-evidence-id",id));
        if(e){
          details.append(element("p","report-meta",e.tool+" · "+e.source));
          details.append(element("pre","report-evidence-code",e.arguments));
          details.append(element("pre","report-evidence-code",e.preview));
          if(e.truncated||e.arguments_truncated)details.append(element("small","","节选；完整值见证据 JSON。"));
        }
      }
      if(summaries.childElementCount)c.append(summaries);
      const locations = (f.evidence_ids || []).flatMap(id => {
        const fact = report.report_evidence?.[id];
        if (fact?.source !== "local_geometry") return [];
        return faceIds([fact.arguments,fact.data]);
      });
      if (locations.length && report.requirement_ledger?.source_sha256 && report.model_file_id) {
        const locate = element("button", "secondary-btn", "定位证据面");
        locate.type = "button";
        locate.addEventListener("click", () => locateFaces(report.model_file_id, locations,
          report.requirement_ledger.source_sha256));
        c.append(locate);
      }
      c.append(details);host.append(c);
    }
  }
  const end=element("section","report-section");
  end.append(element("h3","","验证范围"),element("p","",doc.notice||""));
  const coverage=doc.coverage||{};
  end.append(element("p","report-meta",coverage.mode==="on_demand" ? "实际核查范围见各项测量与证据。" : `窗口有响应 ${coverage.received||0}/${coverage.total||0}；自然完成 ${coverage.read||0}/${coverage.total||0}。`));
  const appendix=element("details","review-evidence");
  appendix.append(element("summary","","附录：模型来源与专业方法"));
  appendix.append(element("p","report-meta","阶段成果来源："+(doc.contributing_models||[doc.model_id||"未记录"]).join("、")+"；不代表独立交叉验证。"));
  for(const skill of doc.skills||[]){
    const d=element("details","review-evidence");
    d.append(element("summary","",skill.name));
    d.append(element("p","",skill.source||"来源未记录"));
    d.append(element("p","",skill.commit||"上游提交未锁定"));
    d.append(element("p","",skill.limitations||""));appendix.append(d);
  }
  end.append(appendix);host.append(end);
}
function openReportReader(report) {
  const modal = $("reportReaderModal");
  const item = reportVersions.find(x=>x.report_id===report.report_id);
  $("reportReaderTitle").textContent = item ? "评测报告 V"+item.version : "评测报告";
  const host=$("reportReaderBody");
  if(report.report_document){
    renderReadableDocument(host,report.report_document,report);
    if(report.model_file_id){
      const figure=element("figure","report-cad-preview");
      const img=element("img","");
      img.alt="本地真实CAD视图";img.src="/api/models/"+encodeURIComponent(report.model_file_id)+"/preview";
      img.onerror=()=>figure.remove();
      figure.append(img,element("figcaption","report-meta","本地CAD视图（未自动标注问题位置）"));
      const purpose=host.querySelector(".report-section");
      if(purpose)purpose.after(figure);
    }
  }
  else{host.replaceChildren();appendMarkdownText(host,report.markdown_report||report.summary||"");}
  const base="/api/reports/"+encodeURIComponent(report.report_id)+"/download";
  $("reportReaderDownload").href=base+(report.report_document?"/html":"/markdown");
  $("reportReaderDownload").textContent=report.report_document?"下载 HTML 报告":"下载 Markdown 报告";
  $("reportReaderMarkdown").href=base+"/markdown";
  $("reportReaderJson").href=base;
  $("reportReaderOriginal").href=base+"/original";
  $("reportReaderOriginal").classList.toggle("hidden",!report.model_markdown_original);
  modal.classList.remove("hidden");
  $("closeReportReader").focus();
}
$("closeReportReader").addEventListener("click",()=> $("reportReaderModal").classList.add("hidden"));
$("reportReaderModal").addEventListener("click",e=> {
  if (e.target === $("reportReaderModal")) $("reportReaderModal").classList.add("hidden");
});
document.addEventListener("keydown",e=> {
  if (e.key==="Escape") $("reportReaderModal").classList.add("hidden");
});

// Historical reports never trigger API requests. Switching reports is a local GET.
function renderVersionButtons() {
  const list = $("reportVersionButtons");
  list.replaceChildren();
  $("reportVersions").classList.toggle("hidden",!reportVersions.length);
  for (const item of reportVersions) {
    const button = element("button","version-pill","V"+item.version);
    button.type = "button";
    button.classList.toggle("selected",displayedReportId === item.report_id);
    button.title = "查看第 "+item.version+"版评测报告";
    button.addEventListener("click",() => viewReportVersion(item.report_id));
    list.append(button);
  }
}

async function viewReportVersion(reportId) {
  if (!reportId) return;
  try {
    const response = await fetch("/api/reports/"+encodeURIComponent(reportId),{cache:"no-store"});
    const report = await response.json();
    if (!response.ok) throw Error(report.detail || "报告不存在");
    displayedReportId = reportId;
    renderVersionButtons();
    openReportReader(report);
  } catch (error) { toast(error.message); }
}

async function restoreWorkspace(id) {
  if (busy || uploading) return;
  try {
    const response = await fetch("/api/history/"+encodeURIComponent(id),{cache:"no-store"});
    const state = await response.json();
    if (!response.ok) throw Error(state.detail || "历史记录不存在");
    resetConversation();
    sessionId = state.session_id;
    currentFileId = state.model_available ? state.file_id : null;
    if (currentFileId) {
      showModel(state.filename,"已从本地历史恢复");
      loadPreview(currentFileId);
    } else {
      showModel(state.filename,"原模型文件缺失");
      resetPreview("原模型文件缺失，可继续查看已保存的报告。");
    }
    reportVersions = Array.isArray(state.reports) ? state.reports : [];
    resumeGoal = state.engineering_state?.stop_reason ? (state.engineering_state.review_goal || "") : "";
    displayedReportId = state.current_report_id || null;
    let latest = null;
    for (const item of state.messages || []) {
      if (item.role === "user") addMessage("user",item.content);
      if (item.role !== "assistant") continue;
      if (item.review_result) addReviewResult(item.review_result,item.content,item.report_id);
      else addMessage("assistant",item.content);
      if (item.trace_id) {
        latest = item;
        const traceButton = element("button","plain history-trace","查看这轮调用");
        traceButton.type = "button";
        traceButton.addEventListener("click",() => {
          showTrace(item.trace_id,item.status,item.usage);
          $("traceTabs").scrollIntoView({block:"nearest"});
        });
        $("messages").append(traceButton);
      }
    }
    if (latest) {
      showTrace(latest.trace_id,latest.status,latest.usage);
      setRunState(latest.status);
    }
    renderVersionButtons();
    updateReviewButton();
    $("historyModal").classList.add("hidden");
    $("messages").scrollTop = $("messages").scrollHeight;
  } catch (error) { toast("恢复历史失败。"+error.message); }
}

async function openHistoryModal() {
  if (busy) { toast("请先完成当前评测"); return; }
  $("historyModal").classList.remove("hidden");
  const list = $("historyList");
  list.textContent = "正在读取本地评测记录……";
  try {
    const response = await fetch("/api/history?limit=100", {cache: "no-store"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "读取历史失败");
    list.replaceChildren();
    if (!data.items?.length) {
      list.textContent = "尚无评测记录。上传模型并完成首次评测后，这里会自动保存。";
      return;
    }
    data.items.forEach(item => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "history-entry";
      const title = document.createElement("b");
      title.textContent = item.filename || item.title || "CAD 模型";
      const meta = document.createElement("small");
      meta.textContent = "报告 " + item.report_count + " 版 · " +
        fmtBeijing(item.updated_at).slice(0, 16) +
        (item.model_available ? " · 模型可用" : " · 模型文件缺失");
      button.append(title, meta);
      button.addEventListener("click", () => restoreWorkspace(item.session_id));
      list.appendChild(button);
    });
  } catch (error) { list.textContent = "历史读取失败：" + error.message; }
}
$("historyBtn").addEventListener("click", openHistoryModal);
$("refreshHistory").addEventListener("click", openHistoryModal);
$("closeHistory").addEventListener("click", () => $("historyModal").classList.add("hidden"));
$("historyModal").addEventListener("click", event => {
  if (event.target === $("historyModal")) $("historyModal").classList.add("hidden");
});

function createWelcome() {
  const box = element("div","welcome-block");
  box.id = "welcomeBlock";
  box.append(element("h3","",currentFileId ? "想核查什么？" : "上传模型后直接提问"),
    element("p","",currentFileId ? "例如：这个零件的两处孔能否装入外径 22 mm 的轴承？" :
      "可以问模型的用途、孔径、配合间距，或指定装配条件。"));
  return box;
}

resetConversation();
function fmtBeijing(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "-";
  return new Intl.DateTimeFormat("sv-SE", {timeZone:"Asia/Shanghai", year:"numeric",
    month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit",
    hourCycle:"h23"}).format(date);
}
function fmtNum(value) { return typeof value === "number" ? value.toLocaleString("zh-CN") : "未知"; }
function fmtCost(value) { return typeof value === "number" ? "￥" + value.toFixed(5) : "未知"; }
async function showUsageModal() {
  $("usageModal").classList.remove("hidden");
  const overview = $("usageOverview");
  const listing = $("usageLogTable");
  overview.textContent = "正在读取本地日志……";
  try {
    const response = await fetch("/api/usage/summary?limit=140");
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "读取失败");
    const s = data.all_time;
    overview.textContent = `完成 ${s.completed_requests} · 失败 ${s.failed_requests} · 发送前拦截 ${s.blocked_before_send} · 待确认 ${s.pending_or_interrupted} · 输入 ${fmtNum(s.prompt_tokens_reported)} · 输出 ${fmtNum(s.completion_tokens_reported)} · 缓存命中输入 ${fmtNum(s.cached_input_tokens_reported || 0)} · 未命中输入 ${fmtNum(s.uncached_input_tokens_reported || 0)} · 本地几何复用 ${s.local_geometry_cache_hits || 0} 次 · 使用量/实际扣费无法确认的请求 ${s.unknown_cost_requests}`;
    listing.innerHTML = "";
    const table = document.createElement("table");
    table.className = "ledger-table";
    const header = document.createElement("tr");
    ["北京时间 (UTC+8)", "事件", "请求 ID", "Input / Output / Cache", "费用状态", "结果 / 说明"].forEach(text => {
      const cell = document.createElement("th"); cell.textContent = text; header.appendChild(cell);
    });
    table.appendChild(header);
    const tracked = new Set(["api_request_started", "api_request_completed", "api_request_failed", "budget_blocked", "local_tool_executed", "compatibility_switch", "local_review_blocked", "turn_started", "turn_finished", "agent_ready", "model_output_truncated", "geometry_partition_partial"]);
    (data.events || []).filter(ev => tracked.has(ev.event)).forEach(ev => {
      const tr = document.createElement("tr");
      const values = [
        fmtBeijing(ev.time_beijing || ev.time_utc),
        ({api_request_started:"请求已发送", api_request_completed:"请求完成", api_request_failed:"请求失败", budget_blocked:"预算拦截", local_tool_executed:"本地工具", compatibility_switch:"兼容切换",local_review_blocked:"本地停止（未发请求）",turn_started:"评测开始",turn_finished:"评测结束",agent_ready:"SDK已就绪",model_output_truncated:"模型输出截断",geometry_partition_partial:"分包阅读部分完成"})[ev.event] || ev.event,
        `${ev.mode || ""} ${ev.request_id || ev.turn_id || ""}`,
        ev.event === "api_request_completed" ? `${fmtNum(ev.prompt_tokens)} / ${fmtNum(ev.completion_tokens)} / ${fmtNum(ev.cached_input_tokens)}` : (ev.estimated_input_tokens ? `预计输入 ${ev.estimated_input_tokens}` : "—"),
        ev.event === "api_request_completed" ? "以官方账单为准" : "—",
        ev.error || ev.reason || ev.stop_reason || ev.message || (ev.tool ? `${ev.tool} · ${ev.ok ? "成功" : "失败"}` : ev.billing_status || ev.finish_reason || "—")
      ];
      values.forEach(value => { const td = document.createElement("td"); td.textContent = String(value); tr.appendChild(td); });
      table.appendChild(tr);
    });
    listing.appendChild(table);
  } catch (error) { overview.textContent = "读取失败：" + error.message; }
}
$("usageBtn").addEventListener("click", () => {$("moreMenu").open=false; showUsageModal();});
$("closeUsage").addEventListener("click", () => $("usageModal").classList.add("hidden"));
$("refreshUsage").addEventListener("click", showUsageModal);
$("usageModal").addEventListener("click", event => { if (event.target === $("usageModal")) $("usageModal").classList.add("hidden"); });


async function changeCapability(kind,payload){
  const r=await fetch("/api/capabilities/"+kind,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
  const data=await r.json();
  if(!r.ok)throw new Error(data.detail||"操作失败");
  return data;
}
async function loadCapabilities(){
  const list=$("capabilityList"),experiences=$("experienceList");
  list.replaceChildren(element("p","report-meta","读取本地能力库…"));experiences.replaceChildren();
  try{
    const response=await fetch("/api/capabilities",{cache:"no-store"});
    const data=await response.json();
    if(!response.ok)throw new Error(data.detail||"读取失败");
    const c=data.counts||{};
    $("capabilitySummary").textContent=`预装 ${c.bundled||0} · 缓存 ${c.cached||0} · 停用 ${c.disabled||0} · 经验 ${c.candidate_experiences||0} · 联网发现 ${data.online_enabled?"开启":"关闭"}`;
    list.replaceChildren();
    for(const s of data.skills||[]){
      const card=element("article","capability-card");
      const h=element("div","capability-card-head");
      h.append(element("strong","",s.name),element("small","",s.disabled?"已停用":s.origin==="bundled"?"预装文档":"联网缓存文档"));
      card.append(h,element("p","report-meta",s.description||""));
      const details=element("details","review-evidence");
      details.append(element("summary","","来源、版本与使用边界"),element("p","",s.source||"未登记来源"),
        element("p","",s.commit||"上游提交未锁定"),element("p","","许可证："+(s.license||"未知")),
        element("p","",s.limitations||"文档参考，未经专业效能验证，外部脚本禁用"));
      card.append(details);
      const button=element("button","secondary-btn",s.disabled?"启用":"停用");
      button.type="button";button.addEventListener("click",async()=>{
        button.disabled=true;
        try{await changeCapability("skill",{identifier:s.id,action:s.disabled?"enable":"disable",reason:"用户本地操作"});await loadCapabilities();}
        catch(err){toast(err.message);button.disabled=false;}
      });
      card.append(button);list.append(card);
    }
    if(!(data.experiences||[]).length)experiences.append(element("p","report-meta","尚未积累候选经验。Agent 仅在存在实际可复用方法与证据时登记。"));
    for(const x of data.experiences||[]){
      const card=element("article","capability-card");
      const status={candidate:"待复核",reviewed_advisory:"已审核方法参考",rejected:"已淘汰"}[x.status]||x.status;
      card.append(element("h4","",x.title),element("p","report-meta",`${status} · ${x.case_count||0} 个不同几何来源 · 不执行Rule`));
      appendReportField(card,"方法",x.method);
      appendReportField(card,"适用前提",x.applicability);
      appendReportField(card,"反例与限制",x.counterexamples);
      const detail=element("details","review-evidence");
      detail.append(element("summary","","实际案例及证据引用"));
      for(const ca of Object.values(x.cases||{})){
        const d=element("div","report-section");d.append(element("small","",`源 ${ca.source_sha256}`));
        for(const f of ca.findings||[]){
          d.append(element("p","",f.finding?.title||""),element("p","report-meta",(f.finding?.evidence_ids||[]).join("、")));
          d.append(element("p","",f.finding?.reasoning||""));
        }
        detail.append(d);
      }
      card.append(detail);
      if(x.review?.reason)appendReportField(card,"上次审核",x.review.reason);
      const input=element("textarea","settings-input");input.placeholder="填写实际复核理由（不是模型自动确认）";input.rows=2;
      const actions=element("div","capability-actions");
      for(const [action,label] of [["approve","审核为方法参考"],["reject","淘汰"],["reset","恢复待审核"]]){
        const b=element("button","secondary-btn",label);b.type="button";
        if(action==="approve"&&(x.case_count||0)<2)b.disabled=true;
        b.addEventListener("click",async()=>{
          if(!input.value.trim()){toast("请填写审核理由");return;}
          b.disabled=true;
          try{await changeCapability("experience",{identifier:x.id,action,reason:input.value.trim()});await loadCapabilities();}
          catch(err){toast(err.message);b.disabled=false;}
        });actions.append(b);
      }
      card.append(input,actions);experiences.append(card);
    }
  }catch(err){list.replaceChildren(element("p","report-warning","读取失败："+err.message))}
}
$("capabilityBtn").addEventListener("click",()=>{$("moreMenu").open=false;$("capabilityModal").classList.remove("hidden");loadCapabilities()});
$("refreshCapability").addEventListener("click",loadCapabilities);
$("closeCapability").addEventListener("click",()=>$("capabilityModal").classList.add("hidden"));
$("capabilityModal").addEventListener("click",e=>{if(e.target===$("capabilityModal"))$("capabilityModal").classList.add("hidden")});
