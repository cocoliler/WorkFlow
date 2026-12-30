import test from 'node:test';
import assert from 'node:assert/strict';
import core from '../src/core.js';
import {
  GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,
  createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot
} from '../src/core.js';

const newGame=()=>createGame({random:()=>0});
function resetLen3(g,food={x:6,y:10}){
  g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];
  g.direction='right';g.queue=[];g.length=3;g.food={...food};g.status='running';
}

test('constants',()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});

test('default export object',()=>{
  assert.equal(typeof core,'object');
  assert.equal(core.createGame,createGame);
  assert.equal(core.stepGame,stepGame);
  assert.equal(core.GRID_SIZE,GRID_SIZE);
});

test('initial state',()=>{
  const g=newGame();
  assert.equal(g.gridSize,20);
  assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.equal(g.direction,'right');assert.deepEqual(g.queue,[]);
  assert.equal(g.score,0);assert.equal(g.length,3);assert.equal(g.speedLevel,1);
  assert.equal(g.intervalMs,160);assert.equal(g.status,'ready');
});

test('food on empty cell',()=>{
  for(const r of [0,0.25,0.5,0.75,0.999]){
    const g=createGame({random:()=>r});
    assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
    assert.ok(!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
  }
  const g=newGame();
  assert.ok(!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
});

test('non-running rejects input',()=>{
  for(const st of ['ready','paused','over']){
    const g=newGame();g.status=st;g.queue=['up'];
    assert.equal(queueDirection(g,'left'),'ignored');
    assert.deepEqual(g.queue,['up']);
  }
});

test('duplicate direction',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'right'),'duplicate');
  assert.deepEqual(g.queue,[]);
});

test('direct reversal rejected',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'left'),'reversal');
  assert.deepEqual(g.queue,[]);
});

test('capacity 2 and queue-full',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'left'),'queued');
  assert.deepEqual(g.queue,['up','left']);
  assert.equal(queueDirection(g,'left'),'duplicate');
  assert.equal(queueDirection(g,'down'),'queue-full');
  assert.equal(queueDirection(g,'right'),'reversal');
  assert.deepEqual(g.queue,['up','left']);
});

test('compare against queue tail',()=>{
  const g=newGame();g.status='running';
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'down'),'reversal');
  assert.deepEqual(g.queue,['up']);
});

test('consume one direction per step',()=>{
  const g=newGame();resetLen3(g,{x:19,y:19});g.queue=['up','left'];
  let r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);
  assert.equal(g.direction,'up');
  assert.deepEqual(g.snake[0],{x:5,y:9});
  assert.deepEqual(g.queue,['left']);
  r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);
  assert.equal(g.direction,'left');
  assert.deepEqual(g.snake[0],{x:4,y:9});
  assert.deepEqual(g.queue,[]);
});

test('sub-interval dt does not accumulate',()=>{
  const g=newGame();resetLen3(g,{x:19,y:19});
  for(let i=0;i<60;i++){const r=stepGame(g,60);assert.equal(r.moved,false);}
  assert.deepEqual(g.snake[0],{x:5,y:10});
  const r=stepGame(g,160);
  assert.equal(r.moved,true);
  assert.deepEqual(g.snake[0],{x:6,y:10});
});

test('non-running and small dt do not move',()=>{
  const g=newGame();resetLen3(g,{x:19,y:19});
  assert.equal(stepGame(g,159).moved,false);
  assert.deepEqual(g.snake[0],{x:5,y:10});
  for(const st of ['ready','paused','over']){
    const h=newGame();h.status=st;
    const r=stepGame(h,1000);
    assert.equal(r.moved,false);
    assert.deepEqual(h.snake[0],{x:10,y:10});
  }
});

test('eating grows scores and speeds up',()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  const old={...g.food};
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);
  assert.equal(g.length,4);
  assert.equal(g.score,10);
  assert.equal(g.speedLevel,2);
  assert.equal(g.intervalMs,150);
  assert.equal(g.snake.length,4);
  assert.ok(!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
  assert.ok(g.food.x!==old.x||g.food.y!==old.y);
});

test('speed cap at 70ms across 10 feeds',()=>{
  const g=newGame();
  for(let i=0;i<10;i++){
    resetLen3(g,{x:6,y:10});
    const r=stepGame(g,g.intervalMs);
    assert.equal(r.moved,true);
    assert.equal(g.length,4);
  }
  assert.equal(g.score,100);
  assert.equal(g.speedLevel,11);
  assert.equal(g.intervalMs,70);
  resetLen3(g,{x:6,y:10});
  const r=stepGame(g,70);
  assert.equal(r.moved,true);
  assert.equal(g.score,110);
  assert.equal(g.speedLevel,12);
  assert.equal(g.length,4);
  assert.equal(g.intervalMs,70);
});

test('wall collision ends game and clears queue',()=>{
  const g=newGame();
  g.snake=[{x:19,y:5},{x:18,y:5},{x:17,y:5}];
  g.direction='right';g.status='running';
  assert.deepEqual(g.queue,[]);
  assert.equal(g.queue.length,0);g.queue=['up'];
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);
  assert.equal(r.moved,false);
  assert.equal(g.status,'over');
  assert.ok(!g.queue.includes('down'));
});

test('self collision ends game and clears queue',()=>{
  const g=newGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.direction='right';g.queue=['up'];g.food={x:1,y:1};g.status='running';g.length=8;
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);
  assert.equal(g.status,'over');
  assert.deepEqual(g.queue,[]);
});

test('moving into vacated tail cell allowed',()=>{
  const g=newGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];
  g.direction='left';g.food={x:12,y:12};g.status='running';g.queue=[];g.length=4;
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);
  assert.equal(g.status,'running');
  assert.deepEqual(g.snake[0],{x:4,y:5});
  assert.equal(g.length,4);
});

test('pause clears queue and keeps snapshot',()=>{
  const g=newGame();resetLen3(g,{x:19,y:19});
  queueDirection(g,'up');queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  const before=getSnapshot(g);
  assert.equal(togglePause(g),'paused');
  assert.equal(g.status,'paused');
  assert.deepEqual(g.queue,[]);
  assert.deepEqual(g.snake,before.snake);
  assert.equal(togglePause(g),'paused'===g.status?'ignored':'running');
  assert.equal(togglePause(g),'paused');
  assert.equal(queueDirection(g,'right'),'ignored');
});

test('resetGame restores full state',()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  queueDirection(g,'up');queueDirection(g,'left');
  stepGame(g,160);
  g.score=120;g.status='over';
  resetGame(g);
  assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.equal(g.direction,'right');
  assert.deepEqual(g.queue,[]);
  assert.equal(g.score,0);assert.equal(g.length,3);assert.equal(g.speedLevel,1);
  assert.equal(g.intervalMs,160);assert.equal(g.status,'ready');
  assert.ok(!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
});

test('resetGame keeps random reference',()=>{
  let n=0;
  const rnd=()=>{n++;return 0;};
  const g=createGame({random:rnd});
  assert.equal(n,1);
  assert.equal(g.random,rnd);
  resetGame(g);
  assert.equal(n,2);
  assert.equal(g.random,rnd);
});

test('getSnapshot deep copies',()=>{
  const g=newGame();resetLen3(g,{x:19,y:19});
  const a=getSnapshot(g),b=getSnapshot(g);
  assert.deepEqual(a,b);
  assert.notEqual(a,g);
  assert.notEqual(a.snake,g.snake);
  assert.notEqual(a.queue,g.queue);
  assert.notEqual(a.snake[0],g.snake[0]);
  a.snake[0].x=99;a.queue.push('up');
  assert.equal(g.snake[0].x,5);
  assert.deepEqual(g.queue,[]);
});

test('stepGame defaults to Infinity dt when running',()=>{
  const g=newGame();resetLen3(g,{x:19,y:19});
  const r=stepGame(g);
  assert.equal(r.moved,true);
  assert.deepEqual(g.snake[0],{x:6,y:10});
});
