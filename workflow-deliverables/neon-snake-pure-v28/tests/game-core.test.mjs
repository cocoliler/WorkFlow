import test from "node:test";
import assert from "node:assert/strict";
import core,{GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot} from "../src/core.js";
const newGame=()=>createGame({random:()=>0});
function resetLen3(g,food={x:6,y:10}){
  g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];
  g.direction="right";
  g.queue=[];
  g.length=3;
  g.food={...food};
  g.status="running";
}
test("常量固定",()=>{
  assert.equal(GRID_SIZE,20);assert.equal(BASE_INTERVAL_MS,160);assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);assert.equal(SCORE_PER_FOOD,10);assert.equal(MAX_DIRECTION_QUEUE,2);
});
test("默认导出可用",()=>{
  assert.equal(typeof core,"object");assert.equal(core.createGame,createGame);assert.equal(core.stepGame,stepGame);
  assert.equal(core.queueDirection,queueDirection);assert.equal(core.togglePause,togglePause);
  assert.equal(core.resetGame,resetGame);assert.equal(core.getSnapshot,getSnapshot);
});
test("初始状态",()=>{
  const g=newGame();
  assert.equal(g.gridSize,20);assert.equal(g.status,"ready");assert.equal(g.direction,"right");
  assert.deepEqual(g.queue,[]);assert.equal(g.score,0);assert.equal(g.length,3);
  assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);
  assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.ok(g.food&&!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
});
test("食物始终在空格",()=>{
  for(let i=0;i<50;i++){const g=createGame({random:()=>i/50});
    assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
    assert.ok(!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));}
});
test("非running拒绝排队",()=>{
  for(const st of ["ready","paused","over"]){const g=newGame();g.status=st;
    assert.equal(queueDirection(g,"up"),"ignored");assert.deepEqual(g.queue,[]);}
});
test("同向重复被忽略",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"right"),"duplicate");assert.deepEqual(g.queue,[]);
});
test("直接反向被拒绝",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"left"),"reversal");assert.deepEqual(g.queue,[]);assert.equal(g.direction,"right");
});
test("容量2与满队列丢弃",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"up"),"queued");assert.equal(queueDirection(g,"left"),"queued");
  assert.deepEqual(g.queue,["up","left"]);
  assert.equal(queueDirection(g,"left"),"duplicate");
  assert.equal(queueDirection(g,"down"),"queue-full");
  assert.equal(queueDirection(g,"right"),"reversal");
  assert.deepEqual(g.queue,["up","left"]);
});
test("按队尾比较反向",()=>{
  const g=newGame();g.status="running";
  assert.equal(queueDirection(g,"up"),"queued");
  assert.equal(queueDirection(g,"down"),"reversal");
  assert.deepEqual(g.queue,["up"]);
});
test("每步只消费1条",()=>{
  const g=newGame();resetLen3(g,{x:18,y:18});
  queueDirection(g,"up");queueDirection(g,"left");
  assert.deepEqual(g.queue,["up","left"]);
  let r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.direction,"up");
  assert.deepEqual(g.snake[0],{x:5,y:9});assert.deepEqual(g.queue,["left"]);
  r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.direction,"left");
  assert.deepEqual(g.snake[0],{x:4,y:9});assert.deepEqual(g.queue,[]);
});
test("短dt不累计,160ms移动1次",()=>{
  const g=newGame();resetLen3(g,{x:18,y:18});
  for(let i=0;i<60;i++){const r=stepGame(g,1);assert.equal(r.moved,false);}
  assert.deepEqual(g.snake[0],{x:5,y:10});
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.deepEqual(g.snake[0],{x:6,y:10});
});
test("非running与dt不足不移动",()=>{
  const g=newGame();assert.equal(stepGame(g).moved,false);assert.deepEqual(g.snake[0],{x:10,y:10});
  resetLen3(g,{x:18,y:18});
  assert.equal(stepGame(g,g.intervalMs-1).moved,false);
  assert.deepEqual(g.snake[0],{x:5,y:10});
  g.status="paused";assert.equal(stepGame(g,g.intervalMs).moved,false);
  assert.deepEqual(g.snake[0],{x:5,y:10});
});
test("进食后成长计分提速",()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});
  const oldFood={...g.food};
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.length,4);assert.equal(g.snake.length,4);
  assert.equal(g.score,10);assert.equal(g.speedLevel,2);assert.equal(g.intervalMs,150);
  assert.ok(g.food&&!(g.food.x===oldFood.x&&g.food.y===oldFood.y));
  assert.ok(!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
});
test("连续进食到70ms封顶",()=>{
  const g=newGame();
  for(let i=0;i<10;i++){
    resetLen3(g,{x:6,y:10});
    const r=stepGame(g,g.intervalMs);
    assert.equal(r.moved,true);assert.equal(g.length,4);
  }
  assert.equal(g.score,100);assert.equal(g.speedLevel,11);assert.equal(g.intervalMs,70);
  resetLen3(g,{x:6,y:10});
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.length,4);assert.equal(g.score,110);
  assert.equal(g.speedLevel,12);assert.equal(g.intervalMs,70);
});
test("撞墙结束并清队列",()=>{
  const g=createGame({random:()=>0});
  g.snake=[{x:19,y:0},{x:18,y:0},{x:17,y:0}];
  g.direction="right";g.queue=["up"];g.length=3;g.status="running";
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);
  assert.deepEqual(g.snake[0],{x:19,y:0});
});
test("自撞结束并清队列",()=>{
  const g=createGame({random:()=>0});
  g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.direction="right";g.queue=["up"];g.length=g.snake.length;g.food={x:1,y:1};g.status="running";
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.gameOver,true);assert.equal(r.moved,false);
  assert.equal(g.status,"over");assert.deepEqual(g.queue,[]);
});
test("非进食允许进入尾格",()=>{
  const g=createGame({random:()=>0});
  g.snake=[{x:5,y:5},{x:5,y:6},{x:4,y:6},{x:4,y:5}];
  g.direction="left";g.queue=[];g.length=4;g.food={x:12,y:12};g.status="running";
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.status,"running");
  assert.deepEqual(g.snake[0],{x:4,y:5});assert.equal(g.snake.length,4);
});
test("暂停清队列并保持快照",()=>{
  const g=newGame();resetLen3(g,{x:18,y:18});
  queueDirection(g,"up");queueDirection(g,"left");
  assert.deepEqual(g.queue,["up","left"]);
  const before=getSnapshot(g);
  assert.equal(togglePause(g),"paused");assert.equal(g.status,"paused");assert.deepEqual(g.queue,[]);
  for(let i=0;i<5;i++){assert.equal(stepGame(g,1000).moved,false);}
  const after=getSnapshot(g);
  assert.deepEqual(after.snake,before.snake);assert.deepEqual(after.queue,[]);assert.equal(after.direction,"right");
  assert.equal(togglePause(g),"resumed");assert.equal(g.status,"running");
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.moved,true);assert.equal(g.direction,"right");
  assert.deepEqual(g.snake[0],{x:6,y:10});assert.deepEqual(g.queue,[]);
});
test("ready/over无法暂停",()=>{
  const g=newGame();assert.equal(togglePause(g),"ignored");assert.equal(g.status,"ready");
  g.status="over";assert.equal(togglePause(g),"ignored");assert.equal(g.status,"over");
});
test("重置恢复初始状态",()=>{
  const g=newGame();resetLen3(g,{x:6,y:10});stepGame(g,g.intervalMs);
  queueDirection(g,"up");
  resetGame(g);
  assert.equal(g.status,"ready");assert.deepEqual(g.queue,[]);assert.equal(g.score,0);
  assert.equal(g.length,3);assert.equal(g.speedLevel,1);assert.equal(g.intervalMs,160);
  assert.equal(g.direction,"right");
  assert.deepEqual(g.snake,[{x:10,y:10},{x:9,y:10},{x:8,y:10}]);
  assert.ok(g.food&&!g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y));
});
test("重置保留random",()=>{
  let n=0;
  const rnd=()=>{n++;return 0;};
  const g=createGame({random:rnd});
  assert.equal(n,1);
  g.score=50;resetGame(g);
  assert.equal(n,2);assert.equal(g.random,rnd);
});
test("getSnapshot深拷贝",()=>{
  const g=newGame();resetLen3(g,{x:18,y:18});
  queueDirection(g,"up");
  const s=getSnapshot(g);
  assert.notEqual(s.snake,g.snake);assert.notEqual(s.snake[0],g.snake[0]);
  assert.notEqual(s.queue,g.queue);assert.notEqual(s.food,g.food);
  assert.deepEqual(s.snake,g.snake);assert.deepEqual(s.queue,g.queue);
  s.snake[0].x=99;s.queue.push("down");s.food.x=77;
  assert.equal(g.snake[0].x,5);assert.deepEqual(g.queue,["up"]);assert.equal(g.food.x,18);
});
test("同节拍多帧不推进",()=>{
  const g=newGame();resetLen3(g,{x:18,y:18});
  queueDirection(g,"up");queueDirection(g,"left");
  const q=["up","left"];
  for(let i=0;i<8;i++){assert.equal(stepGame(g,10).moved,false);assert.deepEqual(g.queue,q);}
  assert.deepEqual(g.snake[0],{x:5,y:10});
  assert.equal(stepGame(g,g.intervalMs).moved,true);
  assert.equal(g.queue.length,1);
});
test("默认dt=Infinity会推进",()=>{
  const g=newGame();resetLen3(g,{x:18,y:18});
  const r=stepGame(g);
  assert.equal(r.moved,true);assert.deepEqual(g.snake[0],{x:6,y:10});
});
