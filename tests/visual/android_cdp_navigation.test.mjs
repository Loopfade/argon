import assert from "node:assert/strict";
import test from "node:test";
import {CommandTimeout, navigateWithRedirects} from "./android_cdp_navigation.mjs";

const startUrl = "https://example.com/";
const finalUrl = "https://example.com/returned";
const navigation = {frameId: "main", loaderId: "loader"};

function navigate(scenario, onCertificate = () => {}, snapshotScenario = null) {
  const socket = new EventTarget();
  const emit = (method, params) => socket.dispatchEvent(new MessageEvent("message", {
    data: JSON.stringify({method, params}),
  }));
  const request = ({loaderId = "loader", requestId = "request", frameId = "main", url = startUrl, redirectResponse} = {}) =>
    emit("Network.requestWillBeSent", {type: "Document", loaderId, requestId, frameId, request: {url, method: "GET"}, redirectResponse});
  const response = ({loaderId = "loader", requestId = "request", url = finalUrl} = {}) =>
    emit("Network.responseReceived", {type: "Document", loaderId, requestId, response: {url, status: 200, securityState: "secure"}});
  const commit = ({loaderId = "loader", frameId = "main", url = finalUrl, unreachableUrl} = {}) =>
    emit("Page.frameNavigated", {frame: {id: frameId, loaderId, url, unreachableUrl}});
  const failure = (errorText, canceled = false, requestId = "request") =>
    emit("Network.loadingFailed", {type: "Document", requestId, errorText, canceled});
  let certificatesRequested = 0;
  let snapshotCount = 0;
  return navigateWithRedirects(socket, async (method, params, timeout) => {
    if (method === "Runtime.evaluate") {
      const value = snapshotScenario(snapshotCount++, {request, response, commit, failure});
      return {result: {value}};
    }
    if (method === "Page.getFrameTree") return {frameTree: {frame: {id: "main", loaderId: "previous", url: startUrl}}};
    if (method === "Page.navigate") {
      assert.deepEqual(params, {url: startUrl, frameId: "main"});
      assert.equal(timeout, 45_000);
      return scenario({request, response, commit, failure});
    }
    if (method === "Network.getCertificate") {
      assert.equal(params.origin, "https://example.com");
      certificatesRequested++;
      const certificates = onCertificate({request, response, commit, failure}, certificatesRequested);
      return {tableNames: certificates || ["observed-peer"]};
    }
    return {};
  }, startUrl, {captureVisibleDocument: snapshotScenario !== null}).then(result => ({result, certificatesRequested}));
}

test("keeps redirects and waits for the acknowledged main document to commit", async () => {
  let committed = false;
  const {result} = await navigate(({request, response, commit}) => {
    request();
    request({url: finalUrl, redirectResponse: {url: startUrl, status: 302}});
    request({frameId: "child", requestId: "iframe"});
    response({requestId: "iframe", url: startUrl});
    setImmediate(() => {
      response();
      setImmediate(() => {
        commit();
        committed = true;
      });
    });
    return navigation;
  }, () => assert.equal(committed, true));
  assert.deepEqual(result.redirects, [{from: startUrl, to: finalUrl, status: 302}]);
  assert.equal(result.documentResponse.url, finalUrl);
  assert.deepEqual(result.certificates, ["observed-peer"]);
});

test("does not accept stale or mismatched commits after a same-URL Page.navigate acknowledgement", async () => {
  await Promise.all([
    {loaderId: "previous", url: startUrl},
    {loaderId: "loader", url: finalUrl},
    {loaderId: "loader", url: startUrl, unreachableUrl: startUrl},
  ].map(async frame => {
    const {result, certificatesRequested} = await navigate(({request, response, commit}) => {
      request();
      response({url: startUrl});
      commit(frame);
      return navigation;
    });
    assert.equal(result.loaderId, navigation.loaderId);
    assert.equal(result.lastRequestUrl, startUrl);
    assert.equal(result.documentProgress[0].responseStatus, 200);
    assert.equal(result.documentResponse, undefined);
    assert.equal(certificatesRequested, 0);
  }));
});

test("discards TLS evidence if another main document takes over during certificate retrieval", async () => {
  const {result, certificatesRequested} = await navigate(({request, response, commit}) => {
    request();
    response({url: startUrl});
    commit({url: startUrl});
    return navigation;
  }, ({commit}) => commit({loaderId: "next", url: startUrl}));
  assert.equal(certificatesRequested, 1);
  assert.equal(result.documentResponse, undefined);
  assert.equal(result.certificates, undefined);
});

test("uses the committed response from the same loader when Page.navigate never replies", async () => {
  const {result} = await navigate(({request, response, commit}) => {
    request();
    response({url: startUrl});
    commit({url: startUrl});
    throw new CommandTimeout("Page.navigate");
  });
  assert.equal(result.navigationCommandTimedOut, true);
  assert.equal(result.loaderId, navigation.loaderId);
  assert.equal(result.documentResponse.status, 200);
  assert.deepEqual(result.certificates, ["observed-peer"]);
});

test("keeps timeout progress without accepting an uncommitted or ambiguous response", async () => {
  for (const ambiguous of [false, true]) {
    const {result, certificatesRequested} = await navigate(({request, response, commit}) => {
      request();
      response({url: startUrl});
      if (ambiguous) {
        commit({url: startUrl});
        request({loaderId: "second", requestId: "second"});
      } else {
        commit({loaderId: "other"});
      }
      throw new CommandTimeout("Page.navigate");
    });
    assert.equal(result.navigationCommandTimedOut, true);
    assert.equal(result.documentProgress[0].responseStatus, 200);
    assert.equal(result.documentResponse, undefined);
    assert.equal(certificatesRequested, 0);
  }
});

test("preserves a real main-document certificate refusal and does not infer a canceled request", async () => {
  for (const acknowledged of [false, true]) {
    for (const canceled of [false, true]) {
      const {result, certificatesRequested} = await navigate(({request, failure}) => {
        request();
        failure("net::ERR_CERT_AUTHORITY_INVALID", canceled);
        if (acknowledged) return navigation;
        throw new CommandTimeout("Page.navigate");
      });
      assert.equal(result.errorText, canceled ? undefined : "net::ERR_CERT_AUTHORITY_INVALID");
      if (canceled) assert.equal(result.documentProgress[0].failure.canceled, true);
      assert.equal(result.documentResponse, undefined);
      assert.equal(certificatesRequested, 0);
    }
  }
});

test("propagates protocol errors from a different command", async () => {
  await assert.rejects(navigate(() => { throw new CommandTimeout("Network.enable"); }), /Network.enable timed out/);
});

test("correlates a visible interactive DOM with the new main-frame TLS commit in the same session", async () => {
  const before = {final: startUrl, timeOrigin: 100, ready: "complete", visible: true, hasContent: true};
  const after = {...before, timeOrigin: 101, final: finalUrl, ready: "interactive", secureContext: true};
  const {result} = await navigate(({request, response, commit}) => {
    request();
    request({url: finalUrl, redirectResponse: {url: startUrl, status: 302}});
    response();
    commit();
    return navigation;
  }, () => {}, n => n === 0 ? before : after);
  assert.equal(result.documentResponse.url, finalUrl);
  assert.deepEqual(result.visibleDocument, after);
  assert.equal(result.previousTimeOrigin, 100);
});

test("discards a visible DOM snapshot if a second same-URL document commits during evaluation", async () => {
  const sample = {final: startUrl, timeOrigin: 100, ready: "interactive", visible: true, hasContent: true};
  const {result} = await navigate(({request, response, commit}) => {
    request(); response({url: startUrl}); commit({url: startUrl});
    return navigation;
  }, () => {}, (n, {commit}) => {
    if (n === 0) return sample;
    if (n === 1) commit({loaderId: "replacement", url: startUrl});
    return {...sample, timeOrigin: 101};
  });
  assert.equal(result.documentResponse, undefined);
  assert.equal(result.visibleDocument, undefined);
  assert.match(result.visibleDocumentError, /replaced|changed/);
});

test("does not navigate from an unconfirmed background document", async () => {
  const {result, certificatesRequested} = await navigate(() => {
    assert.fail("must not navigate from a background target");
  }, () => {}, () => ({timeOrigin: 100, visible: false}));
  assert.match(result.visibleDocumentError, /foreground/);
  assert.equal(certificatesRequested, 0);
});

test("requalifies a second fully observed same-URL document instead of reusing first TLS evidence", async () => {
  const sample = {final: startUrl, timeOrigin: 100, ready: "interactive", visible: true, hasContent: true};
  const {result, certificatesRequested} = await navigate(({request, response, commit}) => {
    request(); response({url: startUrl}); commit({url: startUrl});
    return navigation;
  }, ({request, response, commit}, count) => {
    if (count === 1) {
      request({loaderId: "reload", requestId: "reload", url: startUrl});
      response({loaderId: "reload", requestId: "reload", url: startUrl});
      commit({loaderId: "reload", url: startUrl});
      return ["obsolete-first-peer"];
    }
    return ["verified-final-peer"];
  }, n => n === 0 ? sample : {...sample, timeOrigin: n < 6 ? 101 : 102});
  assert.equal(result.originalLoaderId, "loader");
  assert.equal(result.loaderId, "reload");
  assert.equal(result.documentResponse.status, 200);
  assert.deepEqual(result.certificates, ["verified-final-peer"]);
  assert.ok(certificatesRequested >= 2);
  assert.equal(result.visibleDocument.timeOrigin, 102);
  assert.equal(result.documentProgress.length, 2);
});

test("accepts an already committed same-URL successor before Page.navigate returns", async () => {
  const sample = {final: startUrl, timeOrigin: 100, ready: "complete", visible: true, hasContent: true};
  const {result, certificatesRequested} = await navigate(({request, response, commit}) => {
    request(); response({url: startUrl}); commit({url: startUrl});
    request({loaderId: "reload", requestId: "reload", url: startUrl});
    response({loaderId: "reload", requestId: "reload", url: startUrl});
    commit({loaderId: "reload", url: startUrl});
    return navigation;
  }, () => ["only-final-peer"], n => n === 0 ? sample : {...sample, timeOrigin: 102});
  assert.equal(result.loaderId, "reload");
  assert.equal(certificatesRequested, 1);
  assert.deepEqual(result.certificates, ["only-final-peer"]);
});

test("does not accept a replacement document on a different URL even with HTTP 200", async () => {
  const sample = {final: startUrl, timeOrigin: 100, ready: "complete", visible: true, hasContent: true};
  const {result, certificatesRequested} = await navigate(({request, response, commit}) => {
    request(); response({url: startUrl}); commit({url: startUrl});
    request({loaderId: "reload", requestId: "reload", url: finalUrl});
    response({loaderId: "reload", requestId: "reload", url: finalUrl});
    commit({loaderId: "reload", url: finalUrl});
    return navigation;
  }, () => assert.fail("must not retrieve peer for uncorrelated document"), n => n === 0 ? sample : {...sample, timeOrigin: 102, final: finalUrl});
  assert.equal(result.documentResponse, undefined);
  assert.equal(certificatesRequested, 0);
  assert.match(result.visibleDocumentError, /replaced/);
});

test("never returns the earlier secure document after a later main-frame TLS failure", async () => {
  const sample = {final: startUrl, timeOrigin: 100, ready: "complete", visible: true, hasContent: true};
  const {result, certificatesRequested} = await navigate(({request, response, commit, failure}) => {
    request(); response({url: startUrl}); commit({url: startUrl});
    request({loaderId: "reload", requestId: "reload", url: startUrl});
    failure("net::ERR_CERT_DATE_INVALID", false, "reload");
    return navigation;
  }, () => assert.fail("must not retrieve stale peer"), n => n === 0 ? sample : {...sample, timeOrigin: 101});
  assert.equal(result.documentResponse, undefined);
  assert.equal(certificatesRequested, 0);
  assert.match(result.visibleDocumentError, /failed/);
});

test("certificate command error waits for a matching main-document loadingFailed", async () => {
  for (const withLoader of [true, false]) {
    const {result} = await navigate(({request, failure}) => {
      request();
      setImmediate(() => failure("net::ERR_CERT_AUTHORITY_INVALID"));
      return {frameId: "main", ...(withLoader ? {loaderId: "loader"} : {}),
              errorText: "net::ERR_CERT_AUTHORITY_INVALID"};
    });
    assert.equal(result.errorText, "net::ERR_CERT_AUTHORITY_INVALID");
    assert.equal(result.loaderId, "loader");
    assert.equal(result.documentProgress[0].failure.canceled, false);
  }
});

test("rejects command-only, canceled, contradictory or stale certificate errors", async () => {
  const errorText = "net::ERR_CERT_AUTHORITY_INVALID";
  for (const mode of ["response", "canceled", "different-error", "old-loader", "later-request", "no-frame"]) {
    const {result, certificatesRequested} = await navigate(({request, response, failure}) => {
      const loaderId = mode === "old-loader" ? "previous" : "loader";
      request({loaderId, frameId: mode === "no-frame" ? null : "main"});
      if (mode === "response") response({url: startUrl});
      else failure(mode === "different-error" ? "net::ERR_CERT_DATE_INVALID" : errorText,
                   mode === "canceled");
      if (mode === "later-request") request({loaderId: "next", requestId: "next"});
      return {frameId: "main", loaderId, errorText};
    });
    assert.equal(result.errorText, undefined, mode);
    assert.equal(result.reportedErrorText, errorText, mode);
    assert.match(result.visibleDocumentError, /matching fresh main-document/, mode);
    assert.equal(certificatesRequested, 0, mode);
  }
});

test("rejects a certificate failure of a different observed initial main document", async () => {
  const sample = {final: startUrl, timeOrigin: 100, ready: "complete", visible: true, hasContent: true};
  const {result} = await navigate(({request, failure}) => {
    request({url: finalUrl});
    failure("net::ERR_CERT_AUTHORITY_INVALID");
    return {...navigation, errorText: "net::ERR_CERT_AUTHORITY_INVALID"};
  }, () => {}, () => sample);
  assert.equal(result.errorText, undefined);
  assert.equal(result.reportedErrorText, "net::ERR_CERT_AUTHORITY_INVALID");
});
