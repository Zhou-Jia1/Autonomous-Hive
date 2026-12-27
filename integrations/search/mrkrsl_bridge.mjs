// Fixed, loopback-only adapter for the pinned mrkrsl/web-search-mcp core.
// No arbitrary commands, files, browser actions or credentials from callers.
import http from 'node:http';
import https from 'node:https';
import dns from 'node:dns';
import { BlockList, isIP } from 'node:net';
import { timingSafeEqual } from 'node:crypto';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const blocked = new BlockList();
for (const [network, bits] of [
  ['0.0.0.0',8],['10.0.0.0',8],['100.64.0.0',10],['127.0.0.0',8],
  ['169.254.0.0',16],['172.16.0.0',12],['192.0.0.0',24],['192.0.2.0',24],
  ['192.168.0.0',16],['198.18.0.0',15],['198.51.100.0',24],['203.0.113.0',24],
  ['224.0.0.0',4],['240.0.0.0',4],
]) blocked.addSubnet(network,bits,'ipv4');
for (const [network,bits] of [['2001:db8::',32],['2001::',32],['2001:10::',28],['2001:20::',28],['2002::',16]]) {
  blocked.addSubnet(network,bits,'ipv6');
}
const v6Global = new BlockList(); v6Global.addSubnet('2000::',3,'ipv6');
export function publicAddress(address) {
  if (isIP(address) === 4) return !blocked.check(address,'ipv4');
  return isIP(address) === 6 && v6Global.check(address,'ipv6') && !blocked.check(address,'ipv6');
}
function publicTarget(value) {
  const url = new URL(value);
  const host = url.hostname.replace(/^\[|\]$/g,'').toLowerCase();
  if (!['http:','https:'].includes(url.protocol) || url.username || url.password ||
      host === 'localhost' || /\.(local|localhost|internal)$/.test(host) || (isIP(host) && !publicAddress(host))) {
    throw new Error('Public HTTP(S) page required');
  }
  return url;
}
export function checkedLookup(hostname, options, callback) {
  dns.lookup(hostname,{all:true},async (error, addresses) => {
    try {
      if (error) throw error;
      // Match Hive's existing support for benchmark-range synthetic DNS proxies.
      if (addresses.length && addresses.every(a => /^198\.(18|19)\./.test(a.address))) {
        const result = await fetch(`https://dns.google/resolve?name=${encodeURIComponent(hostname)}&type=A`,
          {signal:AbortSignal.timeout(6000)});
        if (!result.ok) throw new Error('Public DNS unavailable');
        addresses = ((await result.json()).Answer || []).filter(a=>a.type===1).map(a=>({address:a.data,family:4}));
      }
      if (!addresses.length || addresses.some(a=>!publicAddress(a.address))) throw new Error('Private destination refused');
      const candidates = options.family ? addresses.filter(a=>a.family===options.family) : addresses;
      if (!candidates.length) throw new Error('No public address for this family');
      if (options.all) callback(null,candidates);
      else callback(null,candidates[0].address,candidates[0].family);
    } catch (failure) { callback(failure); }
  });
}

export async function startBridge(repo, port=8898, token=process.env.HIVE_SEARCH_BRIDGE_KEY) {
  if (!token || token.length < 32) throw new Error('Private bridge key required');
  const require = createRequire(path.join(repo,'package.json'));
  const axios = require('axios').default;
  const {SearchEngine} = await import(pathToFileURL(path.join(repo,'dist/search-engine.js')));
  const {EnhancedContentExtractor} = await import(pathToFileURL(path.join(repo,'dist/enhanced-content-extractor.js')));
  const engine = new SearchEngine();
  const extractor = new EnhancedContentExtractor();
  const httpAgent = new http.Agent({lookup:checkedLookup});
  const httpsAgent = new https.Agent({lookup:checkedLookup});
  let active = 0;
  const server = http.createServer(async (request,response) => {
    function send(status, data) { response.writeHead(status,{'Content-Type':'application/json; charset=utf-8'}); response.end(JSON.stringify(data)); }
    if (request.method === 'GET' && request.url === '/health') { send(200,{status:'ok',active}); return; }
    const received = Buffer.from(request.headers.authorization || '');
    const expected = Buffer.from(`Bearer ${token}`);
    if (received.length !== expected.length || !timingSafeEqual(received,expected)) {send(401,{error:'Authentication required'});return;}
    if (request.method !== 'POST' || !['/search','/read'].includes(request.url)) {send(404,{error:'Unknown operation'});return;}
    if (active >= 2) {send(429,{error:'Browser capacity busy; try another source'});return;}
    active++;
    try {
      let body='',size=0;
      for await (const chunk of request) {size+=chunk.length;if(size>16384)throw new Error('Request too large');body+=chunk;}
      const args = JSON.parse(body);
      if (request.url === '/search') {
        if (typeof args.query !== 'string' || !args.query.trim() || args.query.length>2200) throw new Error('Invalid query');
        const result = await engine.search({query:args.query,numResults:Math.min(20,Math.max(1,Number(args.max_results)||5)),timeout:18000});
        send(200,{engine:result.engine,results:result.results.map(r=>({title:r.title,url:r.url,snippet:r.description||r.contentPreview||''}))});
      } else {
        const url=publicTarget(args.url);
        const result=await axios.get(url.href,{timeout:18000,maxRedirects:5,maxContentLength:5000000,
          proxy:false,httpAgent,httpsAgent,responseType:'text',headers:{'User-Agent':'HivePublicReader/1.0'},
          beforeRedirect:options=>{publicTarget(`${options.protocol}//${options.hostname}${options.path}`);},
        });
        const finalUrl = result.request?.res?.responseUrl || url.href;
        publicTarget(finalUrl);
        const content=extractor.parseContent(result.data);
        if(!content.trim())throw new Error('Empty source page');
        // This adapter uses the project's static cleaner. Firecrawl handles rendered pages.
        send(200,{url:finalUrl,title:url.href,content:content.slice(0,200000),engine:'mrkrsl/static'});
      }
    } catch(error) {send(502,{error:error.response?.status?`HTTP ${error.response.status}`:error.name});}
    finally {active--;}
  });
  server.headersTimeout=5000;server.requestTimeout=30000;
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(port,'127.0.0.1',resolve);});
  async function close(){server.close();httpAgent.destroy();httpsAgent.destroy();await engine.closeAll();await extractor.closeAll();}
  process.once('SIGTERM',()=>close().finally(()=>process.exit(0)));
  process.once('SIGINT',()=>close().finally(()=>process.exit(0)));
  return {server,close};
}
if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const [, ,repo,port] = process.argv;
  startBridge(path.resolve(repo),Number(port)||8898).catch(error=>{console.error(error.message);process.exit(1);});
}
