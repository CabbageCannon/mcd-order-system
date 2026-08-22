(() => {
  "use strict";

  const SCHEMA = "xianyu-browser-probe/v1";

  window.addEventListener("message", (message) => {
    if (message.source !== window || message.origin !== window.location.origin) {
      return;
    }
    const data = message.data;
    if (!data || data.__xianyuProbe !== true || data.schema !== SCHEMA || !data.event) {
      return;
    }
    chrome.runtime.sendMessage({
      type: "XIAN_YU_PAGE_EVENT",
      event: data.event
    }).catch(() => {});
  });

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message && message.type === "XIAN_YU_BRIDGE_PING") {
      sendResponse({ ok: true, page_url: window.location.origin + window.location.pathname });
    }
    return true;
  });
})();
