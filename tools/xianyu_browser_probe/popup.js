const receiverEl = document.getElementById("receiver");
const hookEl = document.getElementById("hook");
const wsCountEl = document.getElementById("wsCount");
const accsEl = document.getElementById("accs");
const eventsEl = document.getElementById("events");
const lastTimeEl = document.getElementById("lastTime");
const portEl = document.getElementById("port");
const keyEl = document.getElementById("receiverKey");
const captureEl = document.getElementById("capture");
const errorEl = document.getElementById("error");

function setStatus(el, ok, yesText, noText) {
  el.textContent = ok ? yesText : noText;
  el.classList.toggle("ok", Boolean(ok));
  el.classList.toggle("bad", !ok);
}

function formatTime(value) {
  if (!value) {
    return "-";
  }
  try {
    return new Date(value).toLocaleTimeString();
  } catch (_) {
    return "-";
  }
}

async function send(message) {
  return chrome.runtime.sendMessage(message);
}

async function render() {
  const response = await send({ type: "GET_STATUS" });
  if (!response || !response.ok) {
    errorEl.textContent = "无法读取扩展状态";
    return;
  }
  const { config, stats } = response;
  portEl.value = config.port || 8765;
  keyEl.value = config.receiverKey || "";
  captureEl.checked = Boolean(config.captureEnabled);
  setStatus(receiverEl, stats.receiverConnected, "CONNECTED", "DISCONNECTED");
  setStatus(hookEl, stats.pageHookActive, "ACTIVE", "INACTIVE");
  wsCountEl.textContent = String(stats.observedWebSockets || 0);
  setStatus(accsEl, stats.accsFound, "FOUND", "NOT FOUND");
  eventsEl.textContent = String(stats.capturedEvents || 0);
  lastTimeEl.textContent = formatTime(stats.lastEventTime);
  errorEl.textContent = stats.lastReceiverError ? `状态：${stats.lastReceiverError}` : "";
}

document.getElementById("save").addEventListener("click", async () => {
  const port = Number(portEl.value || 8765);
  await send({
    type: "SET_CONFIG",
    patch: {
      port,
      receiverKey: keyEl.value.trim(),
      captureEnabled: captureEl.checked
    }
  });
  await render();
});

document.getElementById("reset").addEventListener("click", async () => {
  await send({ type: "RESET_STATS" });
  await render();
});

render();
setInterval(render, 3000);
