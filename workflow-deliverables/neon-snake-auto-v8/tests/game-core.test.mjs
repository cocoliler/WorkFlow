import test from 'node:test';
import assert from 'node:assert/strict';
import {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot} from '../src/core.js';

function seq(v){let i=0;return ()=>{const x=v[i%v.length];i+=1;return x;};}
function started(o={}){const g=createGame(o);g.status='running';return g;}
function foodAhead(g){const h=g.snake[0],m={up:[0,-1],down:[0,1],left:[-1,0],right:[1,0]}[g.direction];g.food={x:h.x+m[0],y:h.y+m[1]};}

test('1. 默认 20×20 与 160ms 初始节拍',()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
  const g=createGame({random:seq([0])});
  assert.equal(g.gridSize,20);assert.equal(g.intervalMs,160);assert.equal(g.status,'ready');assert.equal(g.score,0);assert.equal(g.speedLevel,0);assert.equal(g.direction,'right');assert.deepEqual(g.queue,[]);assert.equal(g.snake.length,3);assert.equal(g.length,3);
});

test('2. 食物只生成在空格（逐格断言）',()=>{
  for(let i=0;i<40;i+=1){const g=createGame({random:seq([(i%10)/10,0.37,0.99])});
    for(let y=0;y<g.gridSize;y+=1)for(let x=0;x<g.gridSize;x+=1){const occupied=g.snake.some((s)=>s.x===x&&s.y===y);assert.ok(!occupied||g.food===null||g.food.x!==x||g.food.y!==y,`food on snake ${x},${y}`);}}
  const g=createGame({random:seq([0.5])});
  assert.notEqual(g.food,null);assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);assert.equal(g.snake.some((s)=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('3. 非 running 拒绝推进且不改位置与队列',()=>{
  const g=createGame({random:seq([0.5])});g.queue=['up','left'];const before=JSON.stringify(getSnapshot(g));
  for(const st of ['ready','paused','over']){g.status=st;assert.equal(stepGame(g,100000).moved,false);}
  g.status='ready';assert.equal(JSON.stringify(getSnapshot(g)),before);assert.deepEqual(g.queue,['up','left']);
});

test('4. 同向输入 duplicate 且不占容量',()=>{
  const g=started();assert.equal(queueDirection(g,'right'),'duplicate');assert.deepEqual(g.queue,[]);assert.equal(queueDirection(g,'up'),'queued');assert.equal(queueDirection(g,'up'),'duplicate');assert.deepEqual(g.queue,['up']);assert.equal(queueDirection(g,'left'),'queued');assert.deepEqual(g.queue,['up','left']);
});

test('5. 直接 180° 反向 reversal',()=>{
  const g=started();assert.equal(queueDirection(g,'left'),'reversal');assert.deepEqual(g.queue,[]);assert.equal(queueDirection(g,'up'),'queued');assert.equal(queueDirection(g,'down'),'reversal');assert.deepEqual(g.queue,['up']);
});

test('6. 容量 2 与满队列 queue-full',()=>{
  const g=started();assert.equal(queueDirection(g,'up'),'queued');assert.equal(queueDirection(g,'left'),'queued');assert.deepEqual(g.queue,['up','left']);
  const r=queueDirection(g,'down');assert.notEqual(r,'reversal');assert.equal(r,'queue-full');assert.deepEqual(g.queue,['up','left']);
});

test('7. 满队列时队尾反向 reversal 且队列不变',()=>{
  const g=started();queueDirection(g,'up');queueDirection(g,'left');assert.deepEqual(g.queue,['up','left']);
  assert.equal(queueDirection(g,'right'),'reversal');assert.deepEqual(g.queue,['up','left']);assert.equal(queueDirection(g,'down'),'queue-full');assert.deepEqual(g.queue,['up','left']);
});

test('8. 每节拍最多消费 1 条转向',()=>{
  const g=started({random:seq([0.12,0.31,0.77])});g.food={x:0,y:19};const h={...g.snake[0]};
  assert.equal(queueDirection(g,'up'),'queued');assert.equal(queueDirection(g,'left'),'queued');assert.deepEqual(g.queue,['up','left']);
  const r1=stepGame(g,g.intervalMs);assert.equal(r1.moved,true);assert.equal(r1.consumed,'up');assert.equal(g.direction,'up');assert.deepEqual(g.queue,['left']);assert.deepEqual(g.snake[0],{x:h.x,y:h.y-1});
  const r2=stepGame(g,g.intervalMs);assert.equal(r2.consumed,'left');assert.equal(g.direction,'left');assert.deepEqual(g.queue,[]);assert.deepEqual(g.snake[0],{x:h.x-1,y:h.y-1});
});

test('9. 节拍测试：60ms 不推进，160ms 消费队首 up 并向上一步',()=>{
  const g=started({random:seq([0.9])});g.food={x:0,y:0};const head={...g.snake[0]},tail={...g.snake[g.snake.length-1]};
  assert.equal(queueDirection(g,'up'),'queued');assert.equal(queueDirection(g,'left'),'queued');assert.deepEqual(g.queue,['up','left']);
  const snapshot=JSON.stringify(getSnapshot(g));
  for(let i=0;i<5;i+=1){const r=stepGame(g,60);assert.equal(r.moved,false);assert.deepEqual(g.snake[0],head);assert.deepEqual(g.snake[g.snake.length-1],tail);assert.deepEqual(g.queue,['up','left']);assert.equal(JSON.stringify(getSnapshot(g)),snapshot);}
  assert.equal(g.direction,'right');
  const r=stepGame(g,160);assert.equal(r.moved,true);assert.equal(r.consumed,'up');assert.equal(g.direction,'up');assert.deepEqual(g.snake[0],{x:head.x,y:head.y-1});assert.deepEqual(g.queue,['left']);assert.equal(g.length,g.snake.length);
});

test('10. 进食：分数+10、长度+1、等级+1、间隔-10',()=>{
  const g=started({random:seq([0.4,0.8])});const h={...g.snake[0]};foodAhead(g);
  const r=stepGame(g,160);assert.equal(r.moved,true);assert.equal(r.ate,true);assert.equal(g.score,10);assert.equal(g.length,4);assert.equal(g.snake.length,4);assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,150);
  assert.deepEqual(g.snake[0],{x:h.x+1,y:h.y});assert.notEqual(g.food,null);assert.equal(g.snake.some((s)=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('11. 70ms 封顶后继续进食仍成长计分升级',()=>{
  const g=started({random:seq([0.4,0.8])});
  for(let i=0;i<9;i+=1){foodAhead(g);assert.equal(stepGame(g,g.intervalMs).ate,true);}
  assert.equal(g.score,90);assert.equal(g.speedLevel,9);assert.equal(g.intervalMs,70);
  const s=g.score,l=g.speedLevel,n=g.snake.length;foodAhead(g);const r=stepGame(g,g.intervalMs);
  assert.equal(r.ate,true);assert.equal(g.score,s+10);assert.equal(g.length,n+1);assert.equal(g.snake.length,n+1);assert.equal(g.speedLevel,l+1);assert.equal(g.intervalMs,70);
});

test('12. 70ms 封顶循环：重置蛇后同步 g.length，进食后长度 4',()=>{
  const g=started({random:seq([0.25,0.65])});g.score=80;g.speedLevel=8;g.intervalMs=70;
  for(let i=0;i<3;i+=1){g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];g.length=g.snake.length;g.direction='right';g.queue=[];g.food={x:6,y:10};
    const r=stepGame(g,g.intervalMs);assert.equal(r.ate,true);assert.equal(g.length,4);assert.equal(g.snake.length,4);assert.equal(g.intervalMs,70);}
  assert.equal(g.score,110);assert.equal(g.speedLevel,11);
});

test('13. 撞墙：queue 保持 []，gameOver/moved/status/queue 断言',()=>{
  const g=started({random:seq([0.5])});g.snake=[{x:19,y:5},{x:18,y:5},{x:17,y:5}];g.length=g.snake.length;g.direction='right';g.status='running';g.queue=[];
  assert.deepEqual(g.queue,[]);
  const r=stepGame(g,g.intervalMs);assert.equal(r.gameOver,true);assert.equal(r.moved,false);assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);assert.equal(g.snake[0].x,19);assert.equal(g.snake[0].y,5);assert.equal(g.length,3);
});

test('14. 自撞结束并清空队列',()=>{
  const g=started({random:seq([0.5])});g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];g.length=g.snake.length;g.direction='down';g.queue=['left'];g.food={x:0,y:19};
  const r=stepGame(g,g.intervalMs);assert.equal(r.gameOver,true);assert.equal(r.moved,false);assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);
});

test('15. 暂停清队列，继续沿原方向前进',()=>{
  const g=started({random:seq([0.5])});g.food={x:0,y:19};const h={...g.snake[0]};queueDirection(g,'up');queueDirection(g,'left');assert.deepEqual(g.queue,['up','left']);
  assert.equal(togglePause(g),'paused');assert.deepEqual(g.queue,[]);assert.equal(stepGame(g,1000).moved,false);assert.equal(togglePause(g),'running');assert.deepEqual(g.queue,[]);
  const r=stepGame(g,g.intervalMs);assert.equal(r.moved,true);assert.equal(r.consumed,null);assert.equal(g.direction,'right');assert.deepEqual(g.snake[0],{x:h.x+1,y:h.y});assert.deepEqual(g.queue,[]);
});

test('16. 重开清空全部状态',()=>{
  const g=started({random:seq([0.5])});g.score=40;g.speedLevel=4;g.intervalMs=120;g.snake=[{x:19,y:5},{x:18,y:5},{x:17,y:5}];g.length=3;
  stepGame(g,120);assert.equal(g.status,'over');
  const s=resetGame(g);assert.equal(g.status,'ready');assert.deepEqual(g.queue,[]);assert.equal(g.score,0);assert.equal(g.length,3);assert.equal(g.snake.length,3);assert.equal(g.speedLevel,0);assert.equal(g.intervalMs,160);assert.equal(g.direction,'right');assert.notEqual(g.food,null);assert.equal(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20,true);
  assert.equal(s.status,'ready');assert.deepEqual(s.queue,[]);assert.equal(stepGame(g,160).moved,false);
});

test('17. getSnapshot 深拷贝',()=>{
  const g=started({random:seq([0.5])});queueDirection(g,'up');const s=getSnapshot(g);
  assert.deepEqual(s,{gridSize:20,snake:g.snake,direction:'right',queue:['up'],food:g.food,score:0,length:3,speedLevel:0,intervalMs:160,status:'running'});
  s.snake[0].x=999;s.queue.push('left');s.food.x=-1;s.score=1234;s.status='over';
  assert.equal(g.snake[0].x,10);assert.deepEqual(g.queue,['up']);assert.notEqual(g.food.x,-1);assert.equal(g.score,0);assert.equal(g.status,'running');
  assert.notEqual(getSnapshot(g),s);assert.notEqual(getSnapshot(g).snake,g.snake);
});
