(() => {
  "use strict";

  const SCHEMA = "xianyu-browser-probe/v1";
  const ACCS_HOST = "msgacs.m.taobao.com";
  const MAX_WS_CAPTURE_BYTES = 1000000;
  const MAX_HTTP_TEXT_CHARS = 300000;
  const TARGET_HTTP_HOSTS = new Set(["www.goofish.com", "mtop.taobao.com"]);
  const TARGET_HTTP_RE = /(idlemessage|message|order|item)/i;
  const ANALYTICS_HOST = "gm.mmstat.com";
  const ANALYTICS_NAME = "xianyu.pc_im.chat_msgcard_exp";

  function nowIso() {
    return new Date().toISOString();
  }

  function sanitizeUrlForLog(value) {
    try {
      const base = typeof window !== "undefined" && window.location ? window.location.href : "https://www.goofish.com/";
      const url = new URL(String(value), base);
      url.search = "";
      url.hash = "";
      return url.toString();
    } catch (_) {
      return String(value || "").replace(/([?&](?:token|cookie|authorization|session|credential)=)[^&\s]+/gi, "$1[REDACTED]");
    }
  }

  function pageUrlForLog() {
    return sanitizeUrlForLog(window.location.href);
  }

  function isTargetAccsUrl(value) {
    try {
      const base = typeof window !== "undefined" && window.location ? window.location.href : "https://www.goofish.com/";
      return new URL(String(value), base).hostname === ACCS_HOST;
    } catch (_) {
      return false;
    }
  }

  function endpointInfo(value) {
    let url;
    try {
      const base = typeof window !== "undefined" && window.location ? window.location.href : "https://www.goofish.com/";
      url = new URL(String(value), base);
    } catch (_) {
      return { allowed: false, analytics: false };
    }
    const apiName = url.searchParams.get("api") || "";
    const haystack = `${url.hostname} ${url.pathname} ${apiName}`;
    const analytics = url.hostname === ANALYTICS_HOST && url.pathname.includes(ANALYTICS_NAME);
    const hostAllowed = TARGET_HTTP_HOSTS.has(url.hostname) || (url.hostname.endsWith(".taobao.com") && url.hostname.includes("mtop"));
    return {
      allowed: hostAllowed && TARGET_HTTP_RE.test(haystack),
      analytics,
      apiName,
      endpoint: sanitizeUrlForLog(url.toString())
    };
  }

  function arrayBufferToBase64Bytes(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    const chunkSize = 0x8000;
    for (let index = 0; index < bytes.length; index += chunkSize) {
      binary += String.fromCharCode.apply(null, bytes.subarray(index, index + chunkSize));
    }
    return btoa(binary);
  }

  function postProbeEvent(event) {
    window.postMessage({
      __xianyuProbe: true,
      schema: SCHEMA,
      event
    }, window.location.origin);
  }

  function baseEvent(eventType) {
    return {
      schema: SCHEMA,
      event_type: eventType,
      timestamp: nowIso(),
      source: "MAIN_WORLD",
      page_url: pageUrlForLog()
    };
  }

  async function payloadFromMessageData(data) {
    if (typeof data === "string") {
      const byteLength = new TextEncoder().encode(data).length;
      if (byteLength > MAX_WS_CAPTURE_BYTES) {
        return { kind: "too_large", byte_length: byteLength };
      }
      return { kind: "text", text: data, byte_length: byteLength };
    }
    if (data instanceof ArrayBuffer) {
      if (data.byteLength > MAX_WS_CAPTURE_BYTES) {
        return { kind: "too_large", byte_length: data.byteLength };
      }
      return { kind: "arraybuffer", base64: arrayBufferToBase64Bytes(data), byte_length: data.byteLength };
    }
    if (ArrayBuffer.isView(data)) {
      const view = data;
      const sliced = view.buffer.slice(view.byteOffset, view.byteOffset + view.byteLength);
      if (view.byteLength > MAX_WS_CAPTURE_BYTES) {
        return { kind: "too_large", byte_length: view.byteLength };
      }
      return { kind: "arraybuffer", base64: arrayBufferToBase64Bytes(sliced), byte_length: view.byteLength };
    }
    if (typeof Blob !== "undefined" && data instanceof Blob) {
      if (data.size > MAX_WS_CAPTURE_BYTES) {
        return { kind: "too_large", byte_length: data.size };
      }
      const buffer = await data.arrayBuffer();
      return { kind: "blob", base64: arrayBufferToBase64Bytes(buffer), byte_length: data.size };
    }
    return { kind: "unsupported", byte_length: 0 };
  }

  function installWebSocketHook() {
    if (window.__xianyuReadOnlyWsHookInstalled) {
      return;
    }
    window.__xianyuReadOnlyWsHookInstalled = true;
    const NativeWebSocket = window.WebSocket;
    let observedCount = 0;

    function WrappedWebSocket(url, protocols) {
      const ws = protocols === undefined ? new NativeWebSocket(url) : new NativeWebSocket(url, protocols);
      const urlText = typeof url === "string" ? url : String(url && url.url ? url.url : url);
      const isAccs = isTargetAccsUrl(urlText);
      const wsId = `ws_${Date.now()}_${++observedCount}`;
      postProbeEvent({
        ...baseEvent("WS_OPEN"),
        ws_id: wsId,
        ws_url: sanitizeUrlForLog(urlText),
        is_accs: isAccs,
        observed_ws_count: observedCount
      });
      ws.addEventListener("message", (messageEvent) => {
        if (!isAccs) {
          return;
        }
        payloadFromMessageData(messageEvent.data).then((payload) => {
          postProbeEvent({
            ...baseEvent("WS_MESSAGE"),
            ws_id: wsId,
            ws_url: sanitizeUrlForLog(urlText),
            is_accs: true,
            direction: "incoming",
            payload
          });
        }).catch(() => {
          postProbeEvent({
            ...baseEvent("WS_MESSAGE"),
            ws_id: wsId,
            ws_url: sanitizeUrlForLog(urlText),
            is_accs: true,
            direction: "incoming",
            payload: { kind: "conversion_error", byte_length: 0 }
          });
        });
      });
      return ws;
    }

    WrappedWebSocket.prototype = NativeWebSocket.prototype;
    Object.setPrototypeOf(WrappedWebSocket, NativeWebSocket);
    for (const key of ["CONNECTING", "OPEN", "CLOSING", "CLOSED"]) {
      try {
        Object.defineProperty(WrappedWebSocket, key, {
          value: NativeWebSocket[key],
          enumerable: true,
          configurable: false,
          writable: false
        });
      } catch (_) {
        // Ignore non-configurable static constants.
      }
    }
    window.WebSocket = WrappedWebSocket;
  }

  function installFetchHook() {
    if (window.__xianyuReadOnlyFetchHookInstalled || typeof window.fetch !== "function") {
      return;
    }
    window.__xianyuReadOnlyFetchHookInstalled = true;
    const nativeFetch = window.fetch;
    window.fetch = function wrappedFetch(input, init) {
      const urlText = typeof input === "string" ? input : String(input && input.url ? input.url : input);
      return nativeFetch.apply(this, arguments).then((response) => {
        const info = endpointInfo(urlText);
        if (info.analytics) {
          postProbeEvent({
            ...baseEvent("ANALYTICS_BEACON"),
            endpoint: info.endpoint,
            beacon_name: ANALYTICS_NAME,
            method: init && init.method ? String(init.method) : "GET",
            status: response.status
          });
        }
        if (info.allowed) {
          response.clone().text().then((text) => {
            postProbeEvent({
              ...baseEvent("HTTP_RESPONSE"),
              endpoint: info.endpoint,
              api_name: info.apiName,
              method: init && init.method ? String(init.method) : "GET",
              status: response.status,
              response_text: text.slice(0, MAX_HTTP_TEXT_CHARS)
            });
          }).catch(() => {});
        }
        return response;
      });
    };
  }

  function installXhrHook() {
    if (window.__xianyuReadOnlyXhrHookInstalled || typeof window.XMLHttpRequest !== "function") {
      return;
    }
    window.__xianyuReadOnlyXhrHookInstalled = true;
    const nativeOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function wrappedOpen(method, url) {
      this.__xianyuProbeMethod = method ? String(method) : "GET";
      this.__xianyuProbeUrl = url ? String(url) : "";
      return nativeOpen.apply(this, arguments);
    };
    const nativeSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.send = function wrappedSend() {
      this.addEventListener("load", () => {
        const info = endpointInfo(this.__xianyuProbeUrl || "");
        if (info.analytics) {
          postProbeEvent({
            ...baseEvent("ANALYTICS_BEACON"),
            endpoint: info.endpoint,
            beacon_name: ANALYTICS_NAME,
            method: this.__xianyuProbeMethod || "GET",
            status: this.status
          });
        }
        if (!info.allowed || (this.responseType && this.responseType !== "text")) {
          return;
        }
        const text = typeof this.responseText === "string" ? this.responseText : "";
        postProbeEvent({
          ...baseEvent("HTTP_RESPONSE"),
          endpoint: info.endpoint,
          api_name: info.apiName,
          method: this.__xianyuProbeMethod || "GET",
          status: this.status,
          response_text: text.slice(0, MAX_HTTP_TEXT_CHARS)
        });
      });
      return nativeSend.apply(this, arguments);
    };
  }

  function install() {
    installWebSocketHook();
    installFetchHook();
    installXhrHook();
    const activeEvent = {
      ...baseEvent("PAGE_HOOK_ACTIVE"),
      read_only: true
    };
    postProbeEvent(activeEvent);
    setTimeout(() => postProbeEvent({ ...activeEvent, timestamp: nowIso() }), 250);
    setTimeout(() => postProbeEvent({ ...activeEvent, timestamp: nowIso() }), 1000);
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      sanitizeUrlForLog,
      isTargetAccsUrl,
      endpointInfo,
      arrayBufferToBase64Bytes
    };
  }

  if (typeof window !== "undefined" && window.location && window.location.hostname === "www.goofish.com") {
    install();
  }
})();
