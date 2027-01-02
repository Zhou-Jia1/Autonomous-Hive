import { useEffect, useRef, useState } from "react";
import { enterprise, RequestError } from "./api";
import type { BusinessRecord, FieldDefinition, Member, User } from "./api";
import type { FinanceOptions } from "./procurement-finance-model";
import { financePrefix } from "./procurement-finance-model";
import { FinanceExtraFields, FinanceSelect, FinanceText } from "./ProcurementFinanceFields";
import { RevenueRecordPicker } from "./RevenuePicker";

interface Props { record: BusinessRecord; facts: FinanceOptions; user: User; members: Member[]; fields: (kind: string) => FieldDefinition[]; disabled: boolean; send: (action: string, path: string, body: Record<string, unknown>) => void; onError: (cause: unknown) => void }
export function ProcurementFinanceProfiles(props: Props) {
  return <div>{props.facts.actions?.buyer_create && <Buyer {...props}/>} {props.facts.actions?.supplier_profile_create && <Supplier {...props}/>} {props.facts.actions?.account_create && <Account {...props}/>}</div>;
}
function Buyer({ record, fields, disabled, send }: Props) {
  const [name, setName] = useState(""), [identity, setIdentity] = useState(""), [scheme, setScheme] = useState(""), [region, setRegion] = useState(""), [reason, setReason] = useState(""), [extra, setExtra] = useState<Record<string, unknown>>({});
  return <details className="finance-form"><summary>建立明确买方财务主体</summary><form onSubmit={(event) => { event.preventDefault(); send("buyer_create", "/buyer-profiles", { anchor_id: record.id, version: record.version, legal_name: name, legal_identity: identity, identity_scheme: scheme, jurisdiction: region, reason, extra_values: extra }); }}><fieldset disabled={disabled}><p className="ent-note">当前记录仅作责任和权限锚点，不用团队显示名称推断买方身份。生成后上传法定资料、完成标准审批，再激活。</p><div className="finance-grid"><FinanceText label="买方法定名称" value={name} onChange={setName}/><FinanceText label="买方法定身份" value={identity} onChange={setIdentity}/><FinanceText label="买方身份规范" value={scheme} onChange={setScheme}/><FinanceText label="买方法定地区" value={region} onChange={setRegion}/></div><FinanceText label="买方资料核对依据" value={reason} onChange={setReason} multiline/><FinanceExtraFields fields={fields("buyer_finance_profile")} values={extra} onChange={setExtra}/><button className="ent-button primary">生成买方主体批准来源</button></fieldset></form></details>;
}
function Supplier({ record, facts, fields, disabled, send }: Props) {
  const [buyer, setBuyer] = useState(""), [supplier, setSupplier] = useState<BusinessRecord | null>(record.object_key === "supplier" ? record : null), [name, setName] = useState(""), [identity, setIdentity] = useState(""), [scheme, setScheme] = useState(""), [reason, setReason] = useState(""), [extra, setExtra] = useState<Record<string, unknown>>({});
  return <details className="finance-form"><summary>建立供应商法定与开票档案</summary><form onSubmit={(event) => { event.preventDefault(); if (!supplier) return; send("supplier_profile_create", "/supplier-profiles", { anchor_id: record.id, version: record.version, buyer_id: buyer, supplier_id: supplier.id, legal_name: name, legal_identity: identity, identity_scheme: scheme, reason, extra_values: extra }); }}><fieldset disabled={disabled}><FinanceSelect label="供应商档案适用买方" value={buyer} onChange={setBuyer} items={facts.buyers || []}/><RevenueRecordPicker objectKey="supplier" label="已批准的实际供应商" value={supplier} initialId={supplier?.id} referenceOnly onChange={setSupplier}/><div className="finance-grid"><FinanceText label="供应商法定名称" value={name} onChange={setName}/><FinanceText label="供应商法定身份" value={identity} onChange={setIdentity}/><FinanceText label="供应商身份规范" value={scheme} onChange={setScheme}/></div><FinanceText label="供应商法定资料核对依据" value={reason} onChange={setReason} multiline/><FinanceExtraFields fields={fields("supplier_finance_profile")} values={extra} onChange={setExtra}/><button className="ent-button primary">生成供应商财务档案批准来源</button></fieldset></form></details>;
}
function Account({ record, facts, user, members, fields, disabled, send, onError }: Props) {
  const [buyer, setBuyer] = useState(""), [profile, setProfile] = useState(""), [holder, setHolder] = useState(""), [number, setNumber] = useState(""), [bank, setBank] = useState(""), [currency, setCurrency] = useState("CNY"), [checker, setChecker] = useState(""), [previous, setPrevious] = useState(""), [reason, setReason] = useState("");
  const [extra, setExtra] = useState<Record<string, unknown>>({}), [secret, setSecret] = useState<{ secret_ref: string; mask: string; fingerprint: string } | null>(null), [busy, setBusy] = useState(false), [secretNotice, setSecretNotice] = useState("");
  const nonce = useRef(crypto.randomUUID()), request = useRef(0), mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; request.current++; }; }, []);
  const profiles = (facts.supplier_profiles || []).filter((item) => !buyer || item.buyer_id === buyer);
  const accounts = (facts.accounts || []).filter((item) => item.supplier_profile_id === profile);
  const invalidate = () => { setSecret(null); setSecretNotice(""); nonce.current = crypto.randomUUID(); request.current++; };
  async function uploadSecret() {
    if (!buyer || !profile || !holder || !number || !bank || busy) return;
    const current = ++request.current; setBusy(true); setSecretNotice("");
    try {
      // This call is deliberately separate from makeDomainCommand/sessionStorage.
      const result = await enterprise<{ secret_ref: string; mask: string; fingerprint: string }>(`${financePrefix}/accounts/secrets`, { method: "POST", body: JSON.stringify({ buyer_id: buyer, supplier_profile_id: profile, account_holder: holder, account_number: number, bank_name: bank, currency, idempotency_key: nonce.current }) });
      if (!mounted.current || current !== request.current) return;
      if (!result.secret_ref || !result.mask || !result.fingerprint) throw new Error("incomplete");
      setSecret(result); setHolder(""); setNumber(""); setBank(""); setSecretNotice("账户资料已独立安全提交。正式批准来源仅包含凭据引用和掩码。");
    } catch (cause) {
      if (!mounted.current || current !== request.current) return;
      setSecretNotice("账户资料提交未能确认，请保留当前窗口核对；不会将账户明文保存到业务请求。您可使用本次原标识重新核对提交。");
      if (cause instanceof RequestError && [401, 403].includes(cause.status)) onError(new RequestError("账户资料权限已失效，旧业务内容已隐藏。", cause.status));
    } finally { if (mounted.current && current === request.current) setBusy(false); }
  }
  return <details className="finance-form"><summary>独立复核收款账户或批准账户变更</summary><fieldset disabled={disabled || busy}><p className="ent-note">账号明文仅在本窗口短时输入；独立提交后清除，不进入业务原请求、日志或会话存储。正式账户激活须指定另一位成员实际完成标准审批。</p><div className="finance-grid"><FinanceSelect label="账户适用买方" value={buyer} onChange={(value) => { invalidate(); setBuyer(value); setProfile(""); }} items={facts.buyers || []}/><FinanceSelect label="账户所属供应商档案" value={profile} onChange={(value) => { invalidate(); setProfile(value); }} items={profiles}/></div>
    {!secret && <div className="finance-grid"><FinanceText label="收款账户户名（仅本窗口）" value={holder} onChange={(value) => { invalidate(); setHolder(value); }}/><FinanceText label="收款账号（仅安全提交）" type="password" value={number} onChange={(value) => { invalidate(); setNumber(value); }}/><FinanceText label="收款开户行（仅安全提交）" value={bank} onChange={(value) => { invalidate(); setBank(value); }}/><FinanceText label="账户币种" value={currency} onChange={(value) => { invalidate(); setCurrency(value.toUpperCase()); }}/></div>}
    {secret ? <p className="ent-note">已提交账户掩码：{secret.mask}</p> : <button className="ent-button" type="button" disabled={!buyer || !profile || !holder || !number || !bank} onClick={() => void uploadSecret()}>独立安全提交账户资料</button>}{secretNotice && <p className="ent-note">{secretNotice}</p>}
    <form onSubmit={(event) => { event.preventDefault(); if (!secret) return; send("account_create", "/accounts", { anchor_id: record.id, version: record.version, buyer_id: buyer, supplier_profile_id: profile, secret_ref: secret.secret_ref, checker_user_id: checker, ...(previous ? { previous_account_id: previous } : {}), reason, extra_values: extra }); }}><div className="finance-grid"><label>独立账户复核人<select required aria-label="独立账户复核人" value={checker} onChange={(event) => setChecker(event.target.value)}><option value="">选择另一位实际审批成员</option>{members.filter((item) => (item.user_id || item.id) !== user.user_id).map((item) => <option key={item.user_id || item.id} value={item.user_id || item.id}>{item.name}</option>)}</select></label><FinanceSelect label="明确被替代的当前账户" value={previous} onChange={setPrevious} items={accounts} required={accounts.length > 0} empty="首次建立账户，无旧账户"/></div><FinanceText label="账户独立核对与变更依据" value={reason} onChange={setReason} multiline/><FinanceExtraFields fields={fields("supplier_account_change")} values={extra} onChange={setExtra}/><button className="ent-button primary" disabled={!secret}>生成账户批准来源</button></form>
  </fieldset></details>;
}
