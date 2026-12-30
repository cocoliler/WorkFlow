import test from 'node:test';
import assert from 'node:assert/strict';
import {
  GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,
  createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot
} from '../src/core.js';

const seq=rnds=>{let i=0;return ()=>rnds[i++%rnds.length];};
const near=()=>seq([0.25,0.5,0.75,0.125,0.375,0.625,0.875]);

function snakeGame(){
  const g=createGame({random:near()});
  g.status='running';
  return g;
}

function freshForEat(g){
  g.snake=[{x:5,y:10},{x:4,y:10},{x:3,y:10}];
  g.length=g.snake.length;
  g.direction='right';
  g.queue=[];
  g.food={x:6,y:10};
}

test('T01 常量与 20x20 默认棋盘 / 160ms 初始间隔',()=>{
  assert.equal(GRID_SIZE,20);
  assert.equal(BASE_INTERVAL_MS,160);
  assert.equal(INTERVAL_STEP_MS,10);
  assert.equal(MIN_INTERVAL_MS,70);
  assert.equal(SCORE_PER_FOOD,10);
  assert.equal(MAX_DIRECTION_QUEUE,2);
  const g=createGame({random:near()});
  assert.equal(g.gridSize,20);
  assert.equal(g.intervalMs,160);
  assert.equal(g.status,'ready');
  assert.equal(g.snake.length,3);
  assert.equal(g.length,g.snake.length);
  assert.equal(g.score,0);
  assert.equal(g.speedLevel,0);
  assert.deepEqual(g.queue,[]);
  assert.equal(g.snake[0].x,g.snake[1].x+1);
});

test('T02 食物只生成在空格上且位于棋盘内',()=>{
  for(let i=0;i<200;i++){
    const g=createGame({random:near()});
    assert.notEqual(g.food,null);
    assert.ok(g.food.x>=0&&g.food.x<20&&g.food.y>=0&&g.food.y<20);
    for(const s of g.snake){
      assert.equal(!(s.x===g.food.x&&s.y===g.food.y),true);
    }
  }
  const g=snakeGame();
  assert.notEqual(g.food,null);
  assert.ok(g.food.x>=0&&g.food.x<g.gridSize&&g.food.y>=0&&g.food.y<g.gridSize);
  assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('T03 非 running 状态拒绝推进且不移动',()=>{
  const g=createGame({random:near()});
  const before=getSnapshot(g);
  assert.equal(stepGame(g,160).moved,false);
  assert.equal(g.status,'ready');
  assert.deepEqual(getSnapshot(g),before);
  g.status='paused';
  assert.equal(stepGame(g,160).moved,false);
  g.status='over';
  assert.equal(stepGame(g,160).moved,false);
  assert.deepEqual(getSnapshot(g),before);
});

test('T04 同向输入返回 duplicate，不占用队列',()=>{
  const g=snakeGame();
  assert.equal(queueDirection(g,'right'),'duplicate');
  assert.deepEqual(g.queue,[]);
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'up'),'duplicate');
  assert.deepEqual(g.queue,['up']);
  assert.equal(queueDirection(g,'left'),'queued');
  assert.equal(queueDirection(g,'left'),'duplicate');
  assert.deepEqual(g.queue,['up','left']);
});

test('T05 直接 180 度反向返回 reversal，队列不变',()=>{
  const g=snakeGame();
  assert.equal(queueDirection(g,'left'),'reversal');
  assert.deepEqual(g.queue,[]);
  assert.equal(g.direction,'right');
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'down'),'reversal');
  assert.deepEqual(g.queue,['up']);
});

test('T06 容量为 2；满队列时新输入返回 queue-full 且前两条保留',()=>{
  const g=snakeGame();
  assert.equal(queueDirection(g,'up'),'queued');
  assert.equal(queueDirection(g,'left'),'queued');
  assert.deepEqual(g.queue,['up','left']);
  assert.equal(queueDirection(g,'down'),'queue-full');
  assert.deepEqual(g.queue,['up','left']);
});

test('T07 以队尾为参考判定反转：满队列 [up,left] 再输入 right 返回 reversal',()=>{
  const g=snakeGame();
  queueDirection(g,'up');
  queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  assert.equal(queueDirection(g,'right'),'reversal');
  assert.deepEqual(g.queue,['up','left']);
});

test('T08 每节拍最多消费 1 条转向，先上后左',()=>{
  const g=snakeGame();
  freshForEat(g);
  g.food={x:19,y:19};
  queueDirection(g,'up');
  queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  const r1=stepGame(g,160);
  assert.equal(r1.moved,true);
  assert.deepEqual(g.queue,['left']);
  assert.equal(g.direction,'up');
  assert.equal(g.snake[0].x,5);
  assert.equal(g.snake[0].y,9);
  const r2=stepGame(g,160);
  assert.equal(r2.moved,true);
  assert.deepEqual(g.queue,[]);
  assert.equal(g.direction,'left');
  assert.equal(g.snake[0].x,4);
  assert.equal(g.snake[0].y,9);
});

test('T09 未到间隔时多次调用不移动不累计，到期后仅前进一步',()=>{
  const g=snakeGame();
  freshForEat(g);
  g.food={x:19,y:19};
  queueDirection(g,'up');
  queueDirection(g,'left');
  const before=getSnapshot(g);
  for(let i=0;i<5;i++){
    assert.equal(stepGame(g,60).moved,false);
    assert.deepEqual(getSnapshot(g),before);
    assert.deepEqual(g.queue,['up','left']);
  }
  const r=stepGame(g,160);
  assert.equal(r.moved,true);
  assert.equal(g.direction,'up');
  assert.deepEqual(g.queue,['left']);
  assert.equal(g.snake[0].x,before.snake[0].x);
  assert.equal(g.snake[0].y,before.snake[0].y-1);
});

test('T10 进食：分数 +10、长度 +1、等级 +1、间隔 -10',()=>{
  const g=snakeGame();
  freshForEat(g);
  const r=stepGame(g,160);
  assert.equal(r.moved,true);
  assert.equal(r.ate,true);
  assert.equal(g.score,10);
  assert.equal(g.length,4);
  assert.equal(g.snake.length,4);
  assert.equal(g.speedLevel,1);
  assert.equal(g.intervalMs,150);
  assert.equal(g.snake[0].x,6);
  assert.equal(g.snake[0].y,10);
  assert.notEqual(g.food,null);
  assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('T11 连续进食推进速度等级直至 70ms 封顶',()=>{
  const g=snakeGame();
  for(let i=0;i<9;i++){
    freshForEat(g);
    const r=stepGame(g,g.intervalMs);
    assert.equal(r.ate,true);
    assert.equal(g.length,4);
    assert.equal(g.snake.length,4);
    assert.equal(g.intervalMs,Math.max(70,160-10*(i+1)));
    assert.equal(g.speedLevel,i+1);
  }
  assert.equal(g.intervalMs,70);
  assert.equal(g.score,90);
});

test('T12 达到 70ms 封顶后继续进食仍成长计分且间隔不变',()=>{
  const g=snakeGame();
  for(let i=0;i<9;i++){
    freshForEat(g);
    stepGame(g,g.intervalMs);
  }
  assert.equal(g.intervalMs,70);
  freshForEat(g);
  const scoreBefore=g.score;
  const r=stepGame(g,g.intervalMs);
  assert.equal(r.ate,true);
  assert.equal(g.length,4);
  assert.equal(g.snake.length,4);
  assert.equal(g.score,scoreBefore+10);
  assert.equal(g.speedLevel,10);
  assert.equal(g.intervalMs,70);
});

test('T13 撞墙结束：清空队列',()=>{
  const g=snakeGame();
  g.snake=[{x:19,y:5},{x:18,y:5},{x:17,y:5}];
  g.length=3;
  g.direction='right';
  g.status='running';
  g.queue=[];
  g.food={x:5,y:10};
  const r=stepGame(g,160);
  assert.equal(r.gameOver,true);
  assert.equal(r.moved,false);
  assert.equal(g.status,'over');
  assert.deepEqual(g.queue,[]);
});

test('T14 自撞身体中部结束（不得以尾格判定）',()=>{
  const g=snakeGame();
  g.snake=[{x:5,y:5},{x:5,y:6},{x:6,y:6},{x:6,y:5},{x:6,y:4},{x:5,y:4},{x:4,y:4},{x:4,y:5}];
  g.length=g.snake.length;
  g.direction='right';
  g.queue=['up'];
  g.food={x:15,y:15};
  g.status='running';
  const r=stepGame(g,160);
  assert.equal(r.gameOver,true);
  assert.equal(r.moved,false);
  assert.equal(g.status,'over');
  assert.deepEqual(g.queue,[]);
});

test('T15 暂停与恢复清空队列，恢复后沿原方向移动',()=>{
  const g=snakeGame();
  freshForEat(g);
  g.food={x:19,y:19};
  queueDirection(g,'up');
  queueDirection(g,'left');
  assert.deepEqual(g.queue,['up','left']);
  togglePause(g);
  assert.equal(g.status,'paused');
  assert.deepEqual(g.queue,[]);
  togglePause(g);
  assert.equal(g.status,'running');
  assert.deepEqual(g.queue,[]);
  const r=stepGame(g,160);
  assert.equal(r.moved,true);
  assert.equal(g.direction,'right');
  assert.equal(g.snake[0].x,6);
  assert.equal(g.snake[0].y,10);
});

test('T16 重新开始清空蛇、队列、分数、长度与速度',()=>{
  const g=snakeGame();
  freshForEat(g);
  stepGame(g,160);
  g.queue=['up'];
  g.status='over';
  resetGame(g);
  assert.equal(g.status,'ready');
  assert.equal(g.score,0);
  assert.equal(g.length,3);
  assert.equal(g.snake.length,3);
  assert.equal(g.speedLevel,0);
  assert.equal(g.intervalMs,160);
  assert.equal(g.direction,'right');
  assert.deepEqual(g.queue,[]);
  assert.notEqual(g.food,null);
  assert.equal(g.snake.some(s=>s.x===g.food.x&&s.y===g.food.y),false);
});

test('T17 getSnapshot 为深拷贝且不受后续变更影响',()=>{
  const g=snakeGame();
  freshForEat(g);
  queueDirection(g,'up');
  const snap=getSnapshot(g);
  snap.snake[0].x=99;
  snap.queue.push('down');
  snap.food.x=77;
  assert.equal(g.snake[0].x,5);
  assert.deepEqual(g.queue,['up']);
  assert.equal(g.food.x,6);
  const headY=snap.snake[0].y;
  stepGame(g,160);
  assert.notEqual(g.snake[0].y,headY);
  assert.equal(getSnapshot(g).snake.length,g.snake.length);
  assert.equal(getSnapshot(g).status,'running');
});
