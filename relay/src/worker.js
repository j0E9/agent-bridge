/**
 * Agent Bridge relay: lets a phone reach the computer from any network.
 *
 * The computer and the phone both call this relay, and it passes bytes between them. Those
 * bytes are the same encrypted (TLS) connection the phone uses at home, and the phone only
 * accepts its own computer's certificate, so the relay can't read or change anything.
 *
 * The first computer that connects owns the relay. It proves itself with a secret; phones
 * use a "room", which is the hash of that secret and is only shown in the QR code.
 *
 * Messages between relay and computer: 4 bytes connection number, 1 byte type, then data.
 */
import { DurableObject } from "cloudflare:workers";

const OPEN = 0, DATA = 1, CLOSE = 2;
const MAX_CONNECTIONS = 64;
const MAX_MESSAGE = 256 * 1024;
const PHONE = /^\/phone\/([0-9a-f]{32})$/;

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if ((request.headers.get("Upgrade") || "").toLowerCase() !== "websocket")
      return new Response("Agent Bridge relay\n");
    if (path !== "/computer" && !PHONE.test(path)) return new Response("Not found\n", { status: 404 });
    return env.RELAY.get(env.RELAY.idFromName("relay")).fetch(request);
  },
};

export class Relay extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    // Answers the computer's "are you there?" without waking (or charging for) the relay.
    ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("ping", "pong"));
  }

  open(tag) { return this.ctx.getWebSockets(tag).filter((ws) => ws.readyState === 1); }

  async fetch(request) {
    const path = new URL(request.url).pathname;
    if (path === "/computer") {
      const secret = /^Bearer ([0-9a-f]{64})$/.exec(request.headers.get("Authorization") || "");
      if (!secret) return new Response("Forbidden\n", { status: 403 });
      const room = await roomOf(secret[1]);
      const owner = await this.ctx.storage.get("owner");
      if (owner === undefined) await this.ctx.storage.put("owner", room);
      else if (owner !== room) return new Response("This relay belongs to another computer\n", { status: 403 });
      // A new connection replaces the old one, which may have died without saying so.
      for (const ws of [...this.open("computer"), ...this.open("phone")]) end(ws, 1012);
      return this.accept(["computer"], 0);
    }
    const owner = await this.ctx.storage.get("owner");
    if (owner === undefined || PHONE.exec(path)?.[1] !== owner) return new Response("Not found\n", { status: 404 });
    const computer = this.open("computer")[0];
    if (!computer) return new Response("The computer is not connected\n", { status: 503 });
    if (this.open("phone").length >= MAX_CONNECTIONS) return new Response("Too many connections\n", { status: 429 });
    let id;
    do id = crypto.getRandomValues(new Uint32Array(1))[0]; while (!id || this.open("c" + id).length);
    const response = this.accept(["phone", "c" + id], id);
    send(computer, frame(id, OPEN));
    return response;
  }

  accept(tags, id) {
    const { 0: client, 1: server } = new WebSocketPair();
    this.ctx.acceptWebSocket(server, tags);
    server.serializeAttachment(id); // 0 for the computer
    return new Response(null, { status: 101, webSocket: client });
  }

  webSocketMessage(ws, message) {
    if (typeof message === "string") return;
    const id = ws.deserializeAttachment();
    if (id) {
      const computer = this.open("computer")[0];
      if (!computer || message.byteLength > MAX_MESSAGE) return end(ws, 1011);
      send(computer, frame(id, DATA, message));
    } else if (message.byteLength >= 5) {
      const view = new DataView(message);
      const phone = this.open("c" + view.getUint32(0))[0];
      if (!phone) return;
      if (view.getUint8(4) === DATA) send(phone, message.slice(5));
      else if (view.getUint8(4) === CLOSE) end(phone, 1000);
    }
  }

  webSocketClose(ws) { this.gone(ws); }
  webSocketError(ws) { this.gone(ws); }

  gone(ws) {
    const id = ws.deserializeAttachment();
    end(ws, 1000);
    const computer = this.open("computer").find((other) => other !== ws);
    if (id && computer) send(computer, frame(id, CLOSE));
    // Without a computer the phones have nobody to talk to. After a reconnect there is a newer one.
    if (!id && !computer) for (const phone of this.open("phone")) end(phone, 1001);
  }
}

function frame(id, type, data = new ArrayBuffer(0)) {
  const out = new Uint8Array(5 + data.byteLength);
  new DataView(out.buffer).setUint32(0, id);
  out[4] = type;
  out.set(new Uint8Array(data), 5);
  return out;
}

function send(ws, data) { try { ws.send(data); } catch { /* it just closed; gone() follows */ } }
function end(ws, code) { try { ws.close(code); } catch { /* already closed */ } }

async function roomOf(secret) {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(secret));
  return [...new Uint8Array(hash)].slice(0, 16).map((b) => b.toString(16).padStart(2, "0")).join("");
}
