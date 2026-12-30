import test from 'node:test';
import assert from 'node:assert/strict';
import{GRID_SIZE,BASE_INTERVAL_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot,getEffectiveDirection}from'../src/core.js';
import{classifySwipe,mountInput,createTickScheduler}from'../src/input.js';

const start=(o)=>{const g=createGame(o);g.status='running';return g;};
const V={up:[0,-1],down:[0,1],left:[-1,0],right:[1,0]};
function foodAhead(g,off=1){const d=V[g.direction],h=g.snake[0];g.food={x:h.x+d[0]*off,y:h.y+d[1]*off};}
const SWIPE_MIN=24,SWIPE_DOMINANCE=0.5;
export function resolveSwipe(dx,dy){
  const ax=Math.abs(dx),ay=Math.abs(dy);
  if(Math.hypot(dx,dy)<SWIPE_MIN)return null;
  const h=ax>ay,maj=h?ax:ay,min=h?ay:ax;
  if(min/maj>SWIPE_DOMINANCE)return null;
  return h?(dx>0?'right':'left'):(dy>0?'down':'up');
}

test('默认参数与初始状态',()=>{
  const g=createGame();
  assert.equal(GRID_SIZE,20);assert.equal(g.gridSize,20);
  assert.equal(BASE_INTERVAL_MS,160);assert.equal(g.intervalMs,160);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
  assert.equal(g.score,0);assert.equal(g.length,g.snake.length);
  assert.equal(g.status,'ready');assert.deepEqual(g.queue,[]);assert.equal(g.direction,'right');
  assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
  assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('食物只生成在空格（遍历随机落点）',()=>{
  for(let i=0;i<30;i++){
    const g=createGame({random:()=>i/30});
    assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false,'iter '+i);
    assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
  }
});

test('队列：反向拒绝、同向忽略、按顺序容量2',()=>{
  const g=start();
  assert.equal(getEffectiveDirection(g),'right');
  assert.equal(queueDirection(g,'left').reason,'reversal');assert.deepEqual(g.queue,[]);
  assert.equal(queueDirection(g,'right').reason,'duplicate');assert.deepEqual(g.queue,[]);
  assert.equal(queueDirection(g,'up').accepted,true);assert.equal(g.queue.length,1);
  assert.equal(queueDirection(g,'up').reason,'duplicate');assert.equal(g.queue.length,1);
  assert.equal(queueDirection(g,'down').reason,'reversal');
  assert.equal(queueDirection(g,'left').accepted,true);
  assert.deepEqual(g.queue,['up','left']);
});

test('满队列丢弃最新输入，前两条保留',()=>{
  const g=start();queueDirection(g,'up');queueDirection(g,'left');
  assert.equal(queueDirection(g,'down').reason,'queue-full');
  assert.deepEqual(g.queue,['up','left']);
  assert.deepEqual(getSnapshot(g).queue,['up','left']);
});

test('每节拍最多消费1条转向并依次生效',()=>{
  const g=start();queueDirection(g,'up');queueDirection(g,'left');
  stepGame(g);assert.equal(g.direction,'up');assert.deepEqual(g.queue,['left']);
  assert.deepEqual(g.snake[0],{x:10,y:9});
  stepGame(g);assert.equal(g.direction,'left');assert.deepEqual(g.queue,[]);
  assert.deepEqual(g.snake[0],{x:9,y:9});
});

test('未调用 stepGame 时多次读取快照，位置与队列不变；一次 stepGame 只前进一步',()=>{
  const g=start();queueDirection(g,'up');queueDirection(g,'left');
  const before=getSnapshot(g);
  for(let i=0;i<5;i++){const s=getSnapshot(g);assert.deepEqual(s.queue,['up','left']);assert.deepEqual(s.snake,before.snake);}
  stepGame(g);
  const after=getSnapshot(g);
  assert.deepEqual(after.queue,['left']);
  assert.deepEqual(after.snake[0],{x:10,y:9});
  assert.equal(after.snake.length,before.snake.length);
});

test('吃食物：+10分、+1长度、速度等级+1、间隔-10ms',()=>{
  const g=start();foodAhead(g,1);
  const r=stepGame(g);
  assert.equal(r.ate,true);assert.equal(g.score,10);
  assert.equal(g.length,4);assert.equal(g.snake.length,4);
  assert.equal(g.speedLevel,2);assert.equal(g.intervalMs,150);assert.equal(r.speedUp,true);
  assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('速度上限70ms后仍成长计分但间隔不变',()=>{
  const g=start();g.intervalMs=80;foodAhead(g,1);stepGame(g);
  assert.equal(g.intervalMs,70);
  const sc=g.score,lv=g.speedLevel,ln=g.length;
  foodAhead(g,1);const r=stepGame(g);
  assert.equal(r.ate,true);assert.equal(g.intervalMs,70);assert.equal(r.speedUp,false);
  assert.equal(g.score,sc+10);assert.equal(g.speedLevel,lv+1);assert.equal(g.length,ln+1);
});

test('连续进食逐级加速直至70ms',()=>{
  const g=start();let ate=0;
  while(g.intervalMs>70&&ate<20){foodAhead(g,1);assert.equal(stepGame(g).ate,true);ate++;assert.ok(g.intervalMs>=70);}
  assert.equal(g.intervalMs,70);assert.ok(ate>=1);
  assert.equal(g.score,ate*10);assert.equal(g.length,3+ate);
});

test('撞墙结束并清空队列',()=>{
  const g=start();
  g.snake=[{x:19,y:5},{x:18,y:5},{x:17,y:5}];g.direction='right';g.food={x:0,y:0};
  const r=stepGame(g);
  assert.equal(r.gameOver,true);assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);
});

test('撞自身结束并清空队列',()=>{
  const g=start();
  g.snake=[{x:5,y:5},{x:4,y:5},{x:4,y:4},{x:5,y:4},{x:6,y:4},{x:6,y:5}];
  g.direction='right';g.food={x:19,y:19};
  queueDirection(g,'up');
  const r=stepGame(g);
  assert.equal(r.gameOver,true);assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);
});

test('暂停/继续清空队列，恢复后第一步仍按原方向',()=>{
  const g=start();queueDirection(g,'up');queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  togglePause(g);assert.equal(g.status,'paused');assert.deepEqual(g.queue,[]);
  togglePause(g);assert.equal(g.status,'running');assert.deepEqual(g.queue,[]);
  assert.equal(g.direction,'right');
  stepGame(g);assert.equal(g.direction,'right');assert.deepEqual(g.queue,[]);
  assert.deepEqual(g.snake[0],{x:11,y:10});
});

test('结束后重开清空队列且不保留结束前输入',()=>{
  const g=start();
  g.snake=[{x:19,y:5},{x:18,y:5},{x:17,y:5}];g.direction='right';g.food={x:0,y:0};
  stepGame(g);assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);
  resetGame(g);
  assert.equal(g.status,'ready');assert.deepEqual(g.queue,[]);
  assert.equal(g.score,0);assert.equal(g.intervalMs,160);assert.equal(g.direction,'right');
  g.status='running';const r=stepGame(g);
  assert.equal(r.moved,true);assert.equal(g.direction,'right');assert.equal(r.ate,false);
});

test('非运行状态拒绝方向输入',()=>{
  const a=createGame();assert.equal(queueDirection(a,'up').reason,'not-running');assert.deepEqual(a.queue,[]);
  const b=start();b.status='over';assert.equal(queueDirection(b,'up').reason,'not-running');assert.deepEqual(b.queue,[]);
  const c=start();c.status='paused';assert.equal(queueDirection(c,'up').reason,'not-running');
});

test('键盘/触控统一意图接口：相同顺序得到相同队列',()=>{
  const seqs=[['up','left'],['up','down','left'],['left','right']];
  for(const seq of seqs){
    const a=start(),b=start(),c=start();
    seq.forEach(d=>queueDirection(a,d));
    seq.forEach(d=>queueDirection(b,d));
    seq.forEach(d=>queueDirection(c,d));
    assert.deepEqual(a.queue,b.queue);assert.deepEqual(a.queue,c.queue);
    assert.deepEqual(getSnapshot(a).queue,getSnapshot(b).queue);
  }
  const g=start();['up','down','left'].forEach(d=>queueDirection(g,d));
  assert.deepEqual(g.queue,['up','left']);
});

test('滑动阈值：<24px不触发，>=24px主轴占优触发一次',()=>{
  assert.equal(resolveSwipe(10,0),null);
  assert.equal(resolveSwipe(20,5),null);
  assert.equal(resolveSwipe(0,-24),'up');
  assert.equal(resolveSwipe(24,0),'right');
  assert.equal(resolveSwipe(-30,2),'left');
  assert.equal(resolveSwipe(5,30),'down');
});

test('滑动阈值：接近对角不触发',()=>{
  assert.equal(resolveSwipe(30,30),null);
  assert.equal(resolveSwipe(-26,24),null);
  assert.equal(resolveSwipe(10,12),null);
});

test('滑动触发一次转向并接入队列',()=>{
  const g=start();const dir=resolveSwipe(0,-30);
  assert.equal(dir,'up');
  queueDirection(g,dir);queueDirection(g,dir);
  assert.deepEqual(g.queue,['up']);
  stepGame(g);assert.equal(g.direction,'up');assert.deepEqual(g.queue,[]);
});

test('真实 input.js：滑动阈值样本与单手势只上报一次',()=>{
  assert.equal(classifySwipe(24,0),'right');
  assert.equal(classifySwipe(24,16),'right');
  assert.equal(classifySwipe(30,20),'right');
  assert.equal(classifySwipe(-24,0),'left');
  assert.equal(classifySwipe(24,17),null);
  assert.equal(classifySwipe(0,20),null);
  assert.equal(classifySwipe(30,21),null);

  const g=start();
  const input=mountInput(g,{target:new EventTarget(),root:new EventTarget(),touchRoot:new EventTarget()});
  input.pointerDown({pointerId:1,clientX:100,clientY:100});
  input.pointerMove({pointerId:1,clientX:100,clientY:76});
  input.pointerMove({pointerId:1,clientX:100,clientY:40});
  input.pointerUp({pointerId:1});
  assert.deepEqual(g.queue,['up']);
  input.destroy();
});

test('真实 input.js：键盘、触控按钮和滑动按事件顺序共用同一队列',()=>{
  const g=start();
  const input=mountInput(g,{target:new EventTarget(),root:new EventTarget(),touchRoot:new EventTarget()});
  input.handleKey({key:'w',repeat:true,preventDefault(){}});
  assert.deepEqual(g.queue,[]);
  input.handleKey({key:'w',repeat:false,preventDefault(){}});
  input.pointerDown({pointerId:2,clientX:100,clientY:100});
  input.pointerMove({pointerId:2,clientX:76,clientY:100});
  input.pointerUp({pointerId:2});
  assert.deepEqual(g.queue,['up','left']);

  const other=start();
  const touch=mountInput(other,{target:new EventTarget(),root:new EventTarget(),touchRoot:new EventTarget()});
  touch.handleTouchButton({currentTarget:{dataset:{dir:'down'}},preventDefault(){}});
  assert.deepEqual(other.queue,['down']);
  touch.destroy();input.destroy();
});

test('真实 input.js：固定节拍调度器在节拍到期时最多推进一次',()=>{
  let now=0,ticks=0,callback=null;
  const scheduler=createTickScheduler({
    onTick:()=>{ticks+=1;},
    now:()=>now,
    setTimer:(fn)=>{callback=fn;return 1;},
    clearTimer:()=>{callback=null;},
    frameMs:16,
  });
  scheduler.start();
  now=10;callback();assert.equal(ticks,0);
  now=16;callback();assert.equal(ticks,1);
  scheduler.pause();now=100;assert.equal(ticks,1);assert.equal(scheduler.running,false);
  scheduler.resume();now=116;callback();assert.equal(ticks,2);
  scheduler.stop();assert.equal(scheduler.running,false);
});
