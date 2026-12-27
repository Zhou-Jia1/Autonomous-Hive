import {test} from 'node:test';
import assert from 'node:assert/strict';
import {publicAddress,checkedLookup} from './mrkrsl_bridge.mjs';
test('page requests cannot reach local, metadata, reserved or IPv4-mapped networks',()=>{
  for(const address of ['127.0.0.1','10.0.0.1','169.254.169.254','192.168.1.1','198.18.0.1','::1','::ffff:127.0.0.1','2001:db8::1','fc00::1']){
    assert.equal(publicAddress(address),false,address);
  }
  for(const address of ['8.8.8.8','1.1.1.1','2606:4700:4700::1111']) assert.equal(publicAddress(address),true,address);
});
test('checked DNS lookup rejects private addresses before connecting',async()=>{
  await assert.rejects(new Promise((resolve,reject)=>checkedLookup('127.0.0.1',{all:true},(error,result)=>error?reject(error):resolve(result))),/Private destination/);
});
