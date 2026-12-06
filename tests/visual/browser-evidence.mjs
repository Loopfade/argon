// Diagnostic capture is opt-in, independent from assertions and verdicts.
import {mkdir, writeFile} from 'node:fs/promises';
import {join} from 'node:path';

export async function attachEvidence(browser, output) {
  if (!output || process.env.ARGON_RECORD_EVIDENCE !== '1') return;
  const dir=join(output,'recording');
  await mkdir(dir,{recursive:true});
  const contexts=new Map(), events=[];
  let serial=0;
  const note=(kind,status,fields={})=>{
    events.push({kind,status,at:new Date().toISOString(),...fields});
  };
  const safe=async(kind,fn)=>{
    try {return await fn()} catch(e){note(kind,'MISSING',{reason:String(e).slice(0,200)});}
  };
  const options=o=>({...o,recordVideo:{dir,size:{width:720,height:540}}});
  const createContext=browser.newContext.bind(browser);
  const closeBrowser=browser.close.bind(browser);
  async function register(ctx){
    if(contexts.has(ctx))return ctx;
    const id=++serial, pageIds=new Map();
    contexts.set(ctx,id);
    let next=0, closing=false;
    const page=p=>{
      if(pageIds.has(p))return;
      const pid=++next;
      pageIds.set(p,pid);
      p.on('pageerror',e=>note('pageerror','OBSERVED',{context:id,page:pid,message:String(e).slice(0,500)}));
      p.on('console',m=>{if(['warning','error'].includes(m.type()))note('console','OBSERVED',{context:id,page:pid,level:m.type(),message:m.text().slice(0,500)});});
      p.on('requestfailed',r=>note('requestfailed','OBSERVED',{context:id,page:pid,error:r.failure()?.errorText||'unknown'}));
    };
    ctx.on('page',page);
    for(const p of ctx.pages())page(p);
    let tracing=false;
    await safe('trace',async()=>{await ctx.tracing.start({screenshots:true,snapshots:true,sources:false});tracing=true;});
    const close=ctx.close.bind(ctx);
    ctx.close=async(...args)=>{
      if(closing)return;
      closing=true;
      for(const p of ctx.pages()){
        const prefix='context-'+id+'-page-'+pageIds.get(p);
        if(!p.isClosed()){
          await safe('screenshot',async()=>{await p.screenshot({path:join(dir,prefix+'.png'),timeout:5000});note('screenshot','SAVED',{file:prefix+'.png'});});
          await safe('dom',async()=>{await writeFile(join(dir,prefix+'.html'),await p.content());note('dom','SAVED',{file:prefix+'.html'});});
        }
      }
      if(tracing)await safe('trace',async()=>{const file='context-'+id+'.zip';await ctx.tracing.stop({path:join(dir,file)});note('trace','SAVED',{file});});
      try {await close(...args);} finally {
        for(const [p,pid] of pageIds)await safe('video',async()=>{
          const video=p.video();
          if(!video)throw Error('No video');
          const file='context-'+id+'-page-'+pid+'.webm';
          await video.saveAs(join(dir,file));note('video','SAVED',{file});
          await video.delete();
        });
        contexts.delete(ctx);
        await safe('manifest',()=>writeFile(join(dir,'capture.json'),JSON.stringify(events,null,2)+'\n'));
      }
    };
    return ctx;
  }
  browser.newContext=async(o={})=>register(await createContext(options(o)));
  // newPage convenience API also needs recording before its first navigation.
  browser.newPage=async(o={})=>{const ctx=await browser.newContext(o);return ctx.newPage();};
  browser.close=async(...args)=>{
    try {for(const ctx of [...contexts.keys()])await safe('context',()=>ctx.close());}
    finally {await safe('manifest',()=>writeFile(join(dir,'capture.json'),JSON.stringify(events,null,2)+'\n'));await closeBrowser(...args);}
  };
}
