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
    function command(method, params = {}) {
      const id = ++nextId;
      return new Promise((resolve, reject) => {
        const timeout = setTimeout(() => finish(reject, new Error(`DevTools ${method} timed out`)), 7000);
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
    if (request.method === "setFileInput") {
      // DOM node IDs are scoped to one DevTools session.
      const {root} = await command("DOM.getDocument");
      const {nodeId} = await command("DOM.querySelector", {nodeId: root.nodeId, selector: request.params.selector});
      if (!nodeId) throw new Error("File input is absent");
      result = await command("DOM.setFileInputFiles", {nodeId, files: [request.params.filename]});
    } else {
      result = await command(request.method, request.params);
    }
    process.stdout.write(JSON.stringify(result));
  } finally {
    socket.close();
  }
}
