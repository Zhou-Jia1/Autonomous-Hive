import { useEffect, useState } from "react";
import { enterprise } from "./api";
import type { BusinessRecord, Member } from "./api";
import { RevenueRecordPicker } from "./RevenuePicker";
import type { ExecutionWork } from "./project-execution-model";
import type { BusinessMaterial } from "./revenue-model";
import { fulfillmentMemberId } from "./fulfillment-model";
import { workStateLabels } from "./project-execution-model";
export function ProjectExecutionWork({
  work,
  all,
  members,
  disabled,
  onAction,
  onOpenRecord,
}: {
  work: ExecutionWork;
  all: ExecutionWork[];
  members: Member[];
  disabled: boolean;
  onAction: (id: string, body: Record<string, unknown>) => void;
  onOpenRecord: (id: string) => void;
}) {
  const [evidence, setEvidence] = useState("");
  const [materialId, setMaterialId] = useState("");
  const [resultSource, setResultSource] = useState<BusinessRecord | null>(null);
  const [materials, setMaterials] = useState<BusinessMaterial[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setMaterials([]);
    setMaterialId("");
    enterprise<BusinessMaterial[]>(
      `/records/${encodeURIComponent(resultSource?.id || work.deliverable_id)}/materials`,
    )
      .then((items) => {
        if (active) {
          setMaterials(items.filter((item) => item.bytes > 0));
          setError("");
        }
      })
      .catch((cause) => {
        if (active) {
          setMaterials([]);
          setError(cause.message);
        }
      });
    return () => {
      active = false;
    };
  }, [
    work.deliverable_id,
    work.version,
    resultSource?.id,
    resultSource?.version,
  ]);
  return (
    <article className="execution-package">
      <h4>
        {work.title}{" "}
        <span className="ent-muted">
          {workStateLabels[work.state] || work.state}
        </span>
      </h4>
      <p>
        当前责任人：{members.find(
          (member) => fulfillmentMemberId(member) === work.assignee_id,
        )?.name || work.assignee_id}{" "}
        · {work.start_date} 至 {work.end_date} · 每日 {work.daily_hours} 小时
      </p>
      {work.completed_by && <p>实际完成人：{members.find((member) => fulfillmentMemberId(member) === work.completed_by)?.name || work.completed_by}（沿用成果或移交责任会保留原实际完成人）</p>}
      <p>
        前置：
        {work.predecessors.length
          ? work.predecessors
              .map(
                (key) =>
                  all.find((item) => item.key === key)?.title || "受限工作包",
              )
              .join("、")
          : "无"}
      </p>
      <p>{work.description}</p>
      <button
        type="button"
        className="ent-button"
        onClick={() => onOpenRecord(work.deliverable_id)}
      >
        查看真实交付与客户验收
      </button>
      {work.actual_deliverable_id && (
        <p>
          实际成果交付：
          <button
            type="button"
            className="ent-button"
            onClick={() => onOpenRecord(work.actual_deliverable_id!)}
          >
            查看执行后的实际成果版本
          </button>
        </p>
      )}
      <p className="ent-muted">
        普通工作完成记录执行成果；客户验收以交付页的有效验收事实单独核对。
      </p>
      {work.evidence && <p>执行依据：{work.evidence}</p>}
      {work.actual_material_id && <p>成果材料：{work.actual_material_id}</p>}
      {Object.values(work.actions).some(Boolean) && (
        <fieldset disabled={disabled}>
          <label>
            执行依据
            <textarea
              value={evidence}
              onChange={(e) => setEvidence(e.target.value)}
            />
          </label>
          {work.actions.complete && (
            <>
              <p className="ent-muted">
                开始工作后，可新建同项目交付草稿、上传实际结果并审批，再在此选择该成果。未另选时使用计划交付。
              </p>
              <RevenueRecordPicker
                objectKey="deliverable"
                referenceOnly
                label="实际成果版本（可选）"
                required={false}
                value={resultSource}
                refreshToken={work.version}
                onChange={setResultSource}
              />
              <label>
                关联实际成果材料（工作完成必选）
                <select
                  required
                  value={materialId}
                  onChange={(e) => setMaterialId(e.target.value)}
                >
                  <option value="">请选择已上传的真实材料</option>
                  {materials.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name} · {item.bytes} 字节
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          {error && <p className="ent-muted">成果材料无法读取：{error}</p>}
          <div className="execution-buttons">
            {[
              ["start", "开始工作"],
              ["complete", "记录工作完成"],
              ["cancel", "取消工作"],
            ].map(
              ([action, label]) =>
                work.actions[action] && (
                  <button
                    type="button"
                    className="ent-button"
                    key={action}
                    disabled={
                      action !== "start" &&
                      (!evidence.trim() ||
                        (action === "complete" && !materialId))
                    }
                    onClick={() =>
                      onAction(work.id, {
                        version: work.version,
                        action,
                        evidence: evidence.trim(),
                        ...(action === "complete" && materialId
                          ? { material_id: materialId }
                          : {}),
                        ...(action === "complete" && resultSource
                          ? { result_record_id: resultSource.id }
                          : {}),
                      })
                    }
                  >
                    {label}
                  </button>
                ),
            )}
          </div>
        </fieldset>
      )}
    </article>
  );
}
