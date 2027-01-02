import { describe, expect, it, vi } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import {
  collectionAmount,
  entryRecordId,
  fullDomain,
  makeRevenueCommand,
  materialUploadReason,
  materialMatchesCommand,
  restoreMaterialCommand,
  restoreRevenueCommand,
  revenueStorageKey,
} from "../src/enterprise/revenue-model";
import {
  revenueEntryPage,
  revenueRecordPage,
  uploadBusinessMaterial,
} from "../src/enterprise/revenue-api";

const user: User = {
  user_id: "owner",
  tenant_id: "tenant",
  name: "所有者",
  email: "o@example.test",
  role: "member",
};
const record: BusinessRecord = {
  id: "r1",
  object_key: "receivable",
  title: "应收",
  values: { amount: "9007199254740993.01", currency: "CNY" },
  schema_revision: 1,
  version: 7,
  owner_id: "owner",
  scope: "team",
  status: "approved",
  schema_snapshot: [
    { key: "amount", label: "金额", type: "number" },
    { key: "currency", label: "币种", type: "string" },
  ],
};

describe("local revenue command safety", () => {
  it("keeps the complete original command and original version after refresh", () => {
    const command = makeRevenueCommand(
      record,
      "collection",
      {
        recognition_id: "recognition",
        amount: "9007199254740993.01",
        currency: "CNY",
        evidence: "原来源",
      },
      undefined,
      "fixed-key",
    );
    const recovered = restoreRevenueCommand(JSON.stringify(command), record.id);
    expect(recovered).toEqual(command);
    expect(recovered?.body.version).toBe(7);
    expect(recovered?.body.amount).toBe("9007199254740993.01");
    expect(recovered?.body.idempotency_key).toBe("fixed-key");
  });
  it("rejects cross-record recovery, forged paths and invalid versions", () => {
    const command = makeRevenueCommand(
      record,
      "recognize",
      { acceptance_id: "a" },
      undefined,
      "key",
    );
    expect(restoreRevenueCommand(JSON.stringify(command), "other")).toBeNull();
    expect(
      restoreRevenueCommand(
        JSON.stringify({
          ...command,
          path: "/revenue/receivables/other/recognize",
        }),
        record.id,
      ),
    ).toBeNull();
    expect(
      restoreRevenueCommand(
        JSON.stringify({ ...command, body: { ...command.body, version: 0 } }),
        record.id,
      ),
    ).toBeNull();
  });
  it("separates pending commands by tenant, user, record and operation", () => {
    const key = revenueStorageKey(user, record.id, "collection");
    for (const other of [
      revenueStorageKey(
        { ...user, tenant_id: "other" },
        record.id,
        "collection",
      ),
      revenueStorageKey({ ...user, user_id: "other" }, record.id, "collection"),
      revenueStorageKey(user, "other", "collection"),
      revenueStorageKey(user, record.id, "reverse"),
    ])
      expect(other).not.toBe(key);
  });
  it("reverses the immutable entry id using the main business version", () => {
    const command = makeRevenueCommand(
      record,
      "reverse",
      { reason: "来源更正" },
      { type: "match", id: "match-1" },
      "key",
    );
    expect(command.path).toBe("/revenue/entries/match/match-1/reverse");
    expect(command.body).toEqual({
      reason: "来源更正",
      version: 7,
      idempotency_key: "key",
    });
    expect(restoreRevenueCommand(JSON.stringify(command), record.id)).toEqual(
      command,
    );
    expect(
      entryRecordId(
        { id: "a", status: "accepted", active: true, deliverable_id: "d1" },
        "acceptance",
      ),
    ).toBe("d1");
  });
  it("never sends a client-computed amount for recognizing or matching", () => {
    expect(
      makeRevenueCommand(record, "recognize", {
        acceptance_id: "a",
        recognized_date: "2026-11-10",
        evidence: "依据",
      }).body,
    ).not.toHaveProperty("amount");
    expect(
      makeRevenueCommand(
        record,
        "reconcile",
        {},
        { type: "receipt", id: "receipt" },
      ).body,
    ).not.toHaveProperty("amount");
  });
});

describe("exact receipt amount input", () => {
  it("retains huge decimal strings without floating point arithmetic", () => {
    expect(collectionAmount("9007199254740993.01", "CNY")).toBe(
      "9007199254740993.01",
    );
    expect(collectionAmount(" 0.30 ", "CNY")).toBe("0.30");
    expect(collectionAmount("1000", "JPY")).toBe("1000");
  });
  it.each([
    "0",
    "0.00",
    "-1",
    "1e3",
    "NaN",
    "Infinity",
    "01.00",
    "1,000",
    "0.001",
  ])("rejects ambiguous or invalid money %s", (value) =>
    expect(() => collectionAmount(value, "CNY")).toThrow(),
  );
  it("rejects decimal JPY input", () =>
    expect(() => collectionAmount("100.0", "JPY")).toThrow("不允许小数"));
});

describe("material access and upload recovery", () => {
  it("does not confirm a recovered upload whose actual file identity differs", () => {
    const command = {
      record_id: record.id,
      version: 3,
      idempotency_key: "key",
      name: "成果.txt",
      bytes: 78,
      sha256: "a".repeat(64),
    };
    const metadata = {
      id: "m",
      record_id: record.id,
      name: command.name,
      bytes: 78,
      sha256: command.sha256,
      created_at: "2026-11-10",
    };
    expect(materialMatchesCommand(metadata, command)).toBe(true);
    expect(
      materialMatchesCommand(
        { ...metadata, bytes: 0, sha256: "b".repeat(64) },
        command,
      ),
    ).toBe(false);
    expect(materialMatchesCommand(null, command)).toBe(false);
  });
  it("requires full read, domain and base write access, an editable status and no process or domain lock", () => {
    const draft = { ...record, status: "draft" };
    expect(materialUploadReason(draft, user)).toBeNull();
    expect(materialUploadReason(record, user)).toContain("草稿");
    expect(
      materialUploadReason({ ...draft, active_process_id: "process" }, user),
    ).toContain("流程");
    expect(
      materialUploadReason(
        { ...draft, domain_locks: { acceptance: true } },
        user,
      ),
    ).toContain("领域锁");
    expect(
      materialUploadReason(
        {
          ...draft,
          access: {
            actions: { domain: true, update: true },
            readable_fields: ["amount"],
            writable_fields: ["amount"],
            policy_version: 1,
          },
        },
        user,
      ),
    ).toContain("完整读取");
    expect(
      fullDomain({
        ...record,
        access: {
          actions: { read: true },
          readable_fields: ["amount", "currency"],
          writable_fields: [],
          policy_version: 1,
        },
      }),
    ).toBe(false);
  });
  it("recovers original filename, hash and version, without pretending a File survived refresh", () => {
    const command = {
      record_id: record.id,
      version: 3,
      idempotency_key: "original-upload",
      name: "成果.pdf",
      bytes: 100,
      sha256: "a".repeat(64),
    };
    expect(restoreMaterialCommand(JSON.stringify(command), record.id)).toEqual(
      command,
    );
    expect(restoreMaterialCommand(JSON.stringify(command), "other")).toBeNull();
    expect(
      restoreMaterialCommand(
        JSON.stringify({ ...command, sha256: "invalid" }),
        record.id,
      ),
    ).toBeNull();
    expect(command).not.toHaveProperty("file");
  });
  it("posts the original record version and idempotency key as multipart fields", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ material: {}, record, replayed: true }), {
        status: 200,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      const file = new File(["frozen"], "成果.txt");
      await uploadBusinessMaterial(
        {
          record_id: record.id,
          version: 3,
          idempotency_key: "original-upload",
          name: file.name,
          bytes: file.size,
          sha256: "a".repeat(64),
        },
        file,
      );
      const options = fetchMock.mock.calls[0][1] as RequestInit;
      const form = options.body as FormData;
      expect(form.get("version")).toBe("3");
      expect(form.get("idempotency_key")).toBe("original-upload");
      expect((form.get("file") as File).name).toBe("成果.txt");
      expect(options.headers).toBeUndefined();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("server paginated source selection", () => {
  it("requests the object type, current search and selected page with an explicit total", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify([record]), {
        status: 200,
        headers: { "X-Total-Count": "137" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      const page = await revenueRecordPage(
        "contract",
        "第二页合同",
        100,
        new AbortController().signal,
      );
      const query = new URL(
        String(fetchMock.mock.calls[0][0]),
        "https://local.test",
      ).searchParams;
      expect(query.get("object_key")).toBe("contract");
      expect(query.get("status")).toBe("approved");
      expect(query.get("search")).toBe("第二页合同");
      expect(query.get("offset")).toBe("100");
      expect(query.get("limit")).toBe("20");
      expect(page.total).toBe(137);
    } finally {
      vi.unstubAllGlobals();
    }
  });
  it("queries active visible acceptance entries through the server ledger endpoint", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [], total: 125 }), {
        status: 200,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    try {
      expect(
        (
          await revenueEntryPage(
            "acceptance",
            "成果编号",
            100,
            new AbortController().signal,
          )
        ).total,
      ).toBe(125);
      expect(fetchMock.mock.calls[0][0]).toContain("offset=100");
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
