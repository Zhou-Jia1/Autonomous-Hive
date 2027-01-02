import {spawnSync} from "node:child_process";
import {createRequire} from "node:module";
import {mkdtempSync,readFileSync,realpathSync,rmSync,writeFileSync,mkdirSync} from "node:fs";
import {tmpdir} from "node:os";
import {join,resolve,dirname,basename} from "node:path";
import {fileURLToPath} from "node:url";
import {it,expect} from "vitest";
it("正式Entry实际组件：条件分页取消、409重建、三头身份、旧设置403与unknown隔离",()=>{
 const tests=dirname(fileURLToPath(import.meta.url)),root=resolve(tests,"../.."),temporary=realpathSync(tmpdir()),directory=mkdtempSync(join(temporary,"hive-workviews-component-")),output=join(directory,"evidence.json");
 try{const child=spawnSync(process.execPath,[join(tests,"helpers/workviews-component.cjs"),"--source",root,"--output",output,"--typescript",createRequire(import.meta.url).resolve("typescript")],{cwd:root,encoding:"utf8",timeout:25_000,maxBuffer:2*1024*1024});
  if(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR){mkdirSync(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,{recursive:true});writeFileSync(join(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,`component-${Date.now()}.log`),child.stdout+child.stderr);}
  expect(child.error,child.stderr).toBeUndefined();expect(child.status,child.stdout+child.stderr).toBe(0);const bytes=readFileSync(output),evidence=JSON.parse(bytes.toString());expect(evidence.paid_calls).toBe(0);expect(evidence.production_no_legacy_list).toBe(true);
  for(const key of ["old_page_aborted","stale_page_hidden","new_owner_survived_old_403","current_denied_cleared","old_unknown_body_preserved","old_priority_403_keeps_new_query","old_notification_403_keeps_new_query","same_owner_identity_409_clears_body_settings","identity_epoch_pending_partition","all_saved_view_controls_executed","unknown_same_body_key_replay","current_settings_not_replaced_by_historical_receipt","cas_conflict_no_overwrite"])expect(evidence[key]).toBe(true);
  if(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR)writeFileSync(join(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,`component-${Date.now()}.json`),bytes);
 }finally{const target=realpathSync(directory);if(dirname(target)!==temporary||!basename(target).startsWith("hive-workviews-component-"))throw new Error("Unsafe test cleanup target");rmSync(target,{recursive:true,force:true});}
},30_000);
