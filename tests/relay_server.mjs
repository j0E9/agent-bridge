// Runs relay/src/worker.js on this computer, for tests: node relay_server.mjs [port]
// A small stand-in for the parts of Cloudflare's runtime that the relay uses.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { createServer } from "node:http";

class Socket { // the server's end of a WebSocket
  constructor() { this.readyState = 1; this.early = []; }
  serializeAttachment(a) { this.attachment = structuredClone(a); }
  deserializeAttachment() { return this.attachment; }
  send(data) {
    if (this.readyState !== 1) throw new Error("closed");
    this.write(typeof data === "string" ? 1 : 2, Buffer.from(data));
  }
  close(code = 1000) {
    if (this.readyState > 1) throw new Error("closed");
    this.readyState = 2;
    this.write(8, Buffer.from([code >> 8, code & 255]));
  }
  write(kind, data) {
    const n = data.length;
    const head = n < 126 ? Buffer.from([128 | kind, n]) : n < 65536 ? Buffer.from([128 | kind, 126, n >> 8, n & 255])
      : Buffer.concat([Buffer.from([128 | kind, 127, 0, 0, 0, 0]), Buffer.from(new Uint32Array([n]).buffer).swap32()]);
    const all = Buffer.concat([head, data]);
    if (this.net) { this.net.write(all); if (kind === 8) this.net.end(); } else this.early.push([all, kind]);
  }
  connect(net) {
    this.net = net;
    for (const [all, kind] of this.early) { net.write(all); if (kind === 8) net.end(); }
  }
}

const sockets = [];
const stored = new Map();
let autoReply;
globalThis.WebSocketPair = class { constructor() { this[0] = this[1] = new Socket(); } };
globalThis.WebSocketRequestResponsePair = class { constructor(ask, answer) { Object.assign(this, { ask, answer }); } };
globalThis.DurableObject = class { constructor(ctx, env) { this.ctx = ctx; this.env = env; } };
globalThis.Response = class { constructor(body, init = {}) { Object.assign(this, { body, status: 200 }, init); } };

const code = readFileSync(new URL("../relay/src/worker.js", import.meta.url), "utf8")
  .replace(/^import .*cloudflare:workers.*$/m, "");
const { default: worker, Relay } = await import("data:text/javascript," + encodeURIComponent(code));
const relay = new Relay({
  setWebSocketAutoResponse(pair) { autoReply = pair; },
  acceptWebSocket(ws, tags) { ws.tags = tags; sockets.push(ws); },
  getWebSockets: (tag) => sockets.filter((ws) => !tag || ws.tags.includes(tag)),
  storage: { get: async (k) => stored.get(k), put: async (k, v) => void stored.set(k, v) },
}, {});
const env = { RELAY: { idFromName: (n) => n, get: () => relay } };

const ask = (req) => worker.fetch(new Request("http://relay" + req.url, { headers: Object.fromEntries(
  Object.entries(req.headers).filter(([k]) => ["authorization"].includes(k))) }), env);

const server = createServer(async (req, res) => {
  const r = await ask(req);
  res.writeHead(r.status).end(r.body);
});
server.on("upgrade", async (req, net) => {
  net.on("error", () => {});
  net.on("end", () => net.end()); // Node would keep its own side open
  const headers = new Map(Object.entries(req.headers));
  const r = await worker.fetch({ url: "http://relay" + req.url, headers: { get: (k) => headers.get(k.toLowerCase()) ?? null } }, env);
  if (r.status !== 101) return net.end(`HTTP/1.1 ${r.status} No\r\nContent-Length: 0\r\nConnection: close\r\n\r\n`);
  const accept = createHash("sha1").update(req.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
  net.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
  const ws = r.webSocket;
  ws.connect(net);
  let waiting = Buffer.alloc(0);
  net.on("data", (data) => {
    waiting = Buffer.concat([waiting, data]);
    while (waiting.length >= 2) {
      let n = waiting[1] & 127, at = 2;
      if (n === 126) { if (waiting.length < 4) return; n = waiting.readUInt16BE(2); at = 4; }
      else if (n === 127) { if (waiting.length < 10) return; n = Number(waiting.readBigUInt64BE(2)); at = 10; }
      if (!(waiting[1] & 128)) return net.destroy(); // clients must mask
      if (waiting.length < at + 4 + n) return;
      const mask = waiting.subarray(at, at + 4), kind = waiting[0] & 15;
      const body = Uint8Array.from(waiting.subarray(at + 4, at + 4 + n), (b, i) => b ^ mask[i & 3]);
      waiting = waiting.subarray(at + 4 + n);
      if (kind === 8) net.end();
      else if (kind === 1 && Buffer.from(body).toString() === autoReply.ask) ws.send(autoReply.answer);
      else if (kind < 3) relay.webSocketMessage(ws, kind === 1 ? Buffer.from(body).toString() : body.buffer);
    }
  });
  net.on("close", () => {
    ws.readyState = Math.max(ws.readyState, 2);
    sockets.splice(sockets.indexOf(ws), 1);
    relay.webSocketClose(ws, 1000, "", true);
  });
});
server.listen(Number(process.argv[2] || 0), "127.0.0.1", () => console.log(server.address().port));
