"use strict";
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const test=require("node:test");
const vm=require("node:vm");
const source=fs.readFileSync(path.join(__dirname,"../app/web/static/workspace.js"),"utf8");
function launch(){
  const window={};vm.runInNewContext(source,{window,AbortController,Map,JSON,URL});return window.ObsidianUI;
}
test("workspace query gate cancels previous request and rejects late result",()=>{
  const ui=launch(),gate=ui.requestGate(),first=gate.begin(),second=gate.begin();
  assert.equal(first.signal.aborted,true);assert.equal(first.current(),false);
  assert.equal(second.current(),true);gate.cancel();
  assert.equal(second.signal.aborted,true);assert.equal(second.current(),false);
});
test("workspace draft snapshot never treats text typed during save as committed",()=>{
  const ui=launch(),field={value:"old",type:"text",isConnected:true};
  ui.track(field);field.value="submitted";const snap=ui.snapshot([field]);
  field.value="new draft";ui.saved(snap);assert.equal(ui.hasDraft(),true);
  field.value="submitted";assert.equal(ui.hasDraft(),false);
  field.value="edited";field.isConnected=false;assert.equal(ui.hasDraft(),false);
});
test("workspace checkbox changes participate in unsaved guard",()=>{
  const ui=launch(),checkbox={checked:false,type:"checkbox",isConnected:true};
  ui.track(checkbox);checkbox.checked=true;assert.equal(ui.hasDraft(),true);
  ui.saved(ui.snapshot([checkbox]));assert.equal(ui.hasDraft(),false);
});
