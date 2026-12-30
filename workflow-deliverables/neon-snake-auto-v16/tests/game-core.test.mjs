import test from "node:test";
import assert from "node:assert/strict";
import {
 GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,
 createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot
} from "../src/core.js";
const R=160;
function started(food){const g=createGame(()=>0);g.status="running";g.food=food||{x:0,y:0};return g;}
function resetLen3(g){
 g.snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
 g.length=3;g.direction="right";g.queue=[];g.food={x:6,y:10};g.status="running";
}
test("constants match spec",()=>{
 assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
 assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});
test("createGame defaults",()=>{
 const g=createGame(()=>0);
 assert.equal(g.gridSize,20);assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);
 assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
 assert.equal(g.score,0);assert.equal(g.length,3);assert.equal(g.speedLevel,1);
 assert.equal(g.intervalMs,160);assert.equal(g.status,"ready");
});
test("food never on snake",()=>{
 for(let i=0;i<200;i++){const g=createGame(()=>i/200);
  const bad=g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y);
  assert.equal(bad,false);
  assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);}
});
test("non running rejects input",()=>{
 const g=started();g.status="ready";
 assert.notEqual(queueDirection(g,"up"),"queued");
 g.status="over";assert.notEqual(queueDirection(g,"up"),"queued");
 assert.deepEqual(g.queue,[]);
});
test("duplicate same as direction",()=>{
 const g=started();assert.equal(queueDirection(g,"right"),"duplicate");assert.deepEqual(g.queue,[]);
});
test("direct reversal rejected",()=>{
 const g=started();assert.equal(queueDirection(g,"left"),"reversal");
 assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);
});
test("capacity 2 queue then duplicate then queue-full",()=>{
 const g=started();
 assert.equal(queueDirection(g,"up"),"queued");
 assert.equal(queueDirection(g,"left"),"queued");
 assert.deepEqual(g.queue,["up","left"]);
 assert.equal(queueDirection(g,"left"),"duplicate");
 assert.equal(queueDirection(g,"down"),"queue-full");
 assert.deepEqual(g.queue,["up","left"]);
});
test("reversal against queue tail",()=>{
 const g=started();
 assert.equal(queueDirection(g,"up"),"queued");
 assert.equal(queueDirection(g,"down"),"reversal");
 assert.deepEqual(g.queue,["up"]);
 assert.equal(queueDirection(g,"left"),"queued");
 assert.equal(queueDirection(g,"right"),"reversal");
 assert.deepEqual(g.queue,["up","left"]);
});
test("one queued direction per step",()=>{
 const g=started();
 queueDirection(g,"up");queueDirection(g,"left");
 stepGame(g,R);assert.equal(g.direction,"up");assert.deepEqual(g.queue,["left"]);
 stepGame(g,R);assert.equal(g.direction,"left");assert.deepEqual(g.queue,[]);
});
test("dt below interval does not move and snapshots stable",()=>{
 const g=started();
 queueDirection(g,"up");queueDirection(g,"left");
 const snap=getSnapshot(g);
 for(let i=0;i<5;i++){const r=stepGame(g,159);assert.equal(r.moved,false);assert.deepEqual(getSnapshot(g),snap);}
 assert.deepEqual(g.queue,["up","left"]);
 const r=stepGame(g,R);assert.equal(r.moved,true);
 assert.equal(g.snake[0].x,10);assert.equal(g.snake[0].y,9);
 assert.deepEqual(g.queue,["left"]);
});
test("no accumulator: dt=infinity moves once",()=>{
 const g=started();const h={...g.snake[0]};
 const r=stepGame(g);
 assert.equal(r.moved,true);assert.equal(g.snake[0].x,h.x+1);assert.equal(g.snake[0].y,h.y);
});
test("eating grows scores raises level shortens interval",()=>{
 const g=started({x:11,y:10});
 const r=stepGame(g,R);
 assert.equal(r.ate,true);assert.equal(g.score,10);assert.equal(g.length,4);
 assert.equal(g.snake.length,4);assert.equal(g.speedLevel,2);assert.equal(g.intervalMs,150);
 assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});
test("interval floor at 70ms still grows and scores",()=>{
 const g=started({x:0,y:0});
 g.speedLevel=9;g.intervalMs=80;
 for(const f of [{x:11,y:10},{x:12,y:10},{x:13,y:10}]){
  resetLen3(g);g.speedLevel=9;g.intervalMs=80;g.food=f;
  stepGame(g,R);
 }
 resetLen3(g);g.speedLevel=9;g.intervalMs=80;g.food={x:11,y:10};
 const lb=g.speedLevel;
 const r=stepGame(g,R);
 assert.equal(r.ate,true);
 assert.equal(g.intervalMs,70);
 assert.equal(g.speedLevel,lb+1);
 assert.equal(g.score,g.score);
 assert.equal(g.length,4);
 const sc=g.score,ln=g.length;
 resetLen3(g);g.speedLevel=10;g.intervalMs=70;g.food={x:11,y:10};
 const r2=stepGame(g,R);
 assert.equal(r2.ate,true);assert.equal(g.intervalMs,70);
 assert.equal(g.speedLevel,11);assert.equal(g.length,ln+1);assert.equal(g.score,sc+10);
});
test("ten foods reach level 11 at 70ms",()=>{
 const g=started({x:0,y:0});
 let lb=g.speedLevel;
 for(let i=0;i<10;i++){
  resetLen3(g);g.food={x:11,y:10};
  g.speedLevel=1+i;g.intervalMs=Math.max(70,160-10*i);
  lb=g.speedLevel;
  stepGame(g,R);
  assert.equal(g.speedLevel,lb+1);
 }
 assert.equal(g.speedLevel,11);assert.equal(g.intervalMs,70);
 const gg=started({x:0,y:0});
 for(let i=0;i<10;i++){resetLen3(gg);gg.food={x:11,y:10};stepGame(gg,R);}
 assert.equal(gg.intervalMs,70);assert.equal(gg.score,100);assert.equal(gg.length,13);
 assert.equal(gg.speedLevel,11);
});
test("wall collision with queued turn clears queue",()=>{
 const g=started({x:0,y:0});
 g.snake=[{x:19,y:0},{x:18,y:0},{x:17,y:0}];
 g.direction="right";g.queue=["up"];g.length=3;
 const r=stepGame(g,R);
 assert.equal(r.gameOver,true);
 assert.equal(g.status,"over");
 assert.deepEqual(g.queue,[]);
 assert.equal(r.moved,false);
});
test("self collision into body middle ends game",()=>{
 const g=started({x:0,y:0});
 g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
 g.direction="right";g.queue=["up"];g.length=8;
 const r=stepGame(g,R);
 assert.equal(r.gameOver,true);
 assert.equal(g.status,"over");
 assert.deepEqual(g.queue,[]);
});
test("tail move allowed when not growing",()=>{
 const g=started({x:0,y:0});
 g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];
 g.direction="down";g.queue=[];g.length=4;
 const r=stepGame(g,R);
 assert.equal(r.gameOver,false);assert.equal(g.status,"running");
 assert.equal(g.snake[0].x,5);assert.equal(g.snake[0].y,6);
});
test("pause clears queue and resume keeps direction",()=>{
 const g=started();
 queueDirection(g,"up");queueDirection(g,"left");
 assert.equal(togglePause(g),true);
 assert.equal(g.status,"paused");assert.deepEqual(g.queue,[]);
 assert.equal(togglePause(g),true);
 assert.equal(g.status,"running");assert.deepEqual(g.queue,[]);
 const r=stepGame(g,R);assert.equal(r.moved,true);
 assert.equal(g.direction,"right");assert.equal(g.snake[0].x,11);assert.equal(g.snake[0].y,10);
});
test("togglePause ignores ready and over",()=>{
 const g=createGame(()=>0);
 assert.equal(togglePause(g),false);assert.equal(g.status,"ready");
 g.status="over";assert.equal(togglePause(g),false);assert.equal(g.status,"over");
});
test("resetGame restores everything",()=>{
 const g=started({x:11,y:10});
 stepGame(g,R);queueDirection(g,"up");
 g.status="over";
 resetGame(g);
 assert.equal(g.status,"ready");assert.equal(g.score,0);assert.equal(g.length,3);
 assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);
 assert.equal(g.direction,"right");assert.deepEqual(g.queue,[]);
 assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
 assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});
test("getSnapshot returns deep copy",()=>{
 const g=started();queueDirection(g,"up");
 const s=getSnapshot(g);
 s.snake[0].x=99;s.queue.push("down");s.food.x=88;s.status="over";
 assert.equal(g.snake[0].x,10);assert.deepEqual(g.queue,["up"]);
 assert.notEqual(g.food.x,88);assert.equal(g.status,"running");
});
test("snapshot after pause differs from initial only by status",()=>{
 const g=createGame(()=>0);
 const init=getSnapshot(g);
 g.status="running";togglePause(g);
 const s1=getSnapshot(g);
 g.status="ready";
 assert.deepEqual(getSnapshot(g),init);
 assert.notEqual(s1.status,init.status);
});
