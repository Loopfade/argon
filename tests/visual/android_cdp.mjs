import {readFileSync} from "node:fs";

const request = JSON.parse(readFileSync(0, "utf8"));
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
    const result = await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("Android DevTools command timed out")), 7000);
      function finish(callback, value) {
        clearTimeout(timeout);
        callback(value);
      }
      socket.addEventListener("open", () => {
        socket.send(JSON.stringify({id: 1, method: request.method, params: request.params || {}}));
      }, {once: true});
      socket.addEventListener("error", () => finish(reject, new Error("Android DevTools connection failed")), {once: true});
      socket.addEventListener("close", () => finish(reject, new Error("Android DevTools connection closed")), {once: true});
      socket.addEventListener("message", event => {
        const message = JSON.parse(event.data);
        if (message.id !== 1) return;
        if (message.error) finish(reject, new Error(message.error.message));
        else finish(resolve, message.result);
      });
    });
    process.stdout.write(JSON.stringify(result));
  } finally {
    socket.close();
  }
}
