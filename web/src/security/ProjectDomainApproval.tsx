import { Notice } from "./components";

export function ProjectGrantSummary({ domains, editable = false }: { domains: string[]; editable?: boolean }) {
  return <Notice>{domains.length ? <><strong>当前授权域名</strong>　{domains.join("、")}</>
    : <>所选授权的域名列表为空。{editable ? "请选择覆盖目标的已有授权。" : "可以保存草稿，或选择覆盖目标的已有授权。"}</>}</Notice>;
}
