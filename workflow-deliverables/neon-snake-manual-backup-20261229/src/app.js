// 霓虹贪吃蛇应用控制器：Canvas 渲染、HUD、界面状态、合成音效、持久化与输入接线
import{createGame,stepGame,togglePause,resetGame,GRID_SIZE}from'./core.js';
import{mountInput}from'./input.js';

const SIZE=640,CELL=SIZE/GRID_SIZE,BEST_KEY='neon-snake-best',MUTE_KEY='neon-snake-mute';

function loadBest(){try{const v=Number(window.localStorage.getItem(BEST_KEY));return Number.isFinite(v)&&v>0?Math.floor(v):0}catch(e){return 0}}
function saveBest(v){try{window.localStorage.setItem(BEST_KEY,String(v))}catch(e){return}}
function loadMute(){try{return window.localStorage.getItem(MUTE_KEY)==='1'}catch(e){return false}}
function saveMute(m){try{window.localStorage.setItem(MUTE_KEY,m?'1':'0')}catch(e){return}}

function createAudio(){
  let ctx=null;
  const unlock=()=>{const AC=window.AudioContext||window.webkitAudioContext;if(!AC)return null;try{ctx=ctx||new AC();if(ctx.state==='suspended'&&ctx.resume)ctx.resume();}catch(e){ctx=null}return ctx};
  const tone=(f,at,dur,type,vol)=>{const o=ctx.createOscillator(),g=ctx.createGain();o.type=type;o.frequency.setValueAtTime(f,at);g.gain.setValueAtTime(vol,at);g.gain.exponentialRampToValueAtTime(0.0001,at+dur);o.connect(g);g.connect(ctx.destination);o.start(at);o.stop(at+dur+0.03);};
  const play=(freqs,dur,gap,type,vol)=>{const c=unlock();if(!c)return;const t=c.currentTime;freqs.forEach((f,i)=>tone(f,t+i*gap,dur,type,vol));};
  return{unlock,eat:m=>{if(!m)play([660,990],0.09,0.07,'triangle',0.16);},over:m=>{if(!m)play([330,247,196,147],0.16,0.11,'sawtooth',0.11);}};
}

const $=id=>document.getElementById(id);
const canvas=$('board'),ctx=canvas.getContext('2d');
const el={score:$('score'),best:$('best'),len:$('len'),speed:$('speed'),record:$('record'),tip:$('tip'),final:$('final-score'),
  ovStart:$('ov-start'),ovPause:$('ov-pause'),ovOver:$('ov-over'),
  btnStart:$('btn-start'),btnResume:$('btn-resume'),btnRestart:$('btn-restart'),btnPause:$('btn-pause'),btnNew:$('btn-new'),btnMute:$('btn-mute')};
const box=$('board-area'),pad=$('pad');
const reduce=()=>!!(window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches);

const game=createGame();
const audio=createAudio();
let best=loadBest(),muted=loadMute(),run=false,lastT=0,acc=0,flash=0,recordOn=false;

function setMute(m){muted=!!m;el.btnMute.setAttribute('aria-pressed',muted?'true':'false');el.btnMute.textContent=muted?'已静音':'静音';saveMute(muted)}
function say(t){el.tip.textContent=t}

function syncHud(){
  el.score.textContent=String(game.score);
  el.best.textContent=String(best);
  el.len.textContent=String(game.snake.length);
  el.speed.textContent=game.speedLevel+' 级 · '+game.intervalMs+'ms';
}
function show(){
  el.ovStart.hidden=game.status!=='ready';
  el.ovPause.hidden=game.status!=='paused';
  el.ovOver.hidden=game.status!=='over';
}
function stopLoop(){run=false}
function startLoop(){if(run||game.status!=='running')return;run=true;lastT=performance.now();acc=0;requestAnimationFrame(frame)}
function setRecordOn(){recordOn=true;el.record.hidden=false}
function clearRecord(){recordOn=false;el.record.hidden=true}

function endGame(){
  stopLoop();clearRecord();
  if(game.score>best){best=game.score;saveBest(best)}
  el.final.textContent=String(game.score);
  syncHud();show();audio.over(muted);say('游戏结束');
}

function onTick(){
  if(game.status!=='running')return;
  const r=stepGame(game);
  if(r.ate){
    flash=performance.now();audio.eat(muted);
    if(game.score>best){best=game.score;saveBest(best);setRecordOn();}else if(recordOn){el.record.hidden=false;}
    say('+10 分');
  }
  if(r.gameOver)endGame();
  syncHud();
}

function frame(t){
  if(!run)return;
  const dt=Math.min(120,Math.max(0,t-lastT));lastT=t;acc+=dt;
  if(game.status==='running'){
    while(acc>=game.intervalMs){acc-=game.intervalMs;onTick();if(game.status!=='running')break;}
  }
  draw(t);
  if(run)requestAnimationFrame(frame);
}

function rr(x,y,w,h,r){ctx.beginPath();ctx.moveTo(x+r,y);ctx.arcTo(x+w,y,x+w,y+h,r);ctx.arcTo(x+w,y+h,x,y+h,r);ctx.arcTo(x,y+h,x,y,r);ctx.arcTo(x,y,x+w,y,r);ctx.closePath();}

function board(t){
  ctx.fillStyle='#060a12';ctx.fillRect(0,0,SIZE,SIZE);
  for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++){
    ctx.fillStyle=(x+y)%2?'rgba(20,38,68,.55)':'rgba(11,20,38,.55)';
    ctx.fillRect(x*CELL,y*CELL,CELL,CELL);
  }
  ctx.strokeStyle='rgba(34,225,255,.07)';ctx.lineWidth=1;
  for(let i=1;i<GRID_SIZE;i++){ctx.beginPath();ctx.moveTo(i*CELL+.5,0);ctx.lineTo(i*CELL+.5,SIZE);ctx.stroke();ctx.beginPath();ctx.moveTo(0,i*CELL+.5);ctx.lineTo(SIZE,i*CELL+.5);ctx.stroke();}
  if(!reduce()){const sy=(t*0.045)%CELL;ctx.fillStyle='rgba(125,255,92,.07)';ctx.fillRect(0,sy,SIZE,2);}
}

function drawFood(t){
  const f=game.food;if(!f)return;
  const cx=f.x*CELL+CELL/2,cy=f.y*CELL+CELL/2;
  const pulse=reduce()?1:1+Math.sin(t/170)*0.18;
  const rad=CELL*0.3*pulse;
  ctx.save();ctx.shadowColor='#ffb340';ctx.shadowBlur=22;
  const g=ctx.createRadialGradient(cx-rad*0.3,cy-rad*0.3,1,cx,cy,rad);
  g.addColorStop(0,'#fff6c2');g.addColorStop(0.55,'#ffb340');g.addColorStop(1,'#ff4d6d');
  ctx.fillStyle=g;ctx.beginPath();ctx.arc(cx,cy,rad,0,Math.PI*2);ctx.fill();ctx.restore();
  if(!reduce()){ctx.strokeStyle='rgba(255,224,102,.45)';ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(cx,cy,rad*1.7,0,Math.PI*2);ctx.stroke();}
}

function drawSnake(){
  const n=game.snake.length;
  for(let i=n-1;i>=0;i--){
    const s=game.snake[i];const k=n>1?i/(n-1):0;
    const hue=172+Math.round(k*118);
    const col='hsl('+hue+' 100% '+(62-Math.round(k*16))+'%)';
    const pad=i===0?2:3.5,sc=i===0?CELL-2:CELL-7;
    ctx.save();ctx.shadowColor=col;ctx.shadowBlur=i===0?24:10;
    ctx.fillStyle=i===0?'#eafff6':col;
    rr(s.x*CELL+pad,s.y*CELL+pad,sc,sc,i===0?7:5);ctx.fill();ctx.restore();
  }
  const h=game.snake[0];
  if(h){
    const d={up:[0,-1],down:[0,1],left:[-1,0],right:[1,0]}[game.direction];
    const cx=h.x*CELL+CELL/2,cy=h.y*CELL+CELL/2,ox=d[0]*CELL*0.16,oy=d[1]*CELL*0.16,px=-d[1]*CELL*0.17,py=d[0]*CELL*0.17;
    ctx.fillStyle='#06131f';
    for(const sgn of[1,-1]){ctx.beginPath();ctx.arc(cx+ox+px*sgn,cy+oy+py*sgn,2.6,0,Math.PI*2);ctx.fill();}
  }
}

function draw(t){
  board(t);drawFood(t);drawSnake();
  if(flash&&!reduce()){
    const e=(t-flash)/320;
    if(e>=0&&e<1){ctx.fillStyle='rgba(125,255,92,'+(0.32*(1-e))+')';ctx.fillRect(0,0,SIZE,SIZE);}
    else if(e>=1)flash=0;
  }
  if(recordOn&&!reduce()){ctx.strokeStyle='rgba(255,224,102,'+(0.55+0.35*Math.sin(t/160))+')';ctx.lineWidth=8;ctx.strokeRect(5,5,SIZE-10,SIZE-10);}
  else if(recordOn){ctx.strokeStyle='rgba(255,179,64,.7)';ctx.lineWidth=8;ctx.strokeRect(5,5,SIZE-10,SIZE-10);}
  if(game.status==='paused'||game.status==='over'){ctx.fillStyle=game.status==='paused'?'rgba(6,10,20,.5)':'rgba(20,6,12,.5)';ctx.fillRect(0,0,SIZE,SIZE);}
}

function doStart(){
  if(game.status==='over'||game.status==='ready'){resetGame(game);clearRecord();acc=0;}
  game.status='running';audio.unlock();syncHud();show();startLoop();say('开始！');
}

function doPauseToggle(){
  if(game.status==='running'){togglePause(game);stopLoop();show();say('已暂停');}
  else if(game.status==='paused'){togglePause(game);show();startLoop();say('继续');}
  else if(game.status==='ready'){doStart();}
  syncHud();
}

function doRestart(){
  stopLoop();resetGame(game);clearRecord();acc=0;flash=0;game.status='running';
  syncHud();show();startLoop();say('重新开始');
}

function bindButtons(){
  el.btnStart.addEventListener('click',()=>{audio.unlock();doStart();});
  el.btnResume.addEventListener('click',()=>{doPauseToggle();});
  el.btnRestart.addEventListener('click',()=>{audio.unlock();doRestart();});
  el.btnNew.addEventListener('click',()=>{audio.unlock();doRestart();});
  el.btnPause.addEventListener('click',()=>{doPauseToggle();});
  el.btnMute.addEventListener('click',()=>{setMute(!muted);audio.unlock();say(muted?'已静音':'音效开启');});
}

function bindInput(){
  const input=mountInput(game,{
    target:window,root:document,touchRoot:box,
    onChange:(r,d)=>{if(r&&r.accepted&&game.status==='running')startLoop();},
    onStatus:st=>{
      if(st==='running'){show();startLoop();syncHud();}
      else if(st==='paused'){stopLoop();show();syncHud();say('已暂停');}
      else if(st==='ready'){stopLoop();resetGame(game);clearRecord();syncHud();show();}
      else if(st==='over'){endGame();}
    }
  });
  if(pad)for(const b of pad.querySelectorAll('[data-dir]'))b.addEventListener('click',e=>input.handleTouchButton(e));
  return input;
}

function bindPadStart(){
  if(!pad)return;
  pad.addEventListener('click',e=>{
    const b=e.target&&e.target.closest?e.target.closest('[data-dir]'):null;
    if(!b)return;
    if(game.status==='ready'||game.status==='over')doStart();
    else if(game.status==='paused')doPauseToggle();
  });
}

function idle(t){el.btnPause.disabled=!(game.status==='running'||game.status==='paused');if(!run)draw(t);requestAnimationFrame(idle);}

function init(){
  bindButtons();bindPadStart();bindInput();
  setMute(muted);
  resetGame(game);
  canvas.getContext('2d').imageSmoothingEnabled=false;
  syncHud();show();
  requestAnimationFrame(idle);
}

if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);else init();
