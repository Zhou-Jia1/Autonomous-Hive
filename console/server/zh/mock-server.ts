/**
 * Reference Hive Protocol v1 server.
 *
 * Runs the same HiveSimulator the browser uses, but behind a real WebSocket,
 * so backend teams can see exactly what the console expects — handshake,
 * snapshot, ordered events, resume, commands, ping/pong — and so the
 * WebSocketTransport can be exercised end to end.
 *
 *   npm run mock-server                 # ws://localhost:8787/hive
 *   PORT=9000 TOKEN=secret npm run mock-server
 *
 * Then open the console with  ?source=ws&url=ws://localhost:8787/hive
 */
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { WebSocketServer, type WebSocket } from 'ws';
import { ClientFrame, PROTOCOL_VERSION, type HiveEvent, type ServerControlFrame } from '../../src/protocol/schema';
import { HiveSimulator } from '../../src/zh/sim/simulator';

export interface MockServerOptions {
  port?: number;
  path?: string;
  seed?: number;
  /** Simulation speed multiplier. */
  speed?: number;
  /** If set, clients must send this token in their hello frame. */
  token?: string;
  /** How many recent events are kept for resumeFrom replay. */
  replay?: number;
  tickMs?: number;
}

interface Client {
  ws: WebSocket;
  ready: boolean;
}

const MAX_BUFFERED = 2 * 1024 * 1024;

export function startMockServer(opts: MockServerOptions = {}) {
  const port = opts.port ?? 8787;
  const path = opts.path ?? '/hive';
  const replay = opts.replay ?? 5000;
  const tickMs = opts.tickMs ?? 50;
  const speed = opts.speed ?? 1;
  const sim = new HiveSimulator({ seed: opts.seed ?? 42, clusterName: 'colony-remote' });
  const buffer: HiveEvent[] = [];
  const clients = new Set<Client>();

  const send = (ws: WebSocket, frame: HiveEvent | ServerControlFrame) => {
    if (ws.readyState !== ws.OPEN) return;
    if (ws.bufferedAmount > MAX_BUFFERED) {
      ws.close(1013, 'slow consumer');
      return;
    }
    ws.send(JSON.stringify(frame));
  };
  const fail = (ws: WebSocket, code: string, message: string) =>
    send(ws, { v: PROTOCOL_VERSION, type: 'error', data: { code, message: message.slice(0, 240) } });

  sim.onEvent((e) => {
    buffer.push(e);
    if (buffer.length > replay) buffer.shift();
    for (const c of clients) if (c.ready) send(c.ws, e);
  });

  let last = performance.now();
  const timer = setInterval(() => {
    const now = performance.now();
    sim.step(Math.min(0.25, (now - last) / 1000) * speed);
    last = now;
  }, tickMs);

  const wss = new WebSocketServer({ port, host: "127.0.0.1", path, maxPayload: 64 * 1024 });

  wss.on('connection', (ws) => {
    const client: Client = { ws, ready: false };
    clients.add(client);
    const helloTimer = setTimeout(() => {
      if (!client.ready) ws.close(4408, 'hello timeout');
    }, 5000);

    ws.on('message', (raw) => {
      let json: unknown;
      try {
        json = JSON.parse(raw.toString());
      } catch {
        return fail(ws, 'bad_json', 'Malformed JSON');
      }
      const parsed = ClientFrame.safeParse(json);
      if (!parsed.success) return fail(ws, 'bad_frame', parsed.error.issues[0]?.message ?? 'Invalid frame');
      const f = parsed.data;

      switch (f.type) {
        case 'hello': {
          if (opts.token && f.data.token !== opts.token) {
            fail(ws, 'unauthorized', 'Missing or invalid token');
            ws.close(4401, 'unauthorized');
            return;
          }
          clearTimeout(helloTimer);
          const from = f.data.resumeFrom;
          const canReplay = from !== undefined && buffer.length > 0 && buffer[0].seq <= from + 1 && from <= sim.lastSeq;
          if (canReplay) {
            for (const e of buffer) if (e.seq > from) send(ws, e);
          } else send(ws, sim.snapshot());
          client.ready = true;
          return;
        }
        case 'resync':
          if (client.ready) send(ws, sim.snapshot());
          return;
        case 'ping':
          send(ws, { v: PROTOCOL_VERSION, type: 'pong', t: f.t });
          return;
        case 'command': {
          if (!client.ready) return fail(ws, 'not_ready', 'Send hello first');
          const res = sim.handle(f.data);
          send(ws, {
            v: PROTOCOL_VERSION,
            type: 'command.result',
            data: { requestId: f.id, ok: res.ok, ...(res.error ? { error: res.error } : {}), ...(res.ref ? { ref: res.ref } : {}) },
          });
          return;
        }
      }
    });

    ws.on('close', () => {
      clearTimeout(helloTimer);
      clients.delete(client);
    });
    ws.on('error', () => clients.delete(client));
  });

  return {
    ready: new Promise<void>((resolve, reject) => {
      wss.once('listening', resolve);
      wss.once('error', reject);
    }),
    get port() {
      const address = wss.address();
      return typeof address === 'object' && address ? address.port : port;
    },
    path,
    sim,
    get url() { return `ws://127.0.0.1:${this.port}${path}`; },
    close: () =>
      new Promise<void>((done) => {
        clearInterval(timer);
        for (const c of clients) c.ws.terminate();
        wss.close(() => done());
      }),
  };
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href;
if (isMain) {
  const server = startMockServer({
    port: Number(process.env.PORT) || 8787,
    token: process.env.TOKEN || undefined,
    speed: Number(process.env.SPEED) || 1,
    seed: Number(process.env.SEED) || 42,
  });
  console.log(`Hive Protocol v1 mock server listening on ${server.url}`);
  console.log(`Open the console with  ?source=ws&url=${encodeURIComponent(server.url)}`);
  const stop = () => void server.close().then(() => process.exit(0));
  process.on('SIGINT', stop);
  process.on('SIGTERM', stop);
}
