import test from 'node:test';
import assert from 'node:assert/strict';
import core,{GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot} from '../src/core.js';
const newGame=(random=()=>0)=>createGame({random});
function resetLen3(g,food={x:6,y:10}){
  g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];
  g.direction='right';g.queue=[];g.length=3;g.food={...food};g.status='running';
}
const pos=g=>g.snake.map(s=>s.x+','+s.y).join(' ');

test('constants',()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});
test('default export',()=>{
  assert.equal(typeof core,'object');
  assert.equal(core.createGame,createGame);assert.equal(core.queueDirection,queueDirection);
  assert.equal(core.stepGame,stepGame);assert.equal(core.togglePause,togglePause);
  assert.equal(core.resetGame,resetGame);assert.equal(core.getSnapshot,getSnapshot);
  assert.equal(core.GRID_SIZE,20);assert.equal(core.MIN_INTERVAL_MS,70);
});
test('initial state',()=>{
  const g=newGame();
  assert.equal(g.gridSize,20);assert.equal(g.direction,'right');
  assert.deepEqual(g.queue,[]);assert.equal(g.score,0);assert.equal(g.length,3);
  assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);assert.equal(g.status,'ready');
  assert.equal(g.snake.length,3);assert.deepEqual(g.snake[0],{x:10,y:10});
  assert.equal(typeof g.random,'function');
});
test('food never on snake',()=>{
  const g=newGame(()=>0.999);
  const occ=new Set(g.snake.map(s=>s.x+','+s.y));
  assert.equal(occ.has(g.food.x+','+g.food.y),false);
  assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
  const h=newGame(()=>0);
  assert.equal(h.food.x>=0&&h.food.y>=0,true);
});
test('non-running ignores input',()=>{
  for(const st of ['ready','paused','over']){
    const g=newGame();g.status=st;g.queue=['up'];
    assert.equal(queueDirection(g,'left'),'ignored');
    assert.deepEqual(g.queue,['up']);
  }
});
test('same direction is duplicate',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'right'),'duplicate');assert.deepEqual(g.queue,[]);
});
test('direct reversal rejected',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'left'),'reversal');
  assert.equal(g.direction,'right');assert.deepEqual(g.queue,[]);
});
test('capacity two and queue-full',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'left'),'queued');
  assert.deepEqual(g.queue,['up','left']);
  assert.equal(queueDirection(g,'down'),'queue-full');
  assert.equal(queueDirection(g,'right'),'reversal');
  assert.deepEqual(g.queue,['up','left']);
});
test('reversal compared to queue tail',()=>{
  const g=newGame();g.status='running';
  queueDirection(g,'up');
  assert.equal(queueDirection(g,'down'),'reversal');
  assert.deepEqual(g.queue,['up']);
  assert.equal(queueDirection(g,'up'),'duplicate');
  assert.deepEqual(g.queue,['up']);
  assert.equal(queueDirection(g,'left'),'queued');
  assert.deepEqual(g.queue,['up','left']);
});
test('one queued direction consumed per step',()=>{
  const g=newGame();resetLen3(g,{x:12,y:12});
  queueDirection(g,'up');queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  stepGame(g,g.intervalMs);
  assert.equal(g.direction,'up');assert.deepEqual(g.snake[0],{x:5,y:9});
  assert.deepEqual(g.queue,['left']);
  stepGame(g,g.intervalMs);
  assert.equal(g.direction,'left');assert.deepEqual(g.snake[0],{x:4,y:9});
  assert.deepEqual(g.queue,[]);
});
test('short dt does not accumulate',()=>{
  const g=newGame();resetLen3(g,{x:12,y:12});
  const before=pos(g);
  for(let i=0;i<60;i++){assert.equal(stepGame(g,1).moved,false);}
  assert.equal(pos(g),before);
  assert.equal(stepGame(g,160).moved,true);
  assert.deepEqual(g.snake[0],{x:6,y:10});
  assert.equal(g.snake.length,3);
});
test('non-running and small dt do not move',()=>{
  for(const st of ['ready','paused','over']){
    const g=newGame();g.status=st;g.queue=['up'];
    assert.equal(stepGame(g).moved,false);assert.equal(g.status,st);
    assert.deepEqual(g.queue,['up']);
  }
  const g=newGame();g.status='running';g.queue=['up'];
  assert.equal(stepGame(g,159).moved,false);
  assert.equal(g.direction,'right');assert.deepEqual(g.queue,['up']);
  assert.equal(g.snake[0].x,10);
});
test('eating grows scores and speeds up',()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  const old={...g.food};
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);
  assert.equal(g.snake.length,4);assert.equal(g.length,4);
  assert.equal(g.score,10);assert.equal(g.speedLevel,2);assert.equal(g.intervalMs,150);
  assert.notEqual(g.food.x+','+g.food.y,old.x+','+old.y);
  const occ=new Set(g.snake.map(s=>s.x+','+s.y));
  assert.equal(occ.has(g.food.x+','+g.food.y),false);
});
test('interval caps at 70ms after 10 foods',()=>{
  const g=newGame();
  for(let i=0;i<10;i++){
    resetLen3(g,{x:6,y:10});
    assert.equal(stepGame(g,g.intervalMs).moved,true);
    assert.equal(g.snake.length,4);
  }
  assert.equal(g.score,100);assert.equal(g.speedLevel,11);assert.equal(g.intervalMs,70);
  resetLen3(g,{x:6,y:10});
  assert.equal(stepGame(g,70).moved,true);
  assert.equal(g.score,110);assert.equal(g.speedLevel,12);
  assert.equal(g.snake.length,4);assert.equal(g.intervalMs,70);
});
test('wall collision ends game and clears queue',()=>{
  const g=newGame();
  g.snake=[{x:19,y:0},{x:18,y:0},{x:17,y:0}];
  g.direction='right';g.queue=['up'];g.food={x:1,y:1};g.status='running';
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);
  assert.deepEqual(g.snake[0],{x:19,y:0});
});
test('self collision ends game and clears queue',()=>{
  const g=newGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.direction='right';g.queue=['up'];g.food={x:1,y:1};g.status='running';
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);assert.equal(g.status,'over');assert.deepEqual(g.queue,[]);
});
test('moving into vacated tail cell is allowed',()=>{
  const g=newGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];
  g.direction='left';g.food={x:12,y:12};g.status='running';
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.status,'running');
  assert.deepEqual(g.snake[0],{x:4,y:5});assert.equal(g.snake.length,4);
});
test('pause clears queue and keeps direction',()=>{
  const g=newGame();resetLen3(g,{x:12,y:12});
  queueDirection(g,'up');queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  assert.equal(togglePause(g),'paused');
  assert.equal(g.status,'paused');assert.deepEqual(g.queue,[]);
  const snap=getSnapshot(g);
  assert.equal(stepGame(g,999).moved,false);
  assert.deepEqual(getSnapshot(g),snap);
  assert.equal(togglePause(g),'running');
  assert.deepEqual(g.queue,[]);
  assert.equal(stepGame(g,g.intervalMs).moved,true);
  assert.equal(g.direction,'right');
  assert.deepEqual(g.snake[0],{x:6,y:10});
});
test('togglePause ignores other states',()=>{
  const g=newGame();
  assert.equal(togglePause(g),'ignored');assert.equal(g.status,'ready');
  g.status='over';
  assert.equal(togglePause(g),'ignored');assert.equal(g.status,'over');
});
test('resetGame restores state and keeps random',()=>{
  let n=0;const rnd=()=>{n++;return 0.5;};
  const g=newGame(rnd);
  assert.equal(n,1);
  g.snake=[{x:1,y:1},{x:0,y:1}];g.direction='down';g.queue=['up','left'];
  g.score=50;g.length=2;g.speedLevel=6;g.intervalMs=110;g.status='over';
  assert.equal(resetGame(g),g);
  assert.equal(g.random,rnd);assert.equal(n,2);
  assert.equal(g.status,'ready');assert.deepEqual(g.queue,[]);assert.equal(g.direction,'right');
  assert.equal(g.score,0);assert.equal(g.length,3);assert.equal(g.speedLevel,1);
  assert.equal(g.intervalMs,160);assert.equal(g.snake.length,3);
  assert.deepEqual(g.snake[0],{x:10,y:10});
  assert.deepEqual(g.snake[2],{x:8,y:10});
  const occ=new Set(g.snake.map(s=>s.x+','+s.y));
  assert.equal(occ.has(g.food.x+','+g.food.y),false);
});
test('getSnapshot returns a deep copy',()=>{
  const g=newGame();
  resetLen3(g,{x:6,y:10});g.queue=['up'];
  const s=getSnapshot(g);
  assert.equal(Object.prototype.hasOwnProperty.call(s,'random'),false);
  s.snake[0].x=99;s.queue.push('down');s.food.x=99;s.status='over';s.score=999;
  assert.equal(g.snake[0].x,5);assert.deepEqual(g.queue,['up']);
  assert.equal(g.food.x,6);assert.equal(g.status,'running');assert.equal(g.score,0);
});
test('repeated snapshot calls while paused do not advance state',()=>{
  const g=newGame();resetLen3(g,{x:12,y:12});
  queueDirection(g,'up');queueDirection(g,'left');
  g.status='paused';
  const before=getSnapshot(g);
  for(let i=0;i<5;i++){stepGame(g,10000);assert.deepEqual(getSnapshot(g),before);}
  assert.equal(g.queue.length,2);assert.deepEqual(g.queue,['up','left']);
});
test('queued direction is step-ordered and dedupe respects tail',()=>{
  const g=newGame();resetLen3(g,{x:12,y:12});
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'down'),'reversal');
  assert.deepEqual(g.queue,['up']);
  assert.equal(queueDirection(g,'left'),'queued');
  assert.equal(queueDirection(g,'right'),'reversal');
  assert.equal(queueDirection(g,'up'),'queue-full');
  assert.deepEqual(g.queue,['up','left']);
  stepGame(g,g.intervalMs);
  assert.equal(g.direction,'up');assert.deepEqual(g.queue,['left']);
  stepGame(g,g.intervalMs);
  assert.equal(g.direction,'left');assert.deepEqual(g.queue,[]);
});
test('timed frame callbacks before interval keep state stable',()=>{
  const g=newGame();resetLen3(g,{x:12,y:12});
  queueDirection(g,'up');queueDirection(g,'left');
  const before=pos(g);
  for(let i=0;i<8;i++){assert.equal(stepGame(g,10).moved,false);}
  assert.equal(pos(g),before);
  assert.deepEqual(g.queue,['up','left']);
  assert.equal(stepGame(g,g.intervalMs).moved,true);
  assert.equal(g.direction,'up');assert.deepEqual(g.queue,['left']);
  assert.deepEqual(g.snake[0],{x:5,y:9});
});
