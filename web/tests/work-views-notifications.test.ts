import {spawnSync} from "node:child_process";
import {createRequire} from "node:module";
import {mkdtempSync,readFileSync,realpathSync,rmSync,writeFileSync,mkdirSync} from "node:fs";
import {tmpdir} from "node:os";
import {join,resolve,dirname,basename} from "node:path";
import {fileURLToPath} from "node:url";
import {it,expect} from "vitest";
it("正式Entry通知revision保持已加载窗口，第二页撤权和空页/重复游标严格重核",()=>{
 const tests=dirname(fileURLToPath(import.meta.url)),root=resolve(tests,"../.."),temporary=realpathSync(tmpdir()),directory=mkdtempSync(join(temporary,"hive-workviews-notifications-")),output=join(directory,"evidence.json");
 try{const child=spawnSync(process.execPath,[join(tests,"helpers/workviews-notifications.cjs"),"--source",root,"--output",output,"--typescript",createRequire(import.meta.url).resolve("typescript")],{cwd:root,encoding:"utf8",timeout:25_000,maxBuffer:2*1024*1024});
  if(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR){mkdirSync(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,{recursive:true});writeFileSync(join(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,`notifications-${Date.now()}.log`),child.stdout+child.stderr);}
  expect(child.error,child.stderr).toBeUndefined();expect(child.status,child.stdout+child.stderr).toBe(0);const bytes=readFileSync(output),evidence=JSON.parse(bytes.toString());expect(evidence.paid_calls).toBe(0);
  for(const key of ["periodic_preserves_loaded_window","second_page_acl_revocation_drops_cache","periodic_tick_does_not_cancel_active_refresh","empty_page_cursor_continues","repeated_cursor_fail_closed","current_deny_clears_settings_body"])expect(evidence[key]).toBe(true);
  if(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR)writeFileSync(join(process.env.HIVE_WORK_VIEWS_EVIDENCE_DIR,`notifications-${Date.now()}.json`),bytes);
 }finally{const target=realpathSync(directory);if(dirname(target)!==temporary||!basename(target).startsWith("hive-workviews-notifications-"))throw new Error("Unsafe test cleanup target");rmSync(target,{recursive:true,force:true});}
},30_000);
