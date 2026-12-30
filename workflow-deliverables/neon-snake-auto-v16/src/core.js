export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:"down",down:"up",left:"right",right:"left"};
const keys=o=>Object.keys(o);
export function createGame(random=Math.random){
 const snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
 const g={gridSize:GRID_SIZE,snake,direction:"right",queue:[],food:{x:0,y:0},score:0,length:snake.length,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random};
 g.food=spawnFood(g);
 return g;
}
function occupied(g,x,y){return g.snake.some(s=>s.x===x&&s.y===y);}
function spawnFood(g){
 const free=[];
 for(let y=0;y<g.gridSize;y++)for(let x=0;x<g.gridSize;x++)if(!occupied(g,x,y))free.push({x,y});
 if(!free.length)return {x:-1,y:-1};
 const r=typeof g.random==="function"?g.random():Math.random();
 const i=Math.min(free.length-1,Math.max(0,Math.floor(r*free.length)));
 return free[i];
}
export function queueDirection(game,dir){
 if(!DIRS[dir])return "invalid";
 if(game.status!=="running"&&game.status!=="ready"&&game.status!=="paused")return "ignored";
 const q=game.queue||(game.queue=[]);
 const ref=q.length?q[q.length-1]:game.direction;
 if(dir===ref)return "duplicate";
 if(dir===OPP[ref])return "reversal";
 if(q.length>=MAX_DIRECTION_QUEUE)return "queue-full";
 q.push(dir);
 return "queued";
}
export function stepGame(game,dt=Infinity){
 const res={moved:false,ate:false,gameOver:false,grew:false,levelUp:false};
 if(game.status!=="running")return res;
 const interval=game.intervalMs;
 if(typeof dt==="number"&&dt<interval)return res;
 let dir=game.direction;
 if(game.queue&&game.queue.length){dir=game.queue.shift();game.direction=dir;}
 const d=DIRS[dir]||DIRS[game.direction];
 const head=game.snake[0];
 const nh={x:head.x+d.x,y:head.y+d.y};
 const eating=nh.x===game.food.x&&nh.y===game.food.y;
 const body=game.snake;
 const willGrow=eating;
 const tail=body[body.length-1];
 let hit=false;
 if(nh.x<0||nh.y<0||nh.x>=game.gridSize||nh.y>=game.gridSize)hit=true;
 else for(let i=0;i<body.length;i++){
  const seg=body[i];
  if(!willGrow&&i===body.length-1)continue;
  if(seg.x===nh.x&&seg.y===nh.y){hit=true;break;}
 }
 if(hit){game.status="over";game.queue=[];res.gameOver=true;res.moved=false;return res;}
 body.unshift(nh);
 if(!eating)body.pop();
 res.moved=true;
 if(eating){
  res.ate=true;res.grew=true;
  game.score+=SCORE_PER_FOOD;
  game.length=body.length;
  game.speedLevel+=1;
  game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
  res.levelUp=true;
  game.food=spawnFood(game);
 }
 return res;
}
export function togglePause(game){
 if(game.status==="running"){game.status="paused";game.queue=[];return true;}
 if(game.status==="paused"){game.status="running";game.queue=[];return true;}
 return false;
}
export function resetGame(game){
 game.snake=[{x:10,y:10},{x:9,y:10},{x:8,y:10}];
 game.direction="right";
 game.queue=[];
 game.score=0;
 game.length=game.snake.length;
 game.speedLevel=1;
 game.intervalMs=BASE_INTERVAL_MS;
 game.status="ready";
 game.food=spawnFood(game);
 return game;
}
export function getSnapshot(game){
 return {
  gridSize:game.gridSize,
  snake:game.snake.map(s=>({x:s.x,y:s.y})),
  direction:game.direction,
  queue:game.queue.slice(),
  food:{x:game.food.x,y:game.food.y},
  score:game.score,
  length:game.length,
  speedLevel:game.speedLevel,
  intervalMs:game.intervalMs,
  status:game.status
 };
}
