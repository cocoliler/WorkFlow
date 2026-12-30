import test from "node:test";
import assert from "node:assert/strict";
import core,{GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot} from "../src/core.js";
const newGame=()=>createGame({random:()=>0});
function resetLen3(g,food={x:6,y:10}){
  g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];g.direction="right";g.queue=[];g.length=3;g.food={...food};g.status="running";
}
test("constants",()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});
test("default export",()=>{
  assert.equal(typeof core,"object");assert.equal(core.createGame,createGame);assert.equal(core.stepGame,stepGame);
  assert.equal(core.queueDirection,queueDirection);assert.equal(core.togglePause,togglePause);
  assert.equal(core.resetGame,resetGame);assert.equal(core.getSnapshot,getSnapshot);assert.equal(core.GRID_SIZE,20);
});
test("initial state",()=>{
  const g=newGame();assert.equal(g.gridSize,20);assert.equal(g.status,"ready");assert.equal(g.direction,"right");
  assert.deepEqual(g.queue,[]);assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.equal(g.score,0);assert.equal(g.length,3);assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);
});
test("food never on snake",()=>{
  for(const r of [0,0.01,0.1,0.5,0.99,0.999999]){
    const g=createGame({random:()=>r});const hit=g.snake.some(p=>p.x===g.food.x&&p.y===g.food.y);
    assert.equal(hit,false);assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
  }
});
test("non-running ignores input",()=>{
  for(const st of ["ready","paused","over"]){
    const g=newGame();g.status=st;g.queue=["up"];
    assert.equal(queueDirection(g,"left"),"ignored");assert.deepEqual(g.queue,["up"]);
  }
});
test("rejects direct reversal",()=>{
  const g=newGame();resetLen3(g);
  assert.equal(queueDirection(g,"left"),"reversal");assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);
});
test("ignores duplicate",()=>{
  const g=newGame();resetLen3(g);
  assert.equal(queueDirection(g,"up"),"queued");
  assert.equal(queueDirection(g,"up"),"duplicate");assert.deepEqual(g.queue,["up"]);
});
test("queue capacity 2 and full drops newest",()=>{
  const g=newGame();resetLen3(g);
  assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  assert.equal(queueDirection(g,"left"),"duplicate");assert.deepEqual(g.queue,["up","left"]);
  assert.equal(queueDirection(g,"down"),"queue-full");assert.deepEqual(g.queue,["up","left"]);
  assert.equal(queueDirection(g,"right"),"reversal");assert.deepEqual(g.queue,["up","left"]);
});
test("reversal compared against queue tail",()=>{
  const g=newGame();resetLen3(g);
  assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"down"),"reversal");assert.deepEqual(g.queue,["up"]);
  assert.equal(queueDirection(g,"left"),"queued");assert.deepEqual(g.queue,["up","left"]);
});
test("one direction consumed per step",()=>{
  const g=newGame();resetLen3(g);
  assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");assert.deepEqual(g.queue,["up","left"]);
  stepGame(g,g.intervalMs);assert.equal(g.direction,"up");assert.deepEqual(g.snake[0],{x:5,y:9});assert.deepEqual(g.queue,["left"]);
  stepGame(g,g.intervalMs);assert.equal(g.direction,"left");assert.deepEqual(g.snake[0],{x:4,y:9});assert.deepEqual(g.queue,[]);
});
test("short dt does not accumulate",()=>{
  const g=newGame();resetLen3(g);
  for(let i=0;i<60;i++)assert.equal(stepGame(g,g.intervalMs-1).moved,false);
  assert.deepEqual(g.snake[0],{x:5,y:10});
  assert.equal(stepGame(g,g.intervalMs).moved,true);assert.deepEqual(g.snake[0],{x:6,y:10});
});
test("non-running or early dt never moves",()=>{
  for(const st of ["ready","paused","over"]){
    const g=newGame();g.status=st;
    assert.deepEqual(stepGame(g),{moved:false,gameOver:false});assert.deepEqual(g.snake[0],{x:10,y:10});
  }
  const g=newGame();g.status="running";
  assert.equal(stepGame(g,159).moved,false);assert.deepEqual(g.snake[0],{x:10,y:10});
});
test("eating grows scores and accelerates",()=>{
  const g=newGame();resetLen3(g);
  const r=stepGame(g,g.intervalMs);assert.equal(r.moved,true);assert.equal(r.ate,true);
  assert.equal(g.length,4);assert.equal(g.score,10);assert.equal(g.speedLevel,2);assert.equal(g.intervalMs,150);
  assert.notDeepEqual(g.food,{x:6,y:10});assert.equal(g.snake.some(p=>p.x===g.food.x&&p.y===g.food.y),false);
});
test("continuous eating reaches 70ms cap",()=>{
  const g=newGame();
  for(let i=0;i<10;i++){resetLen3(g,{x:6,y:10});assert.equal(stepGame(g,g.intervalMs).moved,true);assert.equal(g.length,4);}
  assert.equal(g.score,100);assert.equal(g.speedLevel,11);assert.equal(g.intervalMs,70);
  resetLen3(g,{x:6,y:10});assert.equal(stepGame(g,70).moved,true);
  assert.equal(g.score,110);assert.equal(g.speedLevel,12);assert.equal(g.length,4);assert.equal(g.intervalMs,70);
});
test("wall collision ends game and clears queue",()=>{
  const g=newGame();g.snake=[{x:19,y:0},{x:18,y:0},{x:17,y:0}];g.direction="right";g.queue=["up"];g.status="running";g.food={x:1,y:1};
  assert.deepEqual(stepGame(g,g.intervalMs),{moved:false,gameOver:true});
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);assert.deepEqual(g.snake[0],{x:19,y:0});
});
test("self collision ends game and clears queue",()=>{
  const g=newGame();g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.direction="right";g.queue=["up"];g.food={x:1,y:1};g.status="running";
  assert.deepEqual(stepGame(g,g.intervalMs),{moved:false,gameOver:true});
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);
});
test("may enter vacated tail cell",()=>{
  const g=newGame();g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];g.direction="left";g.queue=[];g.length=4;g.food={x:12,y:12};g.status="running";
  assert.equal(stepGame(g,g.intervalMs).moved,true);assert.equal(g.status,"running");
  assert.deepEqual(g.snake[0],{x:4,y:5});assert.equal(g.length,4);
});
test("pause clears queue and keeps state",()=>{
  const g=newGame();resetLen3(g);assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  assert.equal(togglePause(g),"paused");assert.equal(g.status,"paused");assert.deepEqual(g.queue,[]);
  const snap=getSnapshot(g);assert.equal(stepGame(g,g.intervalMs).moved,false);assert.deepEqual(getSnapshot(g),snap);
  assert.deepEqual(g.snake[0],{x:5,y:10});assert.equal(togglePause(g),"resumed");assert.equal(g.status,"running");
  assert.deepEqual(g.queue,[]);stepGame(g,g.intervalMs);assert.equal(g.direction,"right");assert.deepEqual(g.snake[0],{x:6,y:10});
});
test("togglePause ignored outside running/paused",()=>{
  for(const st of ["ready","over"]){const g=newGame();g.status=st;assert.equal(togglePause(g),"ignored");assert.equal(g.status,st);}
});
test("resetGame restores state and keeps random",()=>{
  let n=0;const rnd=()=>{n++;return 0.5;};
  const g=createGame({random:rnd});assert.equal(n,1);
  g.score=50;g.length=6;g.speedLevel=5;g.intervalMs=120;g.status="over";g.direction="up";g.queue=["left"];g.snake=[{x:1,y:1}];
  const r=resetGame(g);
  assert.equal(g.random,rnd);assert.equal(n,2);
  assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);assert.equal(g.status,"ready");
  assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);assert.equal(g.score,0);assert.equal(g.length,3);
  assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);assert.equal(g.snake.some(p=>p.x===g.food.x&&p.y===g.food.y),false);
  assert.equal(r,g);assert.equal(queueDirection(g,"up"),"ignored");
});
test("resetGame clears queue from running game",()=>{
  const g=newGame();resetLen3(g);assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  resetGame(g);assert.deepEqual(g.queue,[]);assert.equal(g.status,"ready");assert.equal(g.direction,"right");
});
test("getSnapshot is a deep copy",()=>{
  const g=newGame();resetLen3(g);assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  const s=getSnapshot(g);
  assert.deepEqual(s.snake,g.snake);assert.deepEqual(s.queue,["up","left"]);assert.deepEqual(s.food,g.food);
  s.snake[0].x=99;s.queue.push("down");s.food.x=98;s.score=7;
  assert.equal(g.snake[0].x,5);assert.deepEqual(g.queue,["up","left"]);assert.equal(g.food.x,6);assert.equal(g.score,0);
  assert.equal(g.snake[0]===s.snake[0],false);assert.equal(g.food===s.food,false);
});
test("multiple frames without step keep position and queue",()=>{
  const g=newGame();resetLen3(g);assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  const before=getSnapshot(g);
  for(let i=0;i<5;i++)assert.equal(stepGame(g,g.intervalMs-1).moved,false);
  assert.deepEqual(getSnapshot(g),before);
  stepGame(g,g.intervalMs);assert.equal(g.direction,"up");assert.deepEqual(g.queue,["left"]);
  assert.deepEqual(g.snake[0],{x:5,y:9});
  stepGame(g,g.intervalMs/2);assert.deepEqual(g.snake[0],{x:5,y:9});
});
