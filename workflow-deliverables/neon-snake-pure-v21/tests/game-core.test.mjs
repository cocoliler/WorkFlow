import test from "node:test";
import assert from "node:assert/strict";
import core,{GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot} from "../src/core.js";
const coords=(s)=>s.map((p)=>p.x+","+p.y);
const seqRandom=(vals)=>{let i=0;return ()=>vals[(i++)%vals.length];};
function started(g){
  g.status="running";
  return g;
}
function rndGame(){
  const g=createGame(seqRandom([0.1,0.5]));
  return started(g);
}
test("constants match spec defaults",()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});
test("createGame initial state and default export",()=>{
  const g=createGame(seqRandom([0]));
  assert.deepEqual(coords(g.snake),["10,10","9,10","8,10"]);
  assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);assert.equal(g.score,0);
  assert.equal(g.length,3);assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);assert.equal(g.status,"ready");
  assert.equal(g.gridSize,20);
  assert.equal(core.GRID_SIZE,GRID_SIZE);assert.equal(core.createGame,createGame);
  assert.equal(typeof core.default,"object");
});
test("food is placed on a free cell, never on the snake",()=>{
  for(let i=0;i<20;i++){
    const g=createGame(()=>i/20);
    const c=g.food.x+","+g.food.y;
    assert.ok(!["10,10","9,10","8,10"].includes(c));
    assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
  }
});
test("queueDirection rejects input unless running",()=>{
  for(const status of ["ready","paused","over"]){
    const g=createGame(seqRandom([0]));g.status=status;
    assert.equal(queueDirection(g,"up"),"ignored");
    assert.deepEqual(g.queue,[]);assert.equal(g.direction,"right");
  }
});
test("queueDirection same direction is duplicate",()=>{
  const g=rndGame();
  assert.equal(queueDirection(g,"right"),"duplicate");
  assert.deepEqual(g.queue,[]);
});
test("queueDirection direct reversal is rejected",()=>{
  const g=rndGame();
  assert.equal(queueDirection(g,"left"),"reversal");
  assert.deepEqual(g.queue,[]);assert.equal(g.direction,"right");
});
test("queue accepts two turns then reports queue-full, keeping first two",()=>{
  const g=rndGame();
  assert.equal(queueDirection(g,"up"),"queued");
  assert.equal(queueDirection(g,"left"),"queued");
  assert.deepEqual(g.queue,["up","left"]);
  assert.equal(queueDirection(g,"left"),"duplicate");
  assert.equal(queueDirection(g,"down"),"queue-full");
  assert.equal(queueDirection(g,"right"),"reversal");
  assert.deepEqual(g.queue,["up","left"]);
});
test("queueDirection compares against queue tail",()=>{
  const g=rndGame();
  assert.equal(queueDirection(g,"up"),"queued");
  assert.equal(queueDirection(g,"down"),"reversal");
  assert.deepEqual(g.queue,["up"]);
  assert.equal(queueDirection(g,"left"),"queued");
  assert.deepEqual(g.queue,["up","left"]);
});
test("non-running status or short dt does not move or mutate",()=>{
  const g=rndGame();
  assert.equal(stepGame(g).moved,false);
  assert.equal(stepGame(g,50).moved,false);
  assert.deepEqual(coords(g.snake),["10,10","9,10","8,10"]);
  g.status="paused";
  assert.equal(stepGame(g,999).moved,false);
  assert.deepEqual(coords(g.snake),["10,10","9,10","8,10"]);
});
test("dt is independent per call and never accumulates",()=>{
  const g=rndGame();
  for(let i=0;i<5;i++)assert.equal(stepGame(g,60).moved,false);
  assert.deepEqual(coords(g.snake),["10,10","9,10","8,10"]);
  assert.equal(stepGame(g,160).moved,true);
  assert.deepEqual(coords(g.snake),["11,10","10,10","9,10"]);
});
test("each step consumes at most one queued turn",()=>{
  const g=rndGame();
  queueDirection(g,"up");queueDirection(g,"left");
  assert.equal(stepGame(g,160).moved,true);
  assert.deepEqual(g.queue,["left"]);assert.equal(g.direction,"up");
  assert.deepEqual(coords(g.snake),["10,9","10,10","9,10"]);
  assert.equal(stepGame(g,160).moved,true);
  assert.deepEqual(g.queue,[]);assert.equal(g.direction,"left");
  assert.deepEqual(coords(g.snake),["9,9","10,9","10,10"]);
});
test("eating grows the snake, scores, levels up and speeds up",()=>{
  const g=rndGame();
  g.snake=[{x:4,y:4},{x:3,y:4},{x:2,y:4}];g.food={x:5,y:4};g.length=3;
  const lb=g.speedLevel;
  assert.equal(stepGame(g,160).moved,true);
  assert.equal(g.snake.length,4);assert.equal(g.score,SCORE_PER_FOOD);
  assert.equal(g.length,4);assert.equal(g.speedLevel,lb+1);assert.equal(g.intervalMs,150);
  assert.ok(!coords(g.snake).includes(g.food.x+","+g.food.y));
});
test("interval caps at 70ms while growth and score continue",()=>{
  const g=rndGame();
  g.snake=[{x:1,y:1},{x:0,y:1}];g.length=2;
  for(let i=0;i<10;i++){
    g.food={x:g.snake[0].x+1,y:g.snake[0].y};
    const len=g.snake.length;
    assert.equal(stepGame(g,70).moved,true);
    assert.equal(g.snake.length,len+1);
  }
  assert.equal(g.length,12);assert.equal(g.score,100);assert.equal(g.speedLevel,11);assert.equal(g.intervalMs,70);
});
test("repeated eating reaches the 70ms floor",()=>{
  const g=rndGame();
  g.snake=[{x:0,y:0}];
  let lb=g.speedLevel;
  for(let i=0;i<10;i++){
    g.food={x:g.snake[0].x+1,y:0};
    assert.equal(stepGame(g,70).moved,true);
    lb=lb+1;
    assert.equal(g.speedLevel,lb);
  }
  assert.equal(g.intervalMs,MIN_INTERVAL_MS);
});
test("hitting a wall ends the game and clears the queue",()=>{
  const g=rndGame();
  g.snake=[{x:19,y:0},{x:18,y:0},{x:17,y:0}];
  g.direction="right";g.queue=["up"];g.status="running";
  const r=stepGame(g,160);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);
});
test("hitting the body ends the game and clears the queue",()=>{
  const g=rndGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.direction="right";g.queue=["up"];g.status="running";
  const r=stepGame(g,160);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);
});
test("snake may move into the cell vacated by its tail",()=>{
  const g=rndGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];
  g.direction="left";g.queue=[];g.status="running";
  assert.equal(stepGame(g,160).moved,true);
  assert.deepEqual(coords(g.snake),["4,5","5,5","5,6","4,6"]);
  assert.equal(g.status,"running");
});
test("togglePause only swaps running and paused and clears queue",()=>{
  const g=rndGame();
  queueDirection(g,"up");queueDirection(g,"left");
  assert.equal(togglePause(g),"paused");assert.equal(g.status,"paused");assert.deepEqual(g.queue,[]);
  assert.equal(togglePause(g),"running");assert.equal(g.status,"running");assert.deepEqual(g.queue,[]);
  g.status="ready";assert.equal(togglePause(g),"ready");assert.equal(g.status,"ready");
  g.status="over";assert.equal(togglePause(g),"over");assert.equal(g.status,"over");
});
test("resetGame restores the whole initial state",()=>{
  const g=rndGame();
  g.score=70;g.length=9;g.speedLevel=8;g.intervalMs=80;g.queue=["up"];g.status="over";g.gameOver=true;
  resetGame(g,seqRandom([0]));
  assert.deepEqual(coords(g.snake),["10,10","9,10","8,10"]);
  assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);assert.equal(g.score,0);
  assert.equal(g.length,3);assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);
  assert.equal(g.status,"ready");assert.equal(g.gameOver,false);
});
test("getSnapshot returns a deep copy",()=>{
  const g=rndGame();
  queueDirection(g,"up");
  const s=getSnapshot(g);
  s.queue.push("left");s.snake[0].x=99;if(s.food)s.food.x=123;
  assert.deepEqual(g.queue,["up"]);
  assert.equal(g.snake[0].x,10);
  assert.notEqual(g.food.x,123);
});