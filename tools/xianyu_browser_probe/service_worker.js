const DEFAULT_CONFIG = {
  port: 8765,
  receiverKey: "",
  captureEnabled: true
};

const DEFAULT_STATS = {
  pageHookActive: false,
  observedWebSockets: 0,
  accsFound: false,
  capturedEvents: 0,
  lastEventTime: "",
  receiverConnected: false,
  lastReceiverError: ""
};

async function getState() {
  const stored = await chrome.storage.local.get(["config", "stats"]);
  return {
    config: { ...DEFAULT_CONFIG, ...(stored.config || {}) },
    stats: { ...DEFAULT_STATS, ...(stored.stats || {}) }
  };
}

async function setStats(patch) {
  const { stats } = await getState();
  const next = { ...stats, ...patch };
  await chrome.storage.local.set({ stats: next });
  return next;
}

async function setConfig(patch) {
  const { config } = await getState();
  const next = { ...config, ...patch };
  await chrome.storage.local.set({ config: next });
  return next;
}

function localUrl(config, path) {
  return `http://127.0.0.1:${Number(config.port) || 8765}${path}`;
}

async function sendToReceiver(event) {
  const { config } = await getState();
  if (!config.captureEnabled || !config.receiverKey) {
    await setStats({ receiverConnected: false, lastReceiverError: config.receiverKey ? "capture_disabled" : "receiver_key_missing" });
    return;
  }
  try {
    const response = await fetch(localUrl(config, "/event"), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Xianyu-Probe-Key": config.receiverKey
      },
      body: JSON.stringify(event)
    });
    if (!response.ok) {
      throw new Error(`HTTP_${response.status}`);
    }
    await setStats({ receiverConnected: true, lastReceiverError: "" });
  } catch (error) {
    await setStats({ receiverConnected: false, lastReceiverError: String(error && error.message ? error.message : error) });
  }
}

async function pingReceiver() {
  const { config } = await getState();
  if (!config.receiverKey) {
    return setStats({ receiverConnected: false, lastReceiverError: "receiver_key_missing" });
  }
  try {
    const response = await fetch(localUrl(config, "/health"), {
      method: "GET",
      headers: { "X-Xianyu-Probe-Key": config.receiverKey }
    });
    if (!response.ok) {
      throw new Error(`HTTP_${response.status}`);
    }
    return setStats({ receiverConnected: true, lastReceiverError: "" });
  } catch (error) {
    return setStats({ receiverConnected: false, lastReceiverError: String(error && error.message ? error.message : error) });
  }
}

async function handlePageEvent(event) {
  const patch = {
    lastEventTime: event.timestamp || new Date().toISOString()
  };
  if (event.event_type === "PAGE_HOOK_ACTIVE") {
    patch.pageHookActive = true;
  }
  if (event.event_type === "WS_OPEN") {
    patch.observedWebSockets = Number(event.observed_ws_count || 0);
    if (event.is_accs) {
      patch.accsFound = true;
    }
  }
  if (event.event_type === "WS_MESSAGE" || event.event_type === "HTTP_RESPONSE" || event.event_type === "ANALYTICS_BEACON") {
    const { stats } = await getState();
    patch.capturedEvents = Number(stats.capturedEvents || 0) + 1;
    if (event.is_accs) {
      patch.accsFound = true;
    }
  }
  await setStats(patch);
  await sendToReceiver(event);
}

chrome.runtime.onInstalled.addListener(async () => {
  await chrome.storage.local.set({ config: DEFAULT_CONFIG, stats: DEFAULT_STATS });
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  (async () => {
    if (message && message.type === "XIAN_YU_PAGE_EVENT") {
      await handlePageEvent(message.event);
      sendResponse({ ok: true });
      return;
    }
    if (message && message.type === "GET_STATUS") {
      const stats = await pingReceiver();
      const { config } = await getState();
      sendResponse({ ok: true, config, stats });
      return;
    }
    if (message && message.type === "SET_CONFIG") {
      const config = await setConfig(message.patch || {});
      const stats = await pingReceiver();
      sendResponse({ ok: true, config, stats });
      return;
    }
    if (message && message.type === "RESET_STATS") {
      await chrome.storage.local.set({ stats: DEFAULT_STATS });
      sendResponse({ ok: true, stats: DEFAULT_STATS });
      return;
    }
    sendResponse({ ok: false, error: "unknown_message" });
  })();
  return true;
});
