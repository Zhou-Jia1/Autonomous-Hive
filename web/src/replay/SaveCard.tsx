import { useState } from 'react';
import { Download } from 'lucide-react';
import { heading, label, tone } from './labels';
import { hex, points, sigils } from './shapes';
import { viewAt } from './model';
import type { Lang, Story } from './model';

const colors = { amber: '#ffc15c', mint: '#69e6b5', coral: '#ff917e', ice: '#80cafa' };

/** Prepare only the visible prefix for a raster export. No future votes, ids, URLs or raw documents. */
export function cardContents(data: Story, index: number, lang: Lang, sample: boolean) {
  const { current, candidate, previous, votes, supporters, workers } = viewAt(data.frames, index);
  const zh = lang === 'zh';
  const sections: Array<{ title: string; text: string; color: string }> = [];
  if (previous) sections.push({
    title: (zh ? '修订前' : 'Earlier') + '   V'+previous.revision+'   /   '+previous.worker,
    text: previous.summary, color: '#b4bfca',
  });
  if (candidate) sections.push({
    title: (zh ? '提案' : 'Proposal') + '   V'+candidate.revision+'   /   '+candidate.worker,
    text: candidate.summary, color: colors.amber,
  });
  if (current.kind === 'critique') sections.push({
    title: label(current.stance,lang)+'   /   '+current.worker,
    text: [current.summary, ...current.issues].join(' '), color: colors[tone(current)],
  });
  if (current.kind === 'decision' && votes.length) {
    const key = current.outcome === 'approved' ? 'support' : 'refute';
    const example = votes.find(v => v.frame.stance === key)?.frame;
    if (example) sections.push({
      title: (zh ? '评审摘录' : 'Review excerpt')+'   /   '+example.worker,
      text: example.summary, color: colors[tone(example)],
    });
  }
  if (!sections.length && 'summary' in current) sections.push({
    title: 'worker' in current ? label(current.caste,lang)+'   /   '+current.worker : zh ? '目标' : 'Goal',
    text: current.summary, color: colors[tone(current)],
  });
  const selected = workers.length <= points.length ? workers :
    [...workers].sort((a, b) => b.last-a.last).slice(0,points.length).reverse();
  return {
    title: data.task.title, heading: heading(current,lang), step: index+1, sections,
    source: sample ? zh ? '脚本演练' : 'SCRIPTED EXAMPLE' : zh ? '任务快照' : 'MISSION SNAPSHOT',
    accent: colors[tone(current)], lang,
    version: 'revision' in current ? 'V'+current.revision : 'HIVE',
    workers: selected.map(worker => ({
      name: worker.name, caste: worker.caste, active: worker.last === index ||
        (current.kind === 'decision' && votes.some(v => v.frame.worker === worker.name)),
    })),
    counts: candidate ? [
      [zh ? '支持' : 'Support', supporters, colors.mint],
      [zh ? '反对' : 'Objections', votes.length - supporters, colors.coral],
      [zh ? '所需支持' : 'Quorum', candidate.quorum, colors.amber],
    ] as const : undefined,
    trace: data.frames.slice(Math.max(0,index-31), index+1).map(f => colors[tone(f)]),
    workerCount: workers.length,
  };
}

type Card = ReturnType<typeof cardContents>;
const light = '#f4f5f6', muted = '#abb5c0';
function drawCard(canvas: HTMLCanvasElement, data: Card) {
  canvas.width = 1600; canvas.height = 900;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('canvas-unavailable');
  const zh = data.lang === 'zh';
  const text = (str: string, x: number, y: number, size: number, color: string,
      maxWidth: number, lines = 1, weight = 500, center = false) => {
    ctx.font = weight+' '+size+'px system-ui, "Microsoft YaHei", "PingFang SC", sans-serif';
    ctx.fillStyle = color;
    ctx.textAlign = center ? 'center' : 'left';
    const chars = Array.from(str.replace(/\s+/g,' ').trim());
    let start = 0;
    for (let line = 0; line < lines && start < chars.length; line++) {
      let end = start + 1;
      while (end < chars.length && ctx.measureText(chars.slice(start,end+1).join('')).width <= maxWidth) end++;
      if (end < chars.length && !zh && line < lines-1) {
        const space = chars.slice(start,end).lastIndexOf(' ');
        if (space > 0) end = start + space + 1;
      }
      if (zh && end < chars.length && line < lines-1) {
        const preferred = chars.slice(start,end).lastIndexOf('。');
        if (preferred > (end-start)*.48) end = start + preferred + 1;
        while (end > start+1 && '，。！？、）》；'.includes(chars[end])) end--;
      }
      let s = chars.slice(start,end).join('').trim();
      if (line === lines-1 && end < chars.length) {
        while (s && ctx.measureText(s+'…').width > maxWidth) s = Array.from(s).slice(0,-1).join('');
        if (!zh && s.lastIndexOf(' ') > s.length*.7) s = s.slice(0,s.lastIndexOf(' '));
        s += '…';
      }
      ctx.fillText(s,x,y + line*size*1.38);
      start = end;
    }
  };
  const polygon = (x: number, y: number, scale: number, color: string, fill: string, width = 1) => {
    ctx.save(); ctx.translate(x,y); ctx.scale(scale,scale);
    const path = new Path2D(hex);
    ctx.fillStyle = fill; ctx.fill(path);
    ctx.strokeStyle = color; ctx.lineWidth = width/scale; ctx.stroke(path);
    ctx.restore();
  };
  const bar = (x: number, y: number, w: number, h = 1, color = '#313b46') => {
    ctx.fillStyle = color; ctx.fillRect(x,y,w,h);
  };
  const accent = data.accent;
  bar(0,0,1600,900,'#0e1319');
  const glow = ctx.createRadialGradient(1186,438,0,1186,438,530);
  glow.addColorStop(0,accent+'35'); glow.addColorStop(1,accent+'00');
  ctx.fillStyle = glow; ctx.fillRect(0,0,1600,900);
  polygon(95,75,1,colors.amber,'#171d23',3); polygon(95,75,.46,colors.amber,colors.amber);
  text('H I V E',145,88,36,light,180,1,750);
  text(zh ? '任务复盘' : 'Mission replay',312,85,27,muted,300);
  text(data.source,1110,84,24,colors.amber,260,1,600);
  text('STEP  '+String(data.step).padStart(2,'0'),1390,84,24,muted,168,1,600);
  bar(70,128,1460);
  text(data.heading,70,224,62,accent,724,1,700);
  text(data.title,70,287,34,light,718,1,600);
  data.sections.forEach((section,i) => {
    const y = 353 + i*145;
    bar(72,y-18,4,102,section.color);
    text(section.title,98,y,23,section.color,678,1,600);
    text(section.text,98,y+47,27,light,680,2);
  });
  ctx.save();
  ctx.translate(1178,421); ctx.scale(1.8,1.8);
  ctx.setLineDash([1,4]);
  for (const r of [72,106,176]) {
    ctx.beginPath(); ctx.arc(0,0,r,0,Math.PI*2); ctx.strokeStyle=accent+'65'; ctx.lineWidth=.8; ctx.stroke();
  }
  ctx.setLineDash([]);
  points.forEach(([x,y],i) => {
    const worker = data.workers[i];
    ctx.strokeStyle = worker?.active ? accent : worker ? '#65717d' : '#35404a';
    ctx.lineWidth = worker?.active ? 1.6 : .8;
    ctx.beginPath(); ctx.moveTo(0,0); ctx.lineTo(x,y); ctx.stroke();
    if (!worker) { polygon(x,y,.55,'#38424c','#131a21'); return; }
    const color = worker.active ? accent : muted;
    polygon(x,y,1,color,'#18212b',worker.active ? 1.8 : 1);
    ctx.save(); ctx.translate(x,y);
    ctx.lineWidth = 1.8; ctx.lineCap='round'; ctx.lineJoin='round'; ctx.strokeStyle = color;
    ctx.stroke(new Path2D(Object.hasOwn(sigils,worker.caste) ? sigils[worker.caste] : sigils.forager));
    ctx.restore();
    text(worker.name,x,y+44,13,color,80,1,600,true);
  });
  polygon(0,0,1.93,accent+'65','#161d24');
  polygon(0,0,1.66,accent,'#151c22',1.3);
  text(data.version,0,7,19,accent,71,1,700,true);
  ctx.restore();
  if (data.counts) {
    data.counts.forEach(([name,value,color],i) => {
      text(String(value),974+i*200,715,40,color,176,1,650,true);
      text(name,974+i*200,751,22,muted,176,1,500,true);
    });
  }
  bar(70,795,1460);
  text('AUTONOMOUS HIVE',70,857,22,muted,288,1,700);
  data.trace.forEach((color,i) => bar(395+i*29,840,21,7,color));
  text((zh ? '参与工蜂  ' : 'Workers  ')+data.workerCount,1340,856,22,muted,210);
}

export function SaveCard({ data, position, lang, sample }: { data: Story; position: number; lang: Lang; sample: boolean }) {
  const [error,setError] = useState(false);
  const zh = lang === 'zh';
  const save = () => {
    setError(false);
    try {
      const canvas = document.createElement('canvas');
      drawCard(canvas,cardContents(data,position,lang,sample));
      canvas.toBlob(blob => {
        if (!blob) { setError(true); return; }
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'Hive-replay-'+(sample ? 'demo-' : '')+lang+'-'+(position+1)+'.png';
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(url), 5000);
      },'image/png');
    } catch { setError(true); }
  };
  return <button className="hr-save" onClick={save} title={zh ? '包含当前任务标题、工蜂署名和摘要，仅保存到本机' :
    'Saves title, worker handles and excerpts to this device'}><Download/>
    {error ? zh ? '保存失败，点此重试' : 'Export failed, retry' : zh ? '保存复盘卡' : 'Save PNG'}
  </button>;
}
