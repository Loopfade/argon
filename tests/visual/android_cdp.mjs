import {readFileSync} from "node:fs";
import {createInterface} from "node:readline";
import {clickAt} from "./android_cdp_input.mjs";
import {CommandTimeout, navigateWithRedirects} from "./android_cdp_navigation.mjs";

const holdOffline = process.argv[2] === "--hold-offline";
const lines = holdOffline ? createInterface({input: process.stdin})[Symbol.asyncIterator]() : null;
const request = JSON.parse(holdOffline ? (await lines.next()).value : readFileSync(0, "utf8"));
const origin = new URL("http://127.0.0.1:" + request.port);
const reply = await fetch(new URL("/json/list", origin), {signal: AbortSignal.timeout(4000)});
if (!reply.ok) throw new Error("Android DevTools returned " + reply.status);
const pages = (await reply.json()).filter(page => page.type === "page" && page.webSocketDebuggerUrl);
if (request.method === "list") {
  process.stdout.write(JSON.stringify(pages.map(({id, url, title}) => ({id, url, title}))));
} else {
  const page = request.target ? pages.find(page => page.id === request.target) : pages[0];
  if (!page) throw new Error("No matching inspectable Android tab");
  const address = new URL(page.webSocketDebuggerUrl);
  if (!address.pathname.startsWith("/devtools/page/")) throw new Error("Unexpected DevTools endpoint");
  const endpoint = new URL(address.pathname, "ws://" + origin.host);
  const socket = new WebSocket(endpoint);
  try {
    await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("Android DevTools connection timed out")), 4000);
      socket.addEventListener("open", () => {
        clearTimeout(timeout);
        resolve();
      }, {once: true});
      socket.addEventListener("error", () => {
        clearTimeout(timeout);
        reject(new Error("Android DevTools connection failed"));
      }, {once: true});
    });
    let nextId = 0;
    function command(method, params = {}, timeoutMs = 7000) {
      const id = ++nextId;
      return new Promise((resolve, reject) => {
        const timeout = setTimeout(() => finish(reject, new CommandTimeout(method)), timeoutMs);
        function finish(callback, value) {
          clearTimeout(timeout);
          socket.removeEventListener("message", receive);
          callback(value);
        }
        function receive(event) {
          const message = JSON.parse(event.data);
          if (message.id !== id) return;
          if (message.error) finish(reject, new Error(message.error.message));
          else finish(resolve, message.result);
        }
        socket.addEventListener("message", receive);
        socket.send(JSON.stringify({id, method, params}));
      });
    }

    let result;
    if (request.method === "navigateOffline") {
      const network = {latency: 0, downloadThroughput: -1, uploadThroughput: -1};
      await command("Network.emulateNetworkConditions", {...network, offline: true});
      try {
        result = await command("Page.navigate", {url: request.params.url});
        if (holdOffline) {
          process.stdout.write(JSON.stringify(result) + "\n");
          await lines.next();
        }
      } finally {
        await command("Network.emulateNetworkConditions", {...network, offline: false});
      }
    } else if (request.method === "navigateWithRedirects") {
      result = await navigateWithRedirects(socket, command, request.params.url,
                                           {captureVisibleDocument: request.params.captureVisibleDocument === true});
    } else if (request.method === "clickAt") {
      result = await clickAt(command, request.params);
    } else {
      result = await command(request.method, request.params);
    }
    if (!holdOffline) process.stdout.write(JSON.stringify(result));
  } finally {
    socket.close();
  }
}

