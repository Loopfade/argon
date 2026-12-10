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
  const failure = (errorText, canceled = false) =>
    emit("Network.loadingFailed", {type: "Document", requestId: "request", errorText, canceled});
  let certificatesRequested = 0;
  let snapshotCount = 0;
  return navigateWithRedirects(socket, async (method, params, timeout) => {
    if (method === "Runtime.evaluate") {
      const value = snapshotScenario(snapshotCount++, {commit});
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
      onCertificate({commit});
      return {tableNames: ["observed-peer"]};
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
    commit({loaderId: "replacement", url: startUrl});
    return {...sample, timeOrigin: 101};
  });
  assert.equal(result.documentResponse, undefined);
  assert.equal(result.visibleDocument, undefined);
  assert.match(result.visibleDocumentError, /changed/);
});

test("does not navigate from an unconfirmed background document", async () => {
  const {result, certificatesRequested} = await navigate(() => {
    assert.fail("must not navigate from a background target");
  }, () => {}, () => ({timeOrigin: 100, visible: false}));
  assert.match(result.visibleDocumentError, /foreground/);
  assert.equal(certificatesRequested, 0);
});
