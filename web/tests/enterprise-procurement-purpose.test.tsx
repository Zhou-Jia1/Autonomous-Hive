import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { BusinessRecord, User } from "../src/enterprise/api";
import { RequestError } from "../src/enterprise/api";
import { makeDomainCommand, notifyDomainAccessLost, restoreDomainCommand, domainStorageKey, domainStatusResult } from "../src/enterprise/domain-command";
import { pendingFinance } from "../src/enterprise/ProcurementFinancePendingTray";
import { ProcurementFinanceSourceValue } from "../src/enterprise/ProcurementFinanceSourceValue";
import { financeApplyAction } from "../src/enterprise/ProcurementFinancePanel";
import { financeSources, ordinaryReversibleFinanceLines } from "../src/enterprise/procurement-finance-model";
import { ProcurementPurposeForm } from "../src/enterprise/ProcurementPurposeForm";
import { ProcurementPurposeHistory, PurposePreviewValues } from "../src/enterprise/ProcurementPurposeHistory";
import { normalizePurposeOptions, purposeCandidateItems, purposeDomain, purposePrefix, purposePreviewMatches, purposeReservationValues, purposeResultValid, purposeSource, purposeTargets, validPurposePreview } from "../src/enterprise/procurement-purpose-model";
import type { PurposeCandidate, PurposeOptions, PurposePreview, PurposeTargetRow } from "../src/enterprise/procurement-purpose-model";

const record={id:"actual-anchor",version:3,object_key:"purchase_payment_request_source",values:{}} as BusinessRecord;
const candidate:PurposeCandidate={id:"actual-settlement",operation:"request_settlement_reverse",settlement_line_id:"actual-settlement",reservation_release_ids:["actual-release"],eligible:true,label:"设备原申请结算",amount:"9007199254740993.01",currency:"CNY",consumed_amount:"9007199254740993.01",restored_amount:"0",remaining_amount:"9007199254740993.01",rematch_payables:[{id:"actual-payable",label:"原应付",schedule:{id:"actual-current-schedule"},installments:[{key:"original-stable-installment",amount:"9007199254740993.01",due_date:"2026-12-10"}]}],same_batch_rematch_supported:true};
candidate.required_payable_id="actual-payable";candidate.required_installment_key="original-stable-installment";
const options={record,actions:{purpose_correction_create:true},targets:[candidate]} as PurposeOptions;
const row:PurposeTargetRow={key:"row-one",operation:"request_settlement_reverse",candidate_id:"actual-settlement",release_ids:["actual-release"],rematches:[{key:"actual-new-match",payable_id:"actual-payable",amount:"9007199254740993.01",installment_key:"original-stable-installment"}]};
const preview:PurposePreview={valid:true,state_digest:"PRIVATE-STATE-DIGEST",targets:[],changes:[{id:"change",operation:"request_settlement_reverse",label:"原设备采购申请",amount:"9007199254740993.01",currency:"CNY",settlement_reversal_amount:"9007199254740993.01",reservation_restore_amount:"9007199254740993.01",advance_restore_amount:"0",reservation_release_amount:"0",rematch_amount:"9007199254740993.01"}],payables:[{id:"HIDDEN-PAYABLE",debt_amount:"9007199254740993.01",settled_amount:"9007199254740993.01",reserved_amount:"0"}],advances:[],reservations:{"HIDDEN-RESERVATION-SLOT":"9007199254740993.01"},payments:[],financial_floor:{valid:true,scopes:[{C:"90",D:"45",A:"0",X:"45",F:"90",cap:"200"}]}};

describe("专用用途更正的实际候选与精确请求",()=>{
  it("只消费服务明确可办理的真实S/transfer，不把相似字段当授权",()=>{
    const result=normalizePurposeOptions({...options,targets:[{...candidate,id:undefined} as unknown as PurposeCandidate,{...candidate,id:"denied",eligible:false},{...candidate,id:"unknown",eligible:undefined} as unknown as PurposeCandidate]});
    expect(purposeCandidateItems(result,"request_settlement_reverse").map(item=>item.id)).toEqual(["actual-settlement"]);
    expect(()=>purposeTargets([{...row,candidate_id:"invented"}],options)).toThrow("当前可办理");
  });
  it("原释放逐项完整选择，整行反转与同批重匹配保持精确字符串",()=>{
    const [body]=purposeTargets([row],options);
    expect(body.reservation_release_ids).toEqual(["actual-release"]);
    expect(body.rematches).toEqual([{key:"actual-new-match",payable_id:"actual-payable",amount:"9007199254740993.01",schedule_id:"actual-current-schedule",installment_key:"original-stable-installment"}]);
    for(const release_ids of [[],["other"],["actual-release","actual-release"]])expect(()=>purposeTargets([{...row,release_ids}],options)).toThrow("全部申请释放");
  });
  it("拒绝跨用途AP、虚构分期、非字符串金额和同原消费重复",()=>{
    expect(()=>purposeTargets([row,row],options)).toThrow("同一原消费");
    expect(()=>purposeTargets([{...row,rematches:[{...row.rematches[0],payable_id:"other-purpose"}]}],options)).toThrow("原用途");
    expect(()=>purposeTargets([{...row,rematches:[{...row.rematches[0],installment_key:"another-installment"}]}],options)).toThrow("稳定分期");
    for(const amount of [25,"0","-1","1e2","NaN"])expect(()=>purposeTargets([{...row,rematches:[{...row.rematches[0],amount:amount as string}]}],options)).toThrow("正数字符串");
  });
  it("未付转换只指向真实原核转，不接收现金重匹配",()=>{
    const unpaid={...candidate,id:"actual-transfer",operation:"unpaid_advance_transfer_inverse",settlement_line_id:undefined,advance_transfer_id:"actual-transfer",reservation_release_ids:[]} as PurposeCandidate;
    const input={...row,operation:unpaid.operation,candidate_id:unpaid.id,release_ids:[],rematches:[]} as PurposeTargetRow;
    expect(purposeTargets([input],{...options,targets:[unpaid]})).toEqual([{operation:unpaid.operation,advance_transfer_id:"actual-transfer",reservation_release_ids:[],rematches:[]}]);
    expect(()=>purposeTargets([{...input,rematches:row.rematches}],{...options,targets:[unpaid]})).toThrow("不能重新匹配");
  });
  it("完整服务预览才可使用，响应缺失或未通过不保存为批准候选",()=>{
    expect(validPurposePreview(preview)).toBe(true);
    for(const value of [{},{...preview,valid:false},{...preview,state_digest:""},{...preview,changes:undefined},{...preview,financial_floor:undefined}])expect(validPurposePreview(value)).toBe(false);
    expect(validPurposePreview({...preview,financial_floor:{valid:false,scopes:[]}})).toBe(false);
    const targets=purposeTargets([row],options);
    expect(purposePreviewMatches(targets,targets)).toBe(true);
    expect(purposePreviewMatches(targets,[{...targets[0],rematches:[{...targets[0].rematches[0],amount:"1"}]}])).toBe(false);
  });
  it("真实服务保留槽位金额map接受精确字符串，拒绝数组数字和任意对象",()=>{
    expect(purposeReservationValues(preview.reservations)).toEqual([{id:"slot-1",label:"原申请保留槽位 1",remaining_amount:"9007199254740993.01"}]);
    for(const reservations of [[],new Date(),{id:25},{id:"-1"},{id:"1e2"},{id:{amount:"25"}},null])expect(validPurposePreview({...preview,reservations})).toBe(false);
    expect(validPurposePreview({...preview,reservations:{id:"0.000000000000000001"}})).toBe(true);
  });
});

describe("专用端点与原完整请求恢复",()=>{
  const body={anchor_id:record.id,version:record.version,reason:"实际完整更正",targets:purposeTargets([row],options),expected_state_digest:preview.state_digest};
  it("状态或POST真实权限拒绝立即通知当前作用域，原pending完整body/key及可恢复资料不受影响",()=>{
    const command=makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,body,"actual-original-key");
    const storage=new Map([['pending',JSON.stringify(command)]]),before=storage.get('pending');let visible=['原敏感标题与金额'],denials=0;
    const denied=()=>{visible=[];denials++;};
    expect(notifyDomainAccessLost(new RequestError('GETstatus真实403',403),denied)).toBe(true);expect(visible).toEqual([]);
    expect(storage.get('pending')).toBe(before);expect(restoreDomainCommand(storage.get('pending')!,record.id,purposePrefix)).toEqual(command);
    expect(notifyDomainAccessLost(new RequestError('POST真实401',401),denied)).toBe(true);expect(denials).toBe(2);expect(storage.get('pending')).toBe(before);
    for(const cause of [new RequestError('普通500',500),new Error('普通读取错误'),new RequestError('业务拒绝',422)])expect(notifyDomainAccessLost(cause,denied)).toBe(false);
    expect(denials).toBe(2);expect(command.body.idempotency_key).toBe('actual-original-key');expect(command.body.expected_state_digest).toBe(preview.state_digest);
  });
  it("新source/apply和状态查询走独立协议，旧ordinary权限不变",()=>{
    expect(financeSources.has(purposeSource)).toBe(true);
    expect(financeApplyAction({...record,object_key:purposeSource})).toEqual({action:"purpose_correction_apply",path:"/purpose-corrections/actual-anchor/apply",title:"应用已批准的完整用途更正"});
    const command=makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,body,"original-complete-key");
    expect(command.status_path).toBe(`${purposePrefix}/status?anchor=actual-anchor&idempotency_key=original-complete-key&action=purpose_correction_create`);
    expect(restoreDomainCommand(JSON.stringify(command),record.id,purposePrefix)).toEqual(command);
    expect(restoreDomainCommand(JSON.stringify(command),"other-anchor",purposePrefix)).toBeNull();
    expect(restoreDomainCommand(JSON.stringify({...command,path:"/procurement-settlement/corrections"}),record.id,purposePrefix)).toBeNull();
    expect(restoreDomainCommand(JSON.stringify({...command,status_path:command.status_path.replace("original-complete-key","changed-key")}),record.id,purposePrefix)).toBeNull();
    expect(restoreDomainCommand(JSON.stringify({...command,status_path:command.status_path.replace("action=purpose_correction_create","action=purpose_correction_apply")}),record.id,purposePrefix)).toBeNull();
    expect(ordinaryReversibleFinanceLines([{id:"request-bound",ordinary_reversal_supported:false}])).toEqual([]);
  });
  it("unknown apply只有真实batch才能清pending，source本身和空结果均不够",()=>{
    const command=makeDomainCommand(purposePrefix,record.id,"purpose_correction_apply",`${purposePrefix}/${record.id}/apply`,{version:3,material_id:"actual-file"},"key");
    const source={...record,object_key:purposeSource};
    expect(purposeResultValid(command,{})).toBe(false);
    expect(purposeResultValid(command,{record:source})).toBe(false);
    expect(purposeResultValid(command,{record:source,result:{id:"actual-batch"},result_kind:"enterprise_payable_purpose_correction_batches"})).toBe(true);
    expect(purposeResultValid(command,{record:source,result:{id:"wrong-fact"},result_kind:"enterprise_payable_settlement_matches"})).toBe(false);
    const actualStatus={found:true,record:source,result:{id:"actual-batch"},result_kind:"enterprise_payable_purpose_correction_batches",replayed:true};
    expect(purposeResultValid(command,domainStatusResult(command,actualStatus))).toBe(true);
    expect(domainStatusResult(command,actualStatus)).toEqual(actualStatus);
  });
  it("create恢复同时验证record结果种类，不能拿同key的apply批次当创建回执",()=>{
    const command=makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,body,"same-key");
    const source={...record,object_key:purposeSource};
    expect(purposeResultValid(command,{record:source,result:source,result_kind:"enterprise_records"})).toBe(true);
    expect(purposeResultValid(command,{record:source,result:{id:"actual-batch"},result_kind:"enterprise_payable_purpose_correction_batches"})).toBe(false);
    expect(purposeResultValid(command,{record:source,result:{...source,id:"another-source"},result_kind:"enterprise_records"})).toBe(false);
  });
  it("P1旧pending补明原action但完整写请求和原key不变，显式错误action仍拒绝",()=>{
    const command=makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,body,"p1-original-key");
    const old={...command,status_path:command.status_path.replace('&action=purpose_correction_create','')};
    const restored=restoreDomainCommand(JSON.stringify(old),record.id,purposePrefix);
    expect(restored).toEqual(command);expect(restored?.body).toEqual(old.body);
    expect(restoreDomainCommand(JSON.stringify({...old,status_path:old.status_path+'&action=purpose_correction_apply'}),record.id,purposePrefix)).toBeNull();
  });
  it("新namespace托盘只恢复当前主体原请求，拒绝嵌套账户原文",()=>{
    const user={tenant_id:"team",user_id:"operator"} as User;
    const command=makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,body,"original-key");
    const data=new Map([[domainStorageKey(user,purposeDomain,record.id),JSON.stringify(command)],[domainStorageKey({...user,user_id:"another"},purposeDomain,record.id),JSON.stringify(command)]]);
    expect(pendingFinance({length:data.size,key:index=>[...data.keys()][index],getItem:key=>data.get(key)||null},user)).toEqual([command]);
    expect(()=>makeDomainCommand(purposePrefix,record.id,"purpose_correction_create",purposePrefix,{...body,extra_values:{account_number:"PRIVATE"}})).toThrow("账户资料");
    expect(restoreDomainCommand(JSON.stringify({...command,body:{...command.body,ciphertext:"PRIVATE"}}),record.id,purposePrefix)).toBeNull();
  });
});

describe("中文批准预览和有因果的额度历史",()=>{
  it("逐行保留只按实际服务descriptor关联金额并显示冻结业务身份，内部键不进入正文",()=>{
    const descriptor={id:'HIDDEN-RESERVATION-SLOT',request_source_id:'HIDDEN-REQUEST-SOURCE',label:'原申请设备款',context_label:'正式票号蓝票0123 · 主机第1行 · 采购甲 · 订单45号 · 第1期 2026-11-20',currency:'CNY',original_amount:'9007199254740993.01',remaining_amount:'9007199254740993.01',due_date:'2026-11-20',installment_label:'第一期'};
    const described={...preview,reservation_descriptors:[descriptor],changes:preview.changes.map(change=>({...change,context_label:'本批原结算实际票据行及明确到期'}))};
    expect(validPurposePreview(described)).toBe(true);
    for(const invalid of [[],[descriptor,descriptor],[{...descriptor,remaining_amount:'20'}],[{...descriptor,original_amount:45}],[{...descriptor,id:'other'}],[{...descriptor,request_source_id:''}]])expect(validPurposePreview({...described,reservation_descriptors:invalid})).toBe(false);
    const html=renderToStaticMarkup(createElement(PurposePreviewValues,{preview:described,openSource:()=>undefined}));
    for(const text of ['正式票号蓝票0123','主机第1行','订单45号','第一期','2026-11-20','原批准额度','当前净余额','本批原结算实际票据行及明确到期','查看此保留的原申请、原件与审批'])expect(html).toContain(text);
    for(const hidden of ['HIDDEN-RESERVATION-SLOT','HIDDEN-REQUEST-SOURCE','PRIVATE-STATE-DIGEST'])expect(html).not.toContain(hidden);
    const history=renderToStaticMarkup(createElement(ProcurementPurposeHistory,{batches:[{id:'HIDDEN-BATCH',source_id:'HIDDEN-SOURCE',preview:described,final_reservations:described.reservations,final_reservation_descriptors:[descriptor]}],disabled:false,openSource:()=>undefined}));
    expect(history).toContain('正式票号蓝票0123');expect(history).toContain('本批原结算实际票据行及明确到期');expect(history).not.toContain('HIDDEN-REQUEST-SOURCE');
  });
  it("真实source保存的server preview展示原S/R/A和本批重匹配，隐藏指纹和内部引用",()=>{
    const source={...record,object_key:purposeSource,values:{finance_data:JSON.stringify({format_version:1,protocol:"procurement_settlement_v1",record_ids:["HIDDEN-ORIGIN"],fact_refs:[],data:{payload_type:"payment_purpose_correction_v1",expected_state_digest:"PRIVATE-DIGEST",targets:[{settlement_line_id:"HIDDEN-LINE"}],preview:{...preview,account_number:"PRIVATE-ACCOUNT",fingerprint:"PRIVATE-FINGERPRINT"}}})}};
    const html=renderToStaticMarkup(createElement(ProcurementFinanceSourceValue,{record:source,field:"finance_data",members:[]}));
    for(const label of ["逐项原消耗及恢复","本次反转原结算","本次恢复原申请保留","本批重新匹配","9007199254740993.01","实际成本 C","金融下限 F"])expect(html).toContain(label);
    for(const hidden of ["PRIVATE-STATE-DIGEST","PRIVATE-DIGEST","HIDDEN-LINE","HIDDEN-PAYABLE","PRIVATE-ACCOUNT","PRIVATE-FINGERPRINT"])expect(html).not.toContain(hidden);
    expect(html).toContain("原申请保留槽位 1");expect(html).not.toContain("HIDDEN-RESERVATION-SLOT");
  });
  it("历史有明确恢复和匹配语义及原件入口，不只显示带符号金额",()=>{
    const html=renderToStaticMarkup(createElement(ProcurementPurposeHistory,{batches:[{id:"HIDDEN-BATCH",source_id:"actual-source",preview,recorded_at:"2026-11-10T12:00:00Z",final_payables:preview.payables}],disabled:false,openSource:()=>undefined}));
    for(const label of ["已批准并生效","完整反转结算","恢复原申请保留","本批按原用途重匹配","实际生效后应付余额","查看本批原件、审批与实际来源"])expect(html).toContain(label);
    expect(html).not.toContain("HIDDEN-BATCH");expect(html).not.toContain("PRIVATE-STATE-DIGEST");
  });
  it("表单先真实选择和预览，不给原始JSON或内部ID输入框",()=>{
    const html=renderToStaticMarkup(createElement(ProcurementPurposeForm,{record,options,fields:[],disabled:false,onError:()=>undefined,onSubmit:()=>undefined}));
    for(const label of ["第1项实际更正方式","第1项真实原消费片段","预览完整反转、恢复与重匹配","本批实际用途更正依据"])expect(html).toContain(label);
    for(const hidden of ["expected_state_digest","settlement_line_id","reservation_release_ids","textarea aria-label=\"JSON"])expect(html).not.toContain(hidden);
    expect(html).not.toContain("按本次完整预览生成审批来源");
  });
  it("完整候选中文呈现精确最终余额，但不显示state digest",()=>{
    const html=renderToStaticMarkup(createElement(PurposePreviewValues,{preview}));
    expect(html).toContain("9007199254740993.01");expect(html).toContain("整批最终金融下限");expect(html).not.toContain("PRIVATE-STATE-DIGEST");
  });
});
