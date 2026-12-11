async function readVisibleDocument(command) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression: `({final:location.href, visible:document.visibilityState === 'visible',
      ready:document.readyState, secureContext:isSecureContext,
      title:document.title, status:performance.getEntriesByType('navigation')[0]?.responseStatus,
      hasContent:!!document.body?.innerText.trim(), ua:navigator.userAgent,
      timeOrigin:performance.timeOrigin})`,
    returnByValue: true,
  }, 3500);
  return exceptionDetails ? null : result?.value;
}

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

export async function navigateWithRedirects(socket, command, url, {captureVisibleDocument = false} = {}) {
  const [{frameTree}] = await Promise.all([
    command("Page.getFrameTree"),
    command("Page.enable"),
    command("Network.enable"),
    command("Network.setCacheDisabled", {cacheDisabled: true}),
  ]);
  const frameId = frameTree.frame.id;
  // The navigation, commit events, TLS peer and DOM snapshot are collected
  // on one WebSocket. A later CDP attachment can expose a different loader
  // token even when the visible Document did not change.
  const before = captureVisibleDocument ? await readVisibleDocument(command) : null;
  if (captureVisibleDocument && (!before || !before.visible || !Number.isFinite(before.timeOrigin))) {
    return {frameId, visibleDocumentError: "No confirmed foreground document before navigation"};
  }
  const requested = documentUrl(url);
  const started = performance.now();
  const requests = new Map();
  const commits = new Map();
  const commitHistory = [];
  let eventOrder = 0;
  let committedFrame;
  let documentChanged;

  function observe({data}) {
    const {method, params} = JSON.parse(data);
    if (!params) return;
    if (method === "Page.frameNavigated" && params.frame.id === frameId) {
      committedFrame = params.frame;
      commits.set(params.frame.loaderId, params.frame);
      commitHistory.push({frame: params.frame, order: ++eventOrder});
    } else if (method === "Network.requestWillBeSent" && params.type === "Document" &&
               (!params.frameId || params.frameId === frameId)) {
      const {loaderId, requestId, request, redirectResponse} = params;
      if (!redirectResponse && ((request.method === "GET" && documentUrl(request.url) === requested) ||
          (captureVisibleDocument && params.frameId === frameId))) {
        requests.set(requestId, {loaderId, mainFrame: params.frameId === frameId,
          initialUrl: request.url, method: request.method, url: request.url,
          order: ++eventOrder, redirects: []});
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

  function certificateDocument(loaderId) {
    if (loaderId) return documentForLoader(loaderId);
    // Page.navigate may omit loaderId on an error. Accept only an
    // unambiguous observed request, never invent a loader from the URL.
    const docs = [...requests.values()];
    return docs.length === 1 ? docs[0] : undefined;
  }

  function waitForDocument(loaderId, certificateError = false) {
    const currentDocument = () => certificateError ? certificateDocument(loaderId) : documentForLoader(loaderId);
    return new Promise(resolve => {
      const timeout = setTimeout(() => finish(currentDocument()), DOCUMENT_EVENT_TIMEOUT);
      function finish(document) {
        clearTimeout(timeout);
        documentChanged = undefined;
        resolve(document);
      }
      documentChanged = () => {
        const document = currentDocument();
        if (document?.failure || (certificateError ? document?.response : (captureVisibleDocument
            ? responseForFrame(document, commits.get(loaderId)) : committedResponse(document)))) finish(document);
      };
      documentChanged();
    });
  }

  function documentForLoader(loaderId) {
    const docs = [...requests.values()].filter(document => document.loaderId === loaderId);
    return docs.length === 1 ? docs[0] : undefined;
  }

  function responseForFrame(document, frame) {
    if (!document?.mainFrame || !document.response || !document.loaderId || document.loaderId === frameTree.frame.loaderId ||
        frame?.loaderId !== document.loaderId || frame.unreachableUrl) return undefined;
    const finalUrl = documentUrl(document.response.url);
    if (documentUrl(document.url) === finalUrl && documentUrl(frame.url) === finalUrl) return document.response;
    return undefined;
  }

  function committedResponse(document) {
    return responseForFrame(document, committedFrame);
  }

  // Follow only a directly observed sequence of fresh same-URL GET commits.
  // Never reuse a previous loader's certificate or accept an unobserved reload,
  // a different URL, an error document, or a request that is still in flight.
  function latestSameUrlDocument(initial) {
    if (!initial || initial.method !== "GET" || documentUrl(initial.initialUrl) !== requested)
      return {invalid: "No acknowledged original main-document request"};
    const first = commitHistory.findIndex(item => item.frame.loaderId === initial.loaderId);
    if (first < 0) return {};
    const initialResponse = responseForFrame(initial, commitHistory[first].frame);
    if (!initialResponse) return {};
    if (initial.failure) return {invalid: "Original document failed"};
    const exactUrl = documentUrl(initialResponse.url);
    let latest = initial;
    for (const {frame} of commitHistory.slice(first + 1)) {
      if (frame.loaderId === latest.loaderId) continue;
      const successor = documentForLoader(frame.loaderId);
      if (!successor || !successor.mainFrame || successor.method !== "GET" ||
          successor.order <= latest.order || successor.redirects.length ||
          documentUrl(successor.initialUrl) !== exactUrl || documentUrl(successor.url) !== exactUrl ||
          documentUrl(frame.url) !== exactUrl || frame.unreachableUrl || successor.failure)
        return {invalid: "Uncorrelated or different main document replaced original navigation"};
      if (!responseForFrame(successor, frame)) return {};
      latest = successor;
    }
    const response = committedResponse(latest);
    if (!response) return {};
    // A later main-frame request may not have committed yet.
    const later = [...requests.values()].filter(doc => doc.mainFrame && doc.order > latest.order);
    if (later.some(doc => doc.failure))
      return {invalid: "Later main-frame request failed; earlier TLS evidence is stale"};
    if (later.length) return {};
    return {document: latest, response};
  }

  function progress() {
    return [...requests.values()].map(document => ({
      loaderId: document.loaderId,
      mainFrame: document.mainFrame,
      method: document.method,
      initialUrl: document.initialUrl,
      requestOrder: document.order,
      url: document.url,
      redirects: document.redirects,
      responseStatus: document.response?.status,
      securityState: document.response?.securityState,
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
      const firstObserved = candidates[0];
      const candidate = candidates.length === 1 ? firstObserved :
        (captureVisibleDocument && latestSameUrlDocument(firstObserved).document ? firstObserved : null);
      const observedError = candidate?.mainFrame && networkError(candidate);
      const confirmed = captureVisibleDocument
        ? candidate && responseForFrame(candidate, commits.get(candidate.loaderId))
        : committedResponse(candidate);
      if (!confirmed && !observedError) {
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
      if (!navigation.errorText && !navigation.isDownload && !document?.failure &&
          !(captureVisibleDocument ? responseForFrame(document, commits.get(navigation.loaderId)) : committedResponse(document))) {
        document = await waitForDocument(navigation.loaderId);
      }
    }
    if (navigation.errorText?.startsWith("net::ERR_CERT_") && !navigationCommandTimedOut) {
      // The command reply can precede Network.loadingFailed. A command
      // error alone is not evidence that the actual document was rejected.
      document = certificateDocument(navigation.loaderId);
      if (!document?.failure && !document?.response)
        document = await waitForDocument(navigation.loaderId, true);
    }
    const result = {...navigation, redirects: document?.redirects ?? [],
                    lastRequestUrl: document?.url, elapsedMs: Math.round(performance.now() - started),
                    navigationCommandTimedOut};
    result.errorText ||= networkError(document);
    if (result.errorText?.startsWith("net::ERR_CERT_")) {
      const correlated = document?.mainFrame && document.method === "GET" &&
        document.loaderId && document.loaderId !== frameTree.frame.loaderId &&
        documentForLoader(document.loaderId) === document &&
        (!navigation.loaderId || navigation.loaderId === document.loaderId) &&
        documentUrl(document.initialUrl) === requested &&
        !document.response && networkError(document) === result.errorText &&
        ![...requests.values()].some(doc => doc.mainFrame && doc.order > document.order);
      if (!correlated) {
        const {errorText, ...unconfirmed} = result;
        return {...unconfirmed, reportedErrorText: errorText, documentProgress: progress(),
                visibleDocumentError: "Certificate refusal lacks a matching fresh main-document network failure"};
      }
      return {...result, loaderId: document.loaderId, documentProgress: progress()};
    }
    if (result.errorText || navigation.isDownload) return result;

    if (captureVisibleDocument) {
      const deadline = performance.now() + 25_000;
      let snapshot, previousSample, certificateEvidence = {}, lastReason;
      const discardedLoaders = new Set();
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const validSnapshot = (sample, response) => sample && sample.visible &&
        ["interactive", "complete"].includes(sample.ready) && sample.hasContent &&
        Number.isFinite(sample.timeOrigin) && sample.timeOrigin !== before.timeOrigin &&
        documentUrl(sample.final) === documentUrl(response.url);
      const readSnapshot = async () => {
        try {
          return await readVisibleDocument(command);
        } catch {
          return null; // renderer/context transition
        }
      };
      do {
        const current = latestSameUrlDocument(document);
        if (current.invalid) {
          return {...result, documentProgress: progress(), visibleDocumentError: current.invalid};
        }
        if (!current.document) {
          previousSample = null;
          lastReason = "No committed main document or pending reload";
          await sleep(250);
          continue;
        }
        const active = current.document;
        snapshot = await readSnapshot();
        const observed = latestSameUrlDocument(document);
        if (observed.document !== active || !validSnapshot(snapshot, current.response)) {
          discardedLoaders.add(active.loaderId);
          previousSample = null;
          lastReason = "Main document changed or DOM not ready";
          await sleep(250);
          continue;
        }
        // Two readings from the same committed loader/document separated by
        // a quiet interval protect against the immediate script reload.
        const now = performance.now();
        if (!previousSample || previousSample.loaderId !== active.loaderId ||
            previousSample.timeOrigin !== snapshot.timeOrigin) {
          previousSample = {loaderId: active.loaderId, timeOrigin: snapshot.timeOrigin, since: now};
          await sleep(250);
          continue;
        }
        if (now - previousSample.since < 1000) {
          await sleep(250);
          continue;
        }

        // Obtain the DER evidence only after the final document is settled.
        // On any later commit discard it and collect from the new document.
        certificateEvidence = {};
        const peer = new URL(current.response.url);
        if (peer.protocol === "https:") {
          try {
            const {tableNames} = await command("Network.getCertificate", {origin: peer.origin}, CERTIFICATE_TIMEOUT);
            certificateEvidence = {certificates: tableNames};
          } catch (error) {
            certificateEvidence = {certificateError: error.message};
          }
        }
        const finalSnapshot = await readSnapshot();
        const final = latestSameUrlDocument(document);
        if (final.document !== active || !validSnapshot(finalSnapshot, current.response) ||
            finalSnapshot.timeOrigin !== snapshot.timeOrigin) {
          discardedLoaders.add(active.loaderId);
          previousSample = null;
          certificateEvidence = {};
          lastReason = "Document changed during certificate retrieval";
          await sleep(250);
          continue;
        }
        return {...result, originalLoaderId: navigation.loaderId, loaderId: active.loaderId,
                lastRequestUrl: active.url, ...certificateEvidence, documentResponse: current.response,
                visibleDocument: finalSnapshot, previousTimeOrigin: before.timeOrigin,
                documentProgress: progress(), discardedLoaders: [...discardedLoaders]};
      } while (performance.now() < deadline);
      return {...result, previousTimeOrigin: before.timeOrigin, documentProgress: progress(),
              visibleDocumentError: lastReason || "No fresh visible rendered main document",
              lastVisibleDocument: snapshot};
    }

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
