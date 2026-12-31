import { afterEach, describe, expect, it, vi } from 'vitest';
import { HiveApi } from '../src/api/hiveApi';
import { addFiles, MissionFiles, validateFiles } from '../src/api/missionFiles';

function setup() {
  let status='paused';
  const materials: {id:string;name:string;bytes:number;sha256:string}[]=[];
  const api = {
    providers:vi.fn(async()=>[{enabled:true}]),
    grants:vi.fn(async()=>[{id:'active',created_at:'2026-11-09',expires_at:null,revoked:false,tools:['materials.*']}]),
    createMission:vi.fn(async()=>({id:'mission',status:'paused'})),
    mission:vi.fn(async()=>({id:'mission',status})),
    materials:vi.fn(async()=>materials),
    uploadMaterial:vi.fn(async(_id:string,file:File)=>({id:file.name,name:file.name,bytes:file.size,sha256:''})),
    controlMission:vi.fn(async(_id:string,action:string)=>{status=action==='resume' ? 'queued' : 'cancelled';return {id:'mission',status};}),
  };
  const file = (name:string,text='test')=>new File([text],name,{lastModified:123});
  const make = (files:File[],text='Analyze these attachments')=>new MissionFiles(api as unknown as HiveApi,text,files);
  return {api,materials,make,file,setStatus:(value:string)=>{status=value;}};
}

afterEach(()=>vi.unstubAllGlobals());

describe('mission attachment staging',()=>{
  it('creates a paused mission and resumes only after all uploads succeed',async()=>{
    const {api,make,file}=setup();
    const flow=make([file('a.csv'),file('b.txt')],'Weather');
    await flow.run(()=>{});
    expect(api.createMission).toHaveBeenCalledWith(expect.objectContaining({start_paused:true,mode:'colony',grant_id:'active',goal:'Weather',title:'Weather'}));
    expect(api.uploadMaterial).toHaveBeenCalledTimes(2);
    expect(api.controlMission).toHaveBeenCalledWith('mission','resume');
    expect(api.controlMission.mock.invocationCallOrder[0]).toBeGreaterThan(api.uploadMaterial.mock.invocationCallOrder[1]);
  });

  it('keeps an incomplete mission paused and retries only the failed file',async()=>{
    const {api,make,file}=setup();
    api.uploadMaterial.mockImplementationOnce(async(_id,f)=>({id:f.name,name:f.name,bytes:f.size,sha256:''})).mockRejectedValueOnce(new Error('network unavailable'));
    const flow=make([file('a.txt'),file('b.txt')]);
    await expect(flow.run(()=>{})).rejects.toThrow('network unavailable');
    expect(api.controlMission).not.toHaveBeenCalled();
    expect(flow.taskId).toBe('mission');
    await flow.run(()=>{});
    expect(api.createMission).toHaveBeenCalledTimes(1);
    expect(api.uploadMaterial.mock.calls.map(call=>call[1].name)).toEqual(['a.txt','b.txt','b.txt']);
    expect(api.controlMission).toHaveBeenCalledTimes(1);
  });

  it('reconciles a committed upload after a lost response using its SHA-256',async()=>{
    const {api,materials,make,file}=setup();
    const input=file('source.txt','hello');
    materials.push({id:'already-saved',name:input.name,bytes:input.size,sha256:'2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824'});
    api.uploadMaterial.mockRejectedValueOnce(new Error('lost response'));
    const flow=make([input]);
    await expect(flow.run(()=>{})).rejects.toThrow();
    await flow.run(()=>{});
    expect(api.uploadMaterial).toHaveBeenCalledTimes(1);
    expect(api.controlMission).toHaveBeenCalledWith('mission','resume');
  });

  it('confirms an uncertain resume without resuming or uploading twice',async()=>{
    const {api,make,file,setStatus}=setup();
    api.controlMission.mockImplementationOnce(async()=>{setStatus('running');throw new Error('lost response');});
    const flow=make([file('a.txt')]);
    await expect(flow.run(()=>{})).rejects.toThrow();
    expect((await flow.run(()=>{})).status).toBe('running');
    expect(api.controlMission).toHaveBeenCalledTimes(1);
    expect(api.uploadMaterial).toHaveBeenCalledTimes(1);
  });

  it('rejects a revoked authorization before creating any task',async()=>{
    const {api,make,file}=setup();
    api.grants.mockResolvedValueOnce([{id:'revoked',created_at:'2026-11-09',expires_at:null,revoked:true,tools:['*']}]);
    await expect(make([file('a.txt')]).run(()=>{})).rejects.toThrow('valid execution grant');
    expect(api.createMission).not.toHaveBeenCalled();
  });

  it('does not silently pick an older broader grant when the newest cannot read attachments',async()=>{
    const {api,make,file}=setup();
    api.grants.mockResolvedValueOnce([
      {id:'older',created_at:'2026-11-08',expires_at:null,revoked:false,tools:['*']},
      {id:'newer',created_at:'2026-11-09',expires_at:null,revoked:false,tools:['files.read']},
    ]);
    await expect(make([file('a.txt')]).run(()=>{})).rejects.toThrow('cannot read attachments');
    expect(api.createMission).not.toHaveBeenCalled();
  });

  it('validates size limits before calling the backend and keeps rejected selections unchanged',async()=>{
    const {api,make,file}=setup();
    const large={name:'too-big.zip',size:100_000_001} as File;
    await expect(make([large]).run(()=>{})).rejects.toThrow('100 MB');
    expect(api.providers).not.toHaveBeenCalled();
    const current=[file('ok.txt')];
    expect(()=>addFiles(current,[large])).toThrow();
    expect(current).toHaveLength(1);
    expect(addFiles(current,[current[0]])).toHaveLength(1);
    expect(()=>validateFiles(Array.from({length:21},()=>file('a.txt')))).toThrow('20');
    expect(()=>validateFiles(Array.from({length:3},()=>({name:'big.txt',size:90_000_000} as File)))).toThrow('200 MB');
  });

  it('sends real multipart data without setting a JSON content type',async()=>{
    const fetcher=vi.fn(async()=>new Response(JSON.stringify({id:'material'}),{status:200}));
    vi.stubGlobal('fetch',fetcher);
    await new HiveApi('').uploadMaterial('mission-id',new File(['hello'],'报告.txt'));
    const [url,options]=fetcher.mock.calls[0] as unknown as [string,RequestInit];
    expect(url).toBe('/api/tasks/mission-id/materials');
    expect(options.headers).toBeUndefined();
    expect(options.credentials).toBe('same-origin');
    expect(options.body).toBeInstanceOf(FormData);
    expect(((options.body as FormData).get('file') as File).name).toBe('报告.txt');
  });
});
