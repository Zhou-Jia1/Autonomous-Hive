import {spawnSync} from "node:child_process";
import {createRequire} from "node:module";
import {mkdtempSync,readFileSync,realpathSync,rmSync,writeFileSync,mkdirSync} from "node:fs";
import {tmpdir} from "node:os";
import {join,resolve,dirname,basename} from "node:path";
import {fileURLToPath} from "node:url";
import {it,expect} from "vitest";
it("正式Entry实际删除视图：失效选择不再发旧ID，远端404清来源但保留调整入口",()=>{
 const tests=dirname(fileURLToPath(import.meta.url)),root=resolve(tests,"../.."),temporary=realpathSync(tmpdir()),directory=mkdtempSync(join(temporary,"hive-workviews-selection-")),output=join(directory,"evidence.json");
 try{const child=spawnSync(process.execPath,[join(tests,"helpers/workviews-selection.cjs"),"--source",root,"--output",output,"--typescript",createRequire(import.meta.url).resolve("typescript")],{cwd:root,encoding:"utf8",timeout:25_000,maxBuffer:2*1024*1024});
  if(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR){mkdirSync(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,{recursive:true});writeFileSync(join(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,`selection-${Date.now()}.log`),child.stdout+child.stderr);}
  expect(child.error,child.stderr).toBeUndefined();expect(child.status,child.stdout+child.stderr).toBe(0);const bytes=readFileSync(output),evidence=JSON.parse(bytes.toString());expect(evidence.paid_calls).toBe(0);
  for(const key of ["deleted_known_id_never_posted","actual_remote_404_keeps_adjustment_controls","explicit_apply_recovers"])expect(evidence[key]).toBe(true);
  if(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR)writeFileSync(join(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,`selection-${Date.now()}.json`),bytes);
 }finally{const target=realpathSync(directory);if(dirname(target)!==temporary||!basename(target).startsWith("hive-workviews-selection-"))throw new Error("Unsafe test cleanup target");rmSync(target,{recursive:true,force:true});}
},30_000);
