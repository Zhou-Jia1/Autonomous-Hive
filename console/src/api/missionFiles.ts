import type { HiveApi, Mission } from './hiveApi';

// Match the existing task-input UI and the backend's per-file limit.
export const MAX_FILES = 20;
export const MAX_FILE_BYTES = 100_000_000;
export const MAX_TOTAL_BYTES = 200_000_000;

export function validateFiles(files: readonly File[]) {
  if (files.length > MAX_FILES) throw new Error('Attach up to 20 files at a time.');
  const large = files.find(file=>file.size>MAX_FILE_BYTES);
  if (large) throw new Error(`“${large.name}” exceeds the 100 MB file limit.`);
  if (files.reduce((n,file)=>n+file.size,0)>MAX_TOTAL_BYTES) throw new Error('Attachments must total 200 MB or less.');
}

export function addFiles(current: readonly File[], incoming: readonly File[]): File[] {
  const next = [...current];
  for (const file of incoming) {
    if (!next.some(v=>v.name===file.name && v.size===file.size && v.lastModified===file.lastModified)) next.push(file);
  }
  validateFiles(next);
  return next;
}

export interface UploadProgress {
  phase: 'preparing' | 'uploading' | 'starting' | 'done';
  completed: number;
  total: number;
  name?: string;
}

type UploadApi = Pick<HiveApi,'providers'|'grants'|'createMission'|'mission'|'materials'|'uploadMaterial'|'controlMission'>;

/** A paused task and per-file checkpoints survive retries within the open composer. */
export class MissionFiles {
  taskId: string | null = null;
  phase: UploadProgress['phase'] = 'preparing';
  private readonly uploaded = new Set<number>();
  private uncertain: number | null = null;
  private resumeRequested = false;
  private running = false;

  constructor(private api: UploadApi, readonly text: string, readonly files: readonly File[]) {}

  async run(progress: (state: UploadProgress)=>void): Promise<Mission> {
    if (this.running) throw new Error('Files are uploading. Wait for the current upload to finish.');
    this.running = true;
    const report = (phase: UploadProgress['phase'],name?: string) => {
      this.phase = phase;
      progress({phase,name,completed:this.uploaded.size,total:this.files.length});
    };
    try {
      validateFiles(this.files);
      if (!this.files.length) throw new Error('Choose a file first.');
      if (!this.taskId) {
        report('preparing');
        const [providers,grants] = await Promise.all([this.api.providers(),this.api.grants()]);
        if (!providers.some(p=>p.enabled)) throw new Error('Enable a model connection under Settings → Models.');
        const grant = grants.filter(g=>!g.revoked && (g.expires_at===null || g.expires_at*1000>Date.now()))
          .sort((a,b)=>(b.created_at ?? '').localeCompare(a.created_at ?? '') || b.id.localeCompare(a.id))[0];
        if (!grant) throw new Error('Create a valid execution grant in Settings → Authorization.');
        if (!['materials.list','materials.copy'].every(name=>grant.tools.some(t=>t==='*' || t===name || (t.endsWith('.*') && name.startsWith(t.slice(0,-1)))))) {
          throw new Error('This grant cannot read attachments. Enable viewing and copying task attachments in Settings → Authorization.');
        }
        const goal = this.text.trim().replace(/\s+/g,' ');
        if (!goal) throw new Error('Enter an objective.');
        const task = await this.api.createMission({title:goal.slice(0,120),goal,mode:'colony',priority:5,grant_id:grant.id,max_steps:160,start_paused:true});
        this.taskId = task.id;
      }
      const task = await this.api.mission(this.taskId);
      if (['cancelled','failed'].includes(task.status)) throw new Error('The staged task was cancelled or failed. Check its details.');
      if (task.status!=='paused') {
        if (this.resumeRequested && this.uploaded.size===this.files.length) { report('done'); return task; }
        throw new Error('The task changed. Check its attachments before resubmitting to avoid duplicates.');
      }
      if (this.uncertain!==null) {
        // A lost response may still have committed an immutable file on the server.
        const index = this.uncertain;
        const file = this.files[index];
        const existing = (await this.api.materials(this.taskId)).filter(m=>m.name===file.name && m.bytes===file.size);
        if (existing.length) {
          const digest = await crypto.subtle.digest('SHA-256',await file.arrayBuffer());
          const hash = [...new Uint8Array(digest)].map(b=>b.toString(16).padStart(2,'0')).join('');
          if (existing.some(m=>m.sha256===hash)) this.uploaded.add(index);
        }
        this.uncertain = null;
      }
      for (const [index,file] of this.files.entries()) {
        if (this.uploaded.has(index)) continue;
        report('uploading',file.name);
        try { await this.api.uploadMaterial(this.taskId,file); }
        catch (err) { this.uncertain=index; throw err; }
        this.uploaded.add(index);
        report('uploading',file.name);
      }
      report('starting');
      this.resumeRequested=true;
      const started = await this.api.controlMission(this.taskId,'resume');
      report('done');
      return started;
    } finally { this.running=false; }
  }

  async cancel() {
    if (this.running) throw new Error('Wait for the upload to finish.');
    if (this.taskId) await this.api.controlMission(this.taskId,'cancel');
  }
}
