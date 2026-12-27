// Local network compatibility for SearXNG/Firecrawl hosts using fake-IP DNS.
// Only 198.18.0.0/15 responses are replaced. The original SSRF guard still checks
// every resulting address and pins connections to those verified public IPs.
const dnsPromises=require('node:dns/promises');
function lookupWithPublicFallback(original,fetchDNS=fetch){
  return async function lookup(hostname,options={}){
    const opts=typeof options==='number'?{family:options}:(options||{});
    let addresses=await original(hostname,{...opts,all:true});
    if(addresses.length && addresses.every(a=>/^198\.(18|19)\./.test(a.address))){
      const response=await fetchDNS(`https://dns.google/resolve?name=${encodeURIComponent(hostname)}&type=A`,{signal:AbortSignal.timeout(6000)});
      if(!response.ok)throw new Error('Verified public DNS unavailable');
      const answers=(await response.json()).Answer||[];
      addresses=answers.filter(a=>a.type===1).map(a=>({address:a.data,family:4}));
      const {publicAddress}=await import('./mrkrsl_bridge.mjs');
      if(!addresses.length || addresses.some(a=>!publicAddress(a.address)))throw new Error('Verified DNS did not confirm a public destination');
    }
    if(opts.family)addresses=addresses.filter(a=>a.family===opts.family);
    if(!addresses.length)throw new Error('No public address for requested family');
    return opts.all?addresses:addresses[0];
  };
}
module.exports={lookupWithPublicFallback};
if(process.env.HIVE_PUBLIC_DNS_FALLBACK==='1'){
  dnsPromises.lookup=lookupWithPublicFallback(dnsPromises.lookup.bind(dnsPromises));
  require('node:module').syncBuiltinESMExports();
}
