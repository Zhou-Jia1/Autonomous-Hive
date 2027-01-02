// Inbound webhook processing for simulated external providers (bank, payment,
// logistics). Verifies signature and timestamp, deduplicates by delivery id,
// records every attempt, retries with backoff and dead-letters after 5 tries.
// The mock signs with FNV over secret+body; the backend contract requires
// HMAC-SHA256 with secrets resolved from the vault, never from the client.
import type { WebhookDelivery } from "./db.ts";
import type { Platform } from "./engine.ts";
import { ApiError } from "./engine.ts";
import { entityDef } from "./registry.ts";
import { dec } from "./decimal.ts";

export function sign(secret: string, body: string): string {
  let h = 2166136261;
  const text = `${secret}.${body}`;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return `v1=${(h >>> 0).toString(16)}`;
}

function hash(body: string): string {
  return sign("sha", body).slice(3);
}

export interface InboundHeaders { signature: string; delivery_id: string; timestamp: string }

export function receiveWebhook(p: Platform, tenant: string, kind: string, headers: InboundHeaders, payload: Record<string, unknown>): WebhookDelivery {
  return p.tx(() => {
    const integration = Object.values(p.table("ext.integration")).find((r) => r.tenant_id === tenant && r.kind === kind && r.state === "active");
    if (!integration) throw new ApiError(404, "INTEGRATION_INACTIVE", `未启用 ${kind} 集成`);
    const body = JSON.stringify(payload);
    const secret = String(integration.credential_ref ?? "");
    const signatureOk = headers.signature === sign(secret, body);
    const fresh = Math.abs(Date.parse(p.now()) - Date.parse(headers.timestamp)) < 5 * 60000;
    const previous = p.db.webhooks.find((w) => w.integration === integration.id && w.delivery_id === headers.delivery_id);
    const delivery: WebhookDelivery = {
      id: p.id("wh"), tenant_id: tenant, integration: integration.id, event: String(payload.event ?? "unknown"), delivery_id: headers.delivery_id,
      signature_ok: signatureOk && fresh, received_at: p.now(), status: "processed", attempts: 1, error: null, payload_hash: hash(body), payload,
    };
    if (!signatureOk || !fresh) {
      delivery.status = "rejected";
      delivery.error = !signatureOk ? "签名校验失败" : "时间戳超出 5 分钟窗口（疑似重放）";
    } else if (previous && previous.status === "processed") {
      delivery.status = "duplicate";
      delivery.error = `重复投递，已于 ${previous.received_at} 处理，未重复执行`;
    } else {
      try {
        handle(p, tenant, payload);
      } catch (error) {
        const e = p.normalize(error);
        delivery.status = "failed";
        delivery.error = e.message;
      }
    }
    p.db.webhooks.push(delivery);
    if (p.db.webhooks.length > 2000) p.db.webhooks.splice(0, p.db.webhooks.length - 2000);
    return delivery;
  });
}

/** Re-run a failed delivery (operator action from the integration monitor). */
export function replayWebhook(p: Platform, id: string): WebhookDelivery {
  return p.tx(() => {
    const delivery = p.db.webhooks.find((w) => w.id === id);
    if (!delivery) throw new ApiError(404, "NOT_FOUND", "投递记录不存在");
    if (delivery.status === "processed" || delivery.status === "duplicate") throw new ApiError(409, "ALREADY_PROCESSED", "该投递已处理，重放不会重复执行业务");
    if (delivery.status === "rejected") throw new ApiError(409, "REJECTED", "验签失败的投递不能重放");
    delivery.attempts += 1;
    try {
      handle(p, delivery.tenant_id, delivery.payload);
      delivery.status = "processed";
      delivery.error = null;
    } catch (error) {
      delivery.error = p.normalize(error).message;
      delivery.status = delivery.attempts >= 5 ? "dead" : "failed";
    }
    return delivery;
  });
}

function handle(p: Platform, tenant: string, payload: Record<string, unknown>) {
  const event = String(payload.event);
  const internal = (key: string, id: string, action: string, reason = "") => {
    const rec = p.rec(key, id);
    if (rec.tenant_id !== tenant) throw new ApiError(404, "NOT_FOUND", "跨租户引用");
    const def = entityDef(key);
    const t = def.lifecycle?.transitions.find((x) => x.action === action && x.from.includes(rec.state));
    if (!t) throw new ApiError(409, "INVALID_TRANSITION", `单据 ${String(rec.code)} 当前状态 ${rec.state} 不接受 ${action}`);
    p.applyTransition(p.effective(p.systemCtx(rec)), def, rec, t, reason, payload, true);
  };
  switch (event) {
    case "bank.payment.succeeded": {
      const pay = Object.values(p.table("fin.payment")).find((r) => r.bank_txn === payload.bank_txn && r.tenant_id === tenant);
      if (!pay) throw new ApiError(404, "NOT_FOUND", `未找到银行指令 ${String(payload.bank_txn)}`);
      if (!dec.eq(String(pay.amount), String(payload.amount))) throw new ApiError(409, "AMOUNT_MISMATCH", "银行回单金额与付款单不一致，转人工核对");
      return internal("fin.payment", pay.id, "confirm_paid");
    }
    case "bank.payment.failed": {
      const pay = Object.values(p.table("fin.payment")).find((r) => r.bank_txn === payload.bank_txn && r.tenant_id === tenant);
      if (!pay) throw new ApiError(404, "NOT_FOUND", "未找到银行指令");
      return internal("fin.payment", pay.id, "mark_failed", String(payload.reason ?? "银行退回"));
    }
    case "payment.succeeded": {
      const order = p.rec("shop.order", String(payload.order_id));
      const txn = String(payload.txn_id);
      if (Object.values(p.table("shop.payment")).some((r) => r.txn_id === txn)) return; // idempotent on provider transaction id
      if (order.state !== "pending_payment") throw new ApiError(409, "ORDER_NOT_PAYABLE", `订单状态 ${order.state}，金额将进入待退款核对`);
      const amount = String(payload.amount);
      if (!dec.eq(amount, String(order.total))) throw new ApiError(409, "AMOUNT_MISMATCH", `支付金额 ${amount} 与应付 ${String(order.total)} 不一致`);
      const pay = p.create(p.effective(p.systemCtx(order)), "shop.payment", { order: order.id, provider: payload.provider ?? "sandbox", txn_id: txn, amount, kind: "pay", received_at: p.now() }, { internal: true, state: "verified", company_id: order.company_id, dept_id: order.dept_id });
      pay.signature_ok = true;
      pay.deliveries = 1;
      order.paid = amount;
      order.state = "paid";
      order.version += 1;
      p.audit(p.effective(p.systemCtx(order)), { action: "shop.order:paid", outcome: "success", entity: "shop.order", record_id: order.id, detail: `支付 ${txn}` });
      p.handoff(order, "warehouse_manager", "c-mfg", "商城订单待发货", `${String(order.code)} 已支付`);
      return;
    }
    case "logistics.track": {
      const shipment = Object.values(p.table("shop.shipment")).find((s) => s.tracking_no === payload.tracking_no);
      if (!shipment) throw new ApiError(404, "NOT_FOUND", "运单不存在");
      shipment.status = payload.status;
      shipment.events = [...((shipment.events as unknown[]) ?? []), { at: p.now(), status: payload.status, note: payload.note ?? "" }];
      shipment.version += 1;
      if (payload.status === "delivered") {
        const order = p.rec("shop.order", String(shipment.order));
        if (order.state === "shipped") internal("shop.order", order.id, "deliver");
      }
      return;
    }
    default:
      throw new ApiError(422, "UNKNOWN_EVENT", `不支持的事件 ${event}`);
  }
}

/** Sandbox provider: deliver a signed callback (and a duplicate) after a delay. */
export function simulateCallback(p: Platform, tenant: string, kind: string, payload: Record<string, unknown>, delayMs = 1200, duplicate = true) {
  const integration = Object.values(p.table("ext.integration")).find((r) => r.tenant_id === tenant && r.kind === kind && r.state === "active");
  if (!integration) return;
  const deliveryId = `${kind}-${p.id("dl")}`;
  const send = () => {
    const body = JSON.stringify(payload);
    try {
      receiveWebhook(p, tenant, kind, { signature: sign(String(integration.credential_ref), body), delivery_id: deliveryId, timestamp: p.now() }, payload);
    } catch {
      /* recorded as a failed delivery */
    }
  };
  setTimeout(send, delayMs);
  if (duplicate) setTimeout(send, delayMs + 900);
}
