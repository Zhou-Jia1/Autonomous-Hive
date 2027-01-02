import { useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowDown,
  ArrowUp,
  CheckCheck,
  Code2,
  Hexagon,
  Plus,
  Trash2,
} from "lucide-react";
import { create } from "./api";
import type { Member, Schema, User } from "./api";
import {
  compileSequentialNodes,
  draftsFromAdvanced,
  newFlowNode,
  parseAdvancedNodes,
} from "./flow-model";
import type { FlowNodeDraft, NodeKind } from "./flow-model";

export function FlowDesigner({
  schemas,
  members,
  user,
  onSaved,
  onClose,
}: {
  schemas: Schema[];
  members: Member[];
  user: User;
  onSaved: () => void;
  onClose: () => void;
}) {
  const [name, setName] = useState("");
  const [objectKey, setObjectKey] = useState("");
  const [nodes, setNodes] = useState<FlowNodeDraft[]>(() => [
    newFlowNode("approval", user.user_id),
    newFlowNode("end"),
  ]);
  const [advanced, setAdvanced] = useState(false);
  const [json, setJson] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const options = members.length
    ? members
    : [{ user_id: user.user_id, name: user.name }];

  function update(index: number, changes: Partial<FlowNodeDraft>) {
    setNodes((current) =>
      current.map((node, i) => (i === index ? { ...node, ...changes } : node)),
    );
  }

  function add(type: NodeKind) {
    setNodes((current) => [
      ...current.slice(0, -1),
      newFlowNode(type, type === "approval" ? user.user_id : ""),
      current[current.length - 1],
    ]);
  }

  function move(index: number, direction: number) {
    const target = index + direction;
    if (target < 0 || target >= nodes.length - 1) return;
    setNodes((current) => {
      const output = [...current];
      [output[index], output[target]] = [output[target], output[index]];
      return output;
    });
  }

  function toggleMode(nextAdvanced: boolean) {
    setError("");
    try {
      if (nextAdvanced)
        setJson(JSON.stringify(compileSequentialNodes(nodes), null, 2));
      else setNodes(draftsFromAdvanced(json));
      setAdvanced(nextAdvanced);
    } catch (cause) {
      setError((cause as Error).message);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    let compiled: Array<Record<string, unknown>>;
    try {
      compiled = advanced
        ? parseAdvancedNodes(json)
        : compileSequentialNodes(nodes);
    } catch (cause) {
      setError((cause as Error).message);
      return;
    }
    setBusy(true);
    try {
      await create("/process-definitions", {
        name,
        ...(objectKey ? { object_key: objectKey } : {}),
        nodes: compiled,
      });
      onSaved();
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <fieldset disabled={busy}>
        <div className="ent-form-grid">
          <label>
            流程名称
            <input
              aria-label="流程名称"
              required
              maxLength={200}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label>
            适用业务类型
            <select
              aria-label="适用业务类型"
              value={objectKey}
              onChange={(event) => setObjectKey(event.target.value)}
            >
              <option value="">全部业务类型</option>
              {schemas.map((schema) => (
                <option key={schema.key} value={schema.key}>
                  {schema.name}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="ent-flow-mode" aria-label="流程编辑方式">
          <button
            type="button"
            aria-pressed={!advanced}
            onClick={() => advanced && toggleMode(false)}
          >
            <CheckCheck size={15} />
            顺序设计
          </button>
          <button
            type="button"
            aria-pressed={advanced}
            onClick={() => !advanced && toggleMode(true)}
          >
            <Code2 size={15} />
            高级 JSON
          </button>
        </div>
        {advanced ? (
          <>
            <p className="ent-note">
              高级编辑支持条件分支。节点类型为
              approval、ai、condition、end；驳回分支指向结束节点时，结束 outcome
              必须为 rejected。发布前由服务端校验所有引用与分支。
            </p>
            <label>
              流程节点
              <textarea
                aria-label="流程节点"
                className="ent-code"
                spellCheck={false}
                rows={19}
                required
                value={json}
                onChange={(event) => setJson(event.target.value)}
              />
            </label>
            <details className="ent-help">
              <summary>条件分支示例</summary>
              <p>精确数值字段的比较值使用引号包裹，例如 "10000"；普通数字字段使用数字。</p>
              <pre>
                {JSON.stringify(
                  {
                    id: "route",
                    type: "condition",
                    condition: {
                      field: "amount",
                      op: "gte",
                      value: schemas.find(schema => schema.key === objectKey)?.fields.some(field => field.key === "amount" && field.type === "decimal") ? "10000" : 10000,
                      true_next: "approval",
                      false_next: "end",
                    },
                  },
                  null,
                  2,
                )}
              </pre>
            </details>
          </>
        ) : (
          <>
            <p className="ent-note">
              按顺序组合人员审批和工蜂任务。节点之间自动连接；审批退回会结束本次流程。发起实例后固定定义版本。
            </p>
            <div className="ent-flow-nodes">
              {nodes.map((node, index) => (
                <section
                  className={`ent-flow-node node-${node.type}`}
                  key={node.id}
                >
                  <header>
                    <div>
                      <span className="ent-flow-number">{index + 1}</span>
                      {node.type === "ai" ? (
                        <Hexagon size={16} />
                      ) : (
                        <CheckCheck size={16} />
                      )}
                      <strong>
                        {node.type === "approval"
                          ? "人工审批"
                          : node.type === "ai"
                            ? "工蜂任务"
                            : "流程结束"}
                      </strong>
                    </div>
                    {node.type !== "end" && (
                      <div>
                        <button
                          className="ent-icon"
                          type="button"
                          aria-label={`上移第${index + 1}步`}
                          disabled={index === 0}
                          onClick={() => move(index, -1)}
                        >
                          <ArrowUp size={15} />
                        </button>
                        <button
                          className="ent-icon"
                          type="button"
                          aria-label={`下移第${index + 1}步`}
                          disabled={index >= nodes.length - 2}
                          onClick={() => move(index, 1)}
                        >
                          <ArrowDown size={15} />
                        </button>
                        <button
                          className="ent-icon"
                          type="button"
                          aria-label={`删除第${index + 1}步`}
                          onClick={() =>
                            setNodes((current) =>
                              current.filter((_, i) => i !== index),
                            )
                          }
                        >
                          <Trash2 size={15} />
                        </button>
                      </div>
                    )}
                  </header>
                  <label>
                    步骤名称
                    <input
                      aria-label={`第${index + 1}步名称`}
                      value={node.title}
                      maxLength={200}
                      onChange={(event) =>
                        update(index, { title: event.target.value })
                      }
                    />
                  </label>
                  {node.type === "approval" && (
                    <>
                      <label>
                        审批人
                        <select
                          multiple
                          aria-label={`第${index + 1}步审批人`}
                          required
                          value={node.assigneeIds}
                          onChange={(event) =>
                            update(index, {
                              assigneeIds: Array.from(
                                event.currentTarget.selectedOptions,
                                (option) => option.value,
                              ),
                            })
                          }
                        >
                          {options.map((member) => (
                            <option
                              key={member.id || member.user_id}
                              value={member.id || member.user_id}
                            >
                              {member.name}
                              {member.email ? ` · ${member.email}` : ""}
                            </option>
                          ))}
                        </select>
                        <small>
                          可选择多位成员。团队成员参与审批时，业务记录须设为团队共享。
                        </small>
                      </label>
                      <label>
                        通过方式
                        <select
                          aria-label={`第${index + 1}步通过方式`}
                          value={node.approval}
                          onChange={(event) =>
                            update(index, {
                              approval: event.target.value as "any" | "all",
                            })
                          }
                        >
                          <option value="any">任意一人同意</option>
                          <option value="all">全部人员同意</option>
                        </select>
                      </label>
                    </>
                  )}
                  {node.type === "ai" && (
                    <>
                      <label>
                        执行目标
                        <textarea
                          aria-label={`第${index + 1}步执行目标`}
                          rows={3}
                          required
                          value={node.goal}
                          onChange={(event) =>
                            update(index, { goal: event.target.value })
                          }
                          placeholder="说明希望工蜂交付什么，以及如何验收"
                        />
                      </label>
                      <label>
                        执行模式
                        <select
                          aria-label={`第${index + 1}步执行模式`}
                          value={node.mode}
                          onChange={(event) =>
                            update(index, {
                              mode: event.target.value as FlowNodeDraft["mode"],
                            })
                          }
                        >
                          <option value="hybrid">混合：流程与自主探索</option>
                          <option value="hive">蜂巢：动态拆解</option>
                          <option value="orchestrated">编排：确定步骤</option>
                          <option value="colony">蜂群：共享黑板协作</option>
                        </select>
                      </label>
                      <details className="ent-help">
                        <summary>结构化输出契约</summary>
                        <label>
                          JSON Schema
                          <textarea
                            aria-label={`第${index + 1}步输出契约`}
                            className="ent-code"
                            rows={6}
                            value={node.outputSchema}
                            onChange={(event) =>
                              update(index, {
                                outputSchema: event.target.value,
                              })
                            }
                          />
                        </label>
                      </details>
                    </>
                  )}
                  {node.type === "end" && (
                    <label>
                      结束结果
                      <select
                        aria-label="结束结果"
                        value={node.outcome}
                        onChange={(event) =>
                          update(index, {
                            outcome: event.target.value as
                              "approved" | "rejected",
                          })
                        }
                      >
                        <option value="approved">批准业务记录</option>
                        <option value="rejected">退回业务记录</option>
                      </select>
                    </label>
                  )}
                </section>
              ))}
            </div>
            <div className="ent-flow-add">
              <button
                className="ent-button"
                type="button"
                onClick={() => add("approval")}
              >
                <Plus size={14} />
                添加审批步骤
              </button>
              <button
                className="ent-button"
                type="button"
                onClick={() => add("ai")}
              >
                <Plus size={14} />
                添加工蜂任务
              </button>
            </div>
          </>
        )}
        {error && (
          <div className="ent-error" role="alert">
            {error}
          </div>
        )}
        <div className="ent-form-actions">
          <button type="button" className="ent-button" onClick={onClose}>
            取消
          </button>
          <button className="ent-button primary" disabled={busy}>
            {busy ? "正在创建…" : "创建流程定义"}
          </button>
        </div>
      </fieldset>
    </form>
  );
}
