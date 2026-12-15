// API configuration loads independently of the CAD workspace and viewer.
(() => {
  const $ = id => document.getElementById(id);
  const fmtNum = value => typeof value === "number" ? value.toLocaleString("zh-CN") : "未知";

  function toggleLimits() {
    const enabled = $("limitsEnabled").checked;
    $("limitsFields").classList.toggle("hidden", !enabled);
    $("limitHint").textContent = enabled
      ? "已开启：超过设定的预估上限，就在发送前停止。"
      : "关闭用户总预算；保留连续无进展收尾和单轮调查上限。";
  }
  $("limitsEnabled").addEventListener("change", toggleLimits);

  async function loadSettings() {
    try {
      const response = await fetch("/api/settings",{cache:"no-store"});
      if (!response.ok) throw Error("HTTP "+response.status);
      const data = await response.json();
      $("apiBaseUrl").value = data.base_url || "";
      $("apiModel").value = data.model || "";
      $("apiFormat").value = data.api_format || "chat";
      $("modelProfile").value = data.model_profile || "";
      $("modelCapacitySettings").open=!!(data.model && !data.effective_context_tokens);
      $("limitsEnabled").checked = data.limits_enabled === true;
      $("visionMode").value = data.vision_mode || "auto";
      $("skillOnline").checked = data.skill_online === true;
      $("contextWindowTokens").value = data.context_window_tokens || 0;
      $("maxOutputTokens").value = data.max_output_tokens || 0;
      $("outputCapacityHint").textContent = data.effective_max_output_tokens ?
        `规划容量 ${fmtNum(data.effective_context_tokens)} / 输出 ${fmtNum(data.effective_max_output_tokens)} Token；以线路实际能力为准。` :
        "尚无容量档案；评测前将查询公开目录。未知别名请填写实际上下文和输出容量。";
      $("maxRequests").value = data.max_requests ?? 8;
      $("maxTurnTokens").value = data.max_turn_est_tokens ?? 90000;
      toggleLimits();
      $("apiKey").value = "";
      $("apiKey").placeholder = data.api_key_configured
        ? "密钥已保存；留空不更换" : "填写服务商 API Key";
      $("settingsNote").textContent = data.configured
        ? "API 已配置：" + (data.api_key_masked || "密钥已保存")
        : "未配置 API。填写供应商信息后保存。";
      $("saveApiBtn").disabled = false;
      $("testApiBtn").disabled = false;
      loadModelCatalog(false);
    } catch (error) {
      $("settingsNote").textContent = "读取设置失败：" + error.message;
    }
  }

  async function loadModelCatalog(refresh=false) {
    const button=$("refreshModelCatalog");
    button.disabled=true;
    try {
      const q=new URLSearchParams({refresh:String(refresh),base_url:$("apiBaseUrl").value.trim(),model:$("apiModel").value.trim()});
      const resp=await fetch("/api/model-catalog?"+q,{cache:"no-store"});
      if(!resp.ok)throw new Error("目录读取失败");
      const data=await resp.json();
      const list=$("modelProfileOptions");
      list.replaceChildren();
      for(const p of data.profiles||[]){
        const o=document.createElement("option");
        o.value=p.profile;o.label=`${fmtNum(p.context)} / ${fmtNum(p.output)} Token`;list.append(o);
      }
      const selected=$("modelProfile").value.trim();
      const profile=selected?(data.profiles||[]).find(p=>p.profile===selected):data.matched;
      $("modelProfileHint").textContent=data.warning||(profile?
        `档案：${profile.profile} · 上下文 ${fmtNum(profile.context)}，最大输出 ${fmtNum(profile.output)}；实际线路以服务商为准。`:
        "未匹配档案时，选择实际模型档案，或手动填写下方两项。");
    } catch(e){$("modelProfileHint").textContent="目录暂不可用，请手动填写容量。";}
    finally{button.disabled=false;}
  }
  $("refreshModelCatalog").addEventListener("click",()=>loadModelCatalog(true));
  $("modelProfile").addEventListener("change",()=>loadModelCatalog(false));
  for(const id of ["apiBaseUrl","apiModel"]){
    $(id).addEventListener("change",()=>{
      // Do not silently inherit one model's capacity when switching model or provider.
      $("modelProfile").value="";
      $("contextWindowTokens").value=0;$("maxOutputTokens").value=0;
      $("outputCapacityHint").textContent="已切换模型或线路，请核对档案或手动填写实际容量。";
      $("modelCapacitySettings").open=true;
      loadModelCatalog(false);
    });
  }

  const embedded = window.parent !== window;
  if (embedded) {
    document.body.classList.add("settings-embedded");
    window.addEventListener("keydown",event => {
      if (event.key === "Escape") window.parent.postMessage("cavai.settings.close",location.origin);
    });
  }
  $("settingsNote").textContent = "正在读取本地 API 设置…";
  loadSettings();

  function settingsPayload() {
    return {
      base_url: $("apiBaseUrl").value.trim(),
      api_key: $("apiKey").value.trim(),
      model: $("apiModel").value.trim(),
      api_format: $("apiFormat").value,
      model_profile: $("modelProfile").value.trim(),
      limits_enabled: $("limitsEnabled").checked,
      vision_mode: $("visionMode").value,
      skill_online: $("skillOnline").checked,
      context_window_tokens: Number($("contextWindowTokens").value || 0),
      max_output_tokens: Number($("maxOutputTokens").value || 0),
      max_requests: Number($("maxRequests").value),
      max_turn_est_tokens: Number($("maxTurnTokens").value)
    };
  }

  $("testApiBtn").addEventListener("click", async () => {
    if (!window.confirm("闭环测试最多发起两次付费 API 请求，不上传 CAD。继续？")) return;
    const button=$("testApiBtn");button.disabled=true;
    $("settingsNote").textContent="正在验证最小工具闭环……";
    try {
      const r=await fetch("/api/settings/test",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({...settingsPayload(),test_mode:"tools"})});
      const data=await r.json();
      $("settingsNote").textContent=r.ok ? data.message : (data.detail || "API 测试失败");
      $("settingsNote").style.color=r.ok && data.ok ? "#21845b" : "#b54e45";
    } catch(e) { $("settingsNote").textContent="API 测试失败："+e.message; }
    finally {button.disabled=false;}
  });

  $("saveApiBtn").addEventListener("click", async () => {
    const payload = settingsPayload();
    $("settingsNote").textContent = "正在保存……";
    $("saveApiBtn").disabled = true;
    try {
      const response = await fetch("/api/settings", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload)
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "保存失败");
      $("apiKey").value = "";
      $("settingsNote").textContent = "✓ API设置已保存在本机。可以开始上传模型并评测。";
      $("settingsNote").style.color = "#21845b";
      if (embedded) window.parent.postMessage("cavai.settings.saved",location.origin);
      await loadSettings();
      $("settingsNote").textContent = "API 设置已保存。";
    } catch (error) {
      $("settingsNote").textContent = "保存失败：" + error.message;
      $("settingsNote").style.color = "#b54e45";
    } finally {
      $("saveApiBtn").disabled = false;
    }
  });
})();
