const PAGE_NAVIGATION_TIMEOUT = 45_000;
const DOCUMENT_EVENT_TIMEOUT = 8_000;
const CERTIFICATE_TIMEOUT = 4_500;

export class CommandTimeout extends Error {
  constructor(method) {
    super(`DevTools ${method} timed out`);
    this.method = method;
  }
}

function documentUrl(url) {
  const parsed = new URL(url);
  parsed.hash = "";
  return parsed.href;
}

function networkError(document) {
  const failure = document?.failure;
  if (!failure?.canceled && failure?.errorText?.startsWith("net::ERR_") && failure.errorText !== "net::ERR_ABORTED") {
    return failure.errorText;
  }
  return undefined;
}

export async function navigateWithRedirects(socket, command, url) {
  const [{frameTree}] = await Promise.all([
    command("Page.getFrameTree"),
    command("Page.enable"),
    command("Network.enable"),
    command("Network.setCacheDisabled", {cacheDisabled: true}),
  ]);
  const frameId = frameTree.frame.id;
  const requested = documentUrl(url);
  const started = performance.now();
  const requests = new Map();
  const commits = new Map();
  let committedFrame;
  let documentChanged;

  function observe({data}) {
    const {method, params} = JSON.parse(data);
    if (!params) return;
    if (method === "Page.frameNavigated" && params.frame.id === frameId) {
      committedFrame = params.frame;
      commits.set(params.frame.loaderId, params.frame);
    } else if (method === "Network.requestWillBeSent" && params.type === "Document" &&
               (!params.frameId || params.frameId === frameId)) {
      const {loaderId, requestId, request, redirectResponse} = params;
      if (!redirectResponse && request.method === "GET" && documentUrl(request.url) === requested) {
        requests.set(requestId, {loaderId, mainFrame: params.frameId === frameId, url: request.url, redirects: []});
      } else if (redirectResponse && requests.get(requestId)?.loaderId === loaderId) {
        const document = requests.get(requestId);
        document.redirects.push({from: redirectResponse.url, to: request.url, status: redirectResponse.status});
        document.url = request.url;
      }
    } else if (params.type === "Document" && requests.has(params.requestId)) {
      const document = requests.get(params.requestId);
      if (method === "Network.responseReceived" && params.loaderId === document.loaderId) {
        const {url, status, securityState, securityDetails} = params.response;
        document.response = {url, status, securityState, securityDetails};
      } else if (method === "Network.loadingFailed") {
        document.failure = {errorText: params.errorText, canceled: Boolean(params.canceled)};
      }
    }
    documentChanged?.();
  }

  function waitForDocument(loaderId) {
    return new Promise(resolve => {
      const timeout = setTimeout(() => finish(documentForLoader(loaderId)), DOCUMENT_EVENT_TIMEOUT);
      function finish(document) {
        clearTimeout(timeout);
        documentChanged = undefined;
        resolve(document);
      }
      documentChanged = () => {
        const document = documentForLoader(loaderId);
        if (document?.failure || committedResponse(document)) finish(document);
      };
      documentChanged();
    });
  }

  function documentForLoader(loaderId) {
    const docs = [...requests.values()].filter(document => document.loaderId === loaderId);
    return docs.length === 1 ? docs[0] : undefined;
  }

  function committedResponse(document) {
    if (!document?.response || !document.loaderId || document.loaderId === frameTree.frame.loaderId ||
        committedFrame?.loaderId !== document.loaderId || committedFrame.unreachableUrl) return undefined;
    const finalUrl = documentUrl(document.response.url);
    if (documentUrl(document.url) === finalUrl && documentUrl(committedFrame.url) === finalUrl) return document.response;
    return undefined;
  }

  function progress() {
    return [...requests.values()].map(document => ({
      loaderId: document.loaderId,
      mainFrame: document.mainFrame,
      url: document.url,
      redirects: document.redirects,
      responseStatus: document.response?.status,
      committedUrl: commits.get(document.loaderId)?.url,
      failure: document.failure,
    }));
  }

  socket.addEventListener("message", observe);
  try {
    let navigation, document, navigationCommandTimedOut;
    try {
      navigation = await command("Page.navigate", {url, frameId}, PAGE_NAVIGATION_TIMEOUT);
    } catch (error) {
      if (!(error instanceof CommandTimeout) || error.method !== "Page.navigate") throw error;
      navigationCommandTimedOut = true;
      const candidates = [...requests.values()];
      const candidate = candidates.length === 1 ? candidates[0] : null;
      const observedError = candidate?.mainFrame && networkError(candidate);
      if (!committedResponse(candidate) && !observedError) {
        return {frameId, navigationCommandTimedOut, elapsedMs: Math.round(performance.now() - started),
                documentProgress: progress()};
      }
      document = candidate;
      navigation = {frameId, loaderId: document.loaderId};
      if (observedError) navigation.errorText = observedError;
    }

    if (navigation.frameId !== frameId) throw new Error("DevTools answered for a different frame");
    if (!document && navigation.loaderId) {
      document = documentForLoader(navigation.loaderId);
      if (!navigation.errorText && !navigation.isDownload && !document?.failure && !committedResponse(document)) {
        document = await waitForDocument(navigation.loaderId);
      }
    }
    const result = {...navigation, redirects: document?.redirects ?? [],
                    lastRequestUrl: document?.url, elapsedMs: Math.round(performance.now() - started),
                    navigationCommandTimedOut};
    result.errorText ||= networkError(document);
    if (result.errorText || navigation.isDownload) return result;

    const response = committedResponse(document);
    if (!response || document.failure) return {...result, documentProgress: progress()};
    const peer = new URL(response.url);
    let certificateEvidence = {};
    if (peer.protocol === "https:") {
      try {
        const {tableNames} = await command("Network.getCertificate", {origin: peer.origin}, CERTIFICATE_TIMEOUT);
        certificateEvidence = {certificates: tableNames};
      } catch (error) {
        certificateEvidence = {certificateError: error.message};
      }
    }
    if (committedResponse(document) !== response || document.failure) {
      return {...result, errorText: networkError(document), documentProgress: progress()};
    }
    return {...result, ...certificateEvidence, documentResponse: response};
  } finally {
    socket.removeEventListener("message", observe);
  }
}
