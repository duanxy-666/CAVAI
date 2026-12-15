// The link also opens the settings page when the workspace or modal script is unavailable.
(() => {
  const link = document.getElementById("settingsBtn");
  const dialog = document.getElementById("settingsDialog");
  const frame = document.getElementById("settingsFrame");
  const status = document.getElementById("apiStatus");

  async function refreshStatus() {
    try {
      const result = await fetch("/api/health", {cache:"no-store"});
      if (!result.ok) throw Error("health");
      const data = await result.json();
      status.textContent = data.llm_configured ? "模型 API 已配置" : "尚未配置模型 API";
    } catch (_) {
      status.textContent = "服务连接异常";
    }
  }

  link.addEventListener("click",event => {
    if (event.button !== 0 || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey ||
        typeof dialog.showModal !== "function") return;
    try {
      if (!dialog.open) dialog.showModal();
    } catch (_) {
      return;
    }
    event.preventDefault();
    frame.src = link.href;
  });
  dialog.addEventListener("close",() => {
    if (dialog.open) return;
    frame.removeAttribute("src");
    link.focus({preventScroll:true});
    refreshStatus();
  });
  window.addEventListener("message",event => {
    if (event.origin !== location.origin || event.source !== frame.contentWindow || !dialog.open) return;
    if (event.data === "cavai.settings.close") dialog.close();
    if (event.data === "cavai.settings.saved") refreshStatus();
  });
  window.addEventListener("focus",refreshStatus);
  refreshStatus();
})();
