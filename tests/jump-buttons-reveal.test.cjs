// The jump buttons float over the transcript and show only while the reader
// scrolls (CCC-997). Set CCC_SHOT_DIR to keep phone screenshots.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const puppeteer=require('../require-puppeteer.js');
const {findChromePath}=require('../puppeteer-browser-config.js');
const app=require('./legacy-dashboard-source.cjs');
const css=fs.readFileSync(require.resolve('../static/app.css'),'utf8');
const cut=(a,b)=>app.slice(app.indexOf(a),app.indexOf(b,app.indexOf(a)));
const code=[
 cut('  const CONV_USER_MESSAGE_SELECTOR =','  function _syncSpeakerTools('),
 cut('  function updateConversationEndAffordance(','  function _conversationIsQuiet('),
 cut('  function attachConversationEndAffordance(','    // Floating speaker: reads the assistant turn')+'\nview._convEndAffordanceAttached=true;\n}',
].join('\n');
let browser;
before(async()=>{browser=await puppeteer.launch({executablePath:findChromePath(),args:['--no-sandbox']});});
after(async()=>{await browser?.close();});
async function open(width=390){
 const page=await browser.newPage();await page.setViewport({width,height:800});
 const turns=Array.from({length:12},(_,i)=>`<div class="event user_text" data-jsonl-line="${i+1}"><div class="user-msg">Request ${i+1}</div></div><div class="event assistant"><div class="assistant-text">${'<p>The reply stays readable to the last line.</p>'.repeat(6)}</div></div>`).join('');
 await page.setContent(`<meta name="viewport" content="width=device-width, initial-scale=1"><style>${css}
 body{margin:0;display:block}.conv-pane{position:absolute;inset:0;display:flex;flex-direction:column}
 .conversations-view{flex:1;min-height:0;overflow:auto;scroll-behavior:auto}.composer{flex:none;height:60px;background:#444}
 </style><div class="conv-pane" data-pane-id="p"><div class="conversations-view">${turns}</div><div class="composer"></div></div>`);
 await page.addScriptTag({content:`
 const view=document.querySelector('.conversations-view');const pane={conversationId:'s',firstLine:1};
 const CONV_BOTTOM_TOLERANCE=80;const sharedState={CONV_BOTTOM_TOLERANCE:80,isConversationAtBottom:v=>v.scrollHeight-v.scrollTop-v.clientHeight<=2};
 const paneByPaneId=()=>pane;const isConversationAtBottom=sharedState.isConversationAtBottom;
 const jumpPresentationToEnd=()=>false;const scrollConversationToEnd=v=>v.scrollTop=v.scrollHeight;
 ${code}
 attachConversationEndAffordance(view);view.addEventListener('scroll',()=>updateConversationEndAffordance(view));
 view._pinnedToBottom=true;view.scrollTop=view.scrollHeight;updateConversationEndAffordance(view);`});
 return page;
}
const nap=ms=>new Promise(r=>setTimeout(r,ms));
const state=page=>page.evaluate(()=>{
 const nav=document.querySelector('.conv-transcript-nav'),b=document.querySelector('.conv-scroll-last-btn');
 const r=b.getBoundingClientRect();
 return {height:nav.getBoundingClientRect().height,opacity:Number(getComputedStyle(b).opacity),bottom:r.bottom,
  composer:document.querySelector('.composer').getBoundingClientRect().top,view:view.getBoundingClientRect().bottom,
  hit:b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))};
});
const shot=async(page,name)=>{if(process.env.CCC_SHOT_DIR)await page.screenshot({path:path.join(process.env.CCC_SHOT_DIR,name)});};
for(const width of [390,1200])test('the buttons take no row and show only around a scroll at '+width,async()=>{
 const page=await open(width);
 try{
  await nap(300);
  let s=await state(page);
  assert.equal(s.height,0);assert.equal(s.view,s.composer,'the transcript reaches the composer');
  assert.equal(s.opacity,0);assert.equal(s.hit,false,'hidden buttons let taps through');
  await shot(page,`idle-${width}.png`);
  await page.mouse.move(100,300);await page.mouse.wheel({deltaY:-400});await nap(450);
  s=await state(page);
  assert.equal(s.opacity,1);assert.equal(s.hit,true);assert.ok(s.bottom<=s.composer-8,'floats above the composer');
  await shot(page,`scrolling-${width}.png`);
  await nap(2300);
  s=await state(page);assert.equal(s.opacity,0,'fades after the scroll stops');assert.equal(s.hit,false);
 }finally{await page.close();}
});
test('a live reply that scrolls the pane does not show them',async()=>{
 const page=await open();
 try{
  for(let i=0;i<8;i++){await page.evaluate(()=>{view.insertAdjacentHTML('beforeend','<div class="event assistant"><p>More text</p><p>More text</p></div>');view.scrollTop=view.scrollHeight;});await nap(60);}
  assert.equal(await page.$eval('.conv-transcript-nav',n=>n.classList.contains('is-revealed')),false);
 }finally{await page.close();}
});
test('pressing a button keeps the group up, and keyboard focus shows it',async()=>{
 const page=await open();
 try{
  await page.mouse.move(100,300);await page.mouse.wheel({deltaY:-300});await nap(1000);
  await page.click('.conv-scroll-last-btn');await page.mouse.move(100,300);await nap(1000);
  assert.equal((await state(page)).opacity,1,'the press restarts the timer');
  await nap(1300);assert.equal((await state(page)).opacity,0,'a mouse press does not hold it open');
  await page.keyboard.press('Tab');await page.focus('.conv-scroll-last-btn');await nap(350);
  assert.equal((await state(page)).opacity,1);
 }finally{await page.close();}
});
