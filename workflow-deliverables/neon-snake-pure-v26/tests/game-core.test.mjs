import test from "node:test";
import assert from "node:assert/strict";
import core,{GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot} from "../src/core.js";

const newGame=()=>createGame({random:()=>0});
function resetLen3(g,food={x:6,y:10}){g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];g.direction="right";g.queue=[];g.length=3;g.food={...food};g.status="running";}
function inSnake(g,c){return g.snake.some(s=>s.x===c.x&&s.y===c.y);}

test("constants",()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});

test("default export object",()=>{
  assert.equal(typeof core,"object");assert.equal(core.createGame,createGame);assert.equal(core.stepGame,stepGame);
  assert.equal(core.queueDirection,queueDirection);assert.equal(core.togglePause,togglePause);
  assert.equal(core.resetGame,resetGame);assert.equal(core.getSnapshot,getSnapshot);
  assert.equal(core.GRID_SIZE,20);assert.equal(core.MAX_DIRECTION_QUEUE,2);
});

test("initial state",()=>{
  const g=newGame();
  assert.equal(g.gridSize,20);assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);assert.equal(g.score,0);assert.equal(g.length,3);
  assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);assert.equal(g.status,"ready");
  assert.equal(typeof g.random,"function");assert.equal(inSnake(g,g.food),false);
});

test("food on empty cell",()=>{
  for(const r of [0,0.3,0.5,0.77,0.999]){
    const g=createGame({random:()=>r});
    assert.equal(inSnake(g,g.food),false);
    assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
  }
});

test("non-running rejects input",()=>{
  for(const st of ["ready","paused","over"]){
    const g=newGame();g.status=st;
    assert.equal(queueDirection(g,"up"),"ignored");assert.deepEqual(g.queue,[]);
  }
});

test("duplicate input",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"right"),"duplicate");assert.deepEqual(g.queue,[]);
});

test("reversal rejected",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"left"),"reversal");assert.deepEqual(g.queue,[]);
});

test("queue capacity 2 and queue-full",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  assert.deepEqual(g.queue,["up","left"]);
  assert.equal(queueDirection(g,"left"),"duplicate");
  assert.equal(queueDirection(g,"down"),"queue-full");
  assert.equal(queueDirection(g,"right"),"reversal");
  assert.deepEqual(g.queue,["up","left"]);
});

test("compare with queue tail",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"up"),"queued");
  assert.equal(queueDirection(g,"down"),"reversal");
  assert.equal(queueDirection(g,"left"),"queued");
  assert.equal(queueDirection(g,"right"),"reversal");
  assert.deepEqual(g.queue,["up","left"]);
});

test("consume exactly one per step",()=>{
  const g=newGame();resetLen3(g,{x:0,y:0});
  queueDirection(g,"up");queueDirection(g,"left");
  assert.deepEqual(g.queue,["up","left"]);
  let r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.direction,"up");
  assert.deepEqual(g.snake[0],{x:5,y:9});assert.deepEqual(g.queue,["left"]);
  r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.direction,"left");
  assert.deepEqual(g.snake[0],{x:4,y:9});assert.deepEqual(g.queue,[]);
});

test("no accumulation for short dt",()=>{
  const g=newGame();resetLen3(g,{x:0,y:0});
  for(let i=0;i<60;i++){const r=stepGame(g,1);assert.equal(r.moved,false);}
  assert.deepEqual(g.snake[0],{x:5,y:10});
  const r=stepGame(g,160);assert.equal(r.moved,true);assert.deepEqual(g.snake[0],{x:6,y:10});
});

test("non-running never moves",()=>{
  for(const st of ["ready","paused","over"]){
    const g=newGame();resetLen3(g,{x:0,y:0});g.status=st;
    const r=stepGame(g);assert.equal(r.moved,false);assert.deepEqual(g.snake[0],{x:5,y:10});
  }
});

test("dt below interval does not move",()=>{
  const g=newGame();resetLen3(g,{x:0,y:0});
  const r=stepGame(g,159);assert.equal(r.moved,false);assert.deepEqual(g.snake[0],{x:5,y:10});
  assert.deepEqual(g.queue,[]);
});

test("eat food grows and speeds up",()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  const before={...g.food};
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(r.gameOver,false);
  assert.equal(g.length,4);assert.equal(g.snake.length,4);assert.equal(g.score,10);
  assert.equal(g.speedLevel,2);assert.equal(g.intervalMs,150);
  assert.equal(inSnake(g,g.food),false);assert.notDeepEqual(g.food,before);
});

test("loop 10 eats until 70ms cap",()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  for(let i=0;i<10;i++){
    resetLen3(g,{x:6,y:10});
    const r=stepGame(g,g.intervalMs);
    assert.equal(r.moved,true);assert.equal(r.gameOver,false);
    assert.equal(g.length,4);
  }
  assert.equal(g.score,100);assert.equal(g.speedLevel,11);assert.equal(g.intervalMs,70);
});

test("continues growing at 70ms cap",()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  for(let i=0;i<10;i++){resetLen3(g,{x:6,y:10});stepGame(g,g.intervalMs);}
  assert.equal(g.intervalMs,70);
  resetLen3(g,{x:6,y:10});
  const r=stepGame(g,70);
  assert.equal(r.moved,true);assert.equal(g.score,110);assert.equal(g.speedLevel,12);
  assert.equal(g.length,4);assert.equal(g.intervalMs,70);
});

test("wall collision clears queue",()=>{
  const g=newGame();
  g.snake=[{x:19,y:0},{x:18,y:0},{x:17,y:0}];g.direction="right";g.queue=["up"];
  g.food={x:0,y:19};g.status="running";g.length=3;
  const head={...g.snake[0]};
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);assert.deepEqual(g.snake[0],head);
});

test("self collision clears queue",()=>{
  const g=newGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.direction="right";g.queue=["up"];g.food={x:1,y:1};g.status="running";g.length=8;
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);
});

test("may enter vacated tail cell",()=>{
  const g=newGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];
  g.direction="left";g.queue=[];g.food={x:12,y:12};g.status="running";g.length=4;
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.status,"running");
  assert.deepEqual(g.snake[0],{x:4,y:5});assert.equal(g.length,4);
});

test("snapshots stable without step then one cell per step",()=>{
  const g=newGame();resetLen3(g,{x:0,y:0});
  queueDirection(g,"up");queueDirection(g,"left");
  const s0=getSnapshot(g);
  assert.deepEqual(getSnapshot(g),s0);assert.deepEqual(getSnapshot(g),s0);
  stepGame(g,g.intervalMs);
  const s1=getSnapshot(g);
  assert.equal(s1.queue.length,1);assert.equal(s0.queue.length,2);
  assert.equal(Math.abs(s1.snake[0].x-s0.snake[0].x)+Math.abs(s1.snake[0].y-s0.snake[0].y),1);
});

test("togglePause clears queue and keeps state",()=>{
  const g=newGame();resetLen3(g,{x:0,y:0});
  queueDirection(g,"up");queueDirection(g,"left");
  assert.equal(togglePause(g),"paused");assert.equal(g.status,"paused");assert.deepEqual(g.queue,[]);
  const s=getSnapshot(g);
  assert.equal(stepGame(g,g.intervalMs).moved,false);assert.deepEqual(getSnapshot(g),s);
  assert.equal(togglePause(g),"running");assert.equal(g.status,"running");assert.deepEqual(g.queue,[]);
  assert.equal(g.direction,"right");
  const r=stepGame(g,g.intervalMs);assert.equal(r.moved,true);assert.deepEqual(g.snake[0],{x:6,y:10});assert.equal(g.direction,"right");
  assert.equal(togglePause(g),"paused");g.status="ready";assert.equal(togglePause(g),"ignored");
});

test("resetGame restores state",()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});stepGame(g,g.intervalMs);togglePause(g);
  resetGame(g);
  assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);assert.equal(g.score,0);
  assert.equal(g.length,3);assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);
  assert.equal(g.status,"ready");assert.equal(inSnake(g,g.food),false);
});

test("resetGame keeps random and calls it once each",()=>{
  let n=0;const rand=()=>{n++;return 0;};
  const g=createGame({random:rand});
  assert.equal(n,1);
  g.status="running";queueDirection(g,"up");
  resetGame(g);
  assert.equal(n,2);assert.equal(g.random,rand);assert.deepEqual(g.queue,[]);
});

test("getSnapshot deep copy",()=>{
  const g=newGame();resetLen3(g,{x:0,y:0});queueDirection(g,"up");
  const s=getSnapshot(g);
  s.snake[0].x=0;s.queue.push("left");s.score=99;s.food.x=19;
  assert.deepEqual(g.snake[0],{x:5,y:10});assert.deepEqual(g.queue,["up"]);
  assert.equal(g.score,0);assert.notEqual(g.food.x,19);
});
