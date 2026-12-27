const {test}=require('node:test');
const assert=require('node:assert/strict');
test('synthetic DNS falls back to verified public DNS, preserving lookup shape',async()=>{
  const {lookupWithPublicFallback}=require('./dns-compat.cjs');
  const lookup=lookupWithPublicFallback(async()=>[{address:'198.18.0.2',family:4}],async()=>({ok:true,json:async()=>({Answer:[{type:1,data:'8.8.8.8'}]})}));
  assert.deepEqual(await lookup('example.com',{all:true}),[{address:'8.8.8.8',family:4}]);
  assert.deepEqual(await lookup('example.com'),{address:'8.8.8.8',family:4});
});
test('real private DNS is never replaced or allowed as public',async()=>{
  const {lookupWithPublicFallback}=require('./dns-compat.cjs');
  const lookup=lookupWithPublicFallback(async()=>[{address:'127.0.0.1',family:4}],async()=>assert.fail('Private DNS must not be replaced'));
  assert.deepEqual(await lookup('internal.example',{all:true}),[{address:'127.0.0.1',family:4}]);
  const unsafe=lookupWithPublicFallback(async()=>[{address:'198.18.0.2',family:4}],async()=>({ok:true,json:async()=>({Answer:[{type:1,data:'169.254.169.254'}]})}));
  await assert.rejects(unsafe('example.com'),/public/);
});
