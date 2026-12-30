export const GRID_SIZE=20;
export const BASE_INTERVAL_MS=160;
export const INTERVAL_STEP_MS=10;
export const MIN_INTERVAL_MS=70;
export const SCORE_PER_FOOD=10;
export const MAX_DIRECTION_QUEUE=2;

const VECS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:'down',down:'up',left:'right',right:'left'};
const clamp=(v,min,max)=>Math.max(min,Math.min(max,v));
const isDir=d=>Object.prototype.hasOwnProperty.call(VECS,d);

function randomUnit(random){
  return clamp(Number(typeof random==='function'?random():Math.random()),0,0.999999999999);
}

function placeFood(game){
  const snake=game.snake;
  const gridSize=game.gridSize;
  if(snake.length>=gridSize*gridSize){game.food=null;return null;}
  const occupied=new Set(snake.map(s=>s.x+','+s.y));
  for(let i=0;i<4000;i++){
    const idx=Math.floor(randomUnit(game.random)*gridSize*gridSize);
    const cell={x:idx%gridSize,y:Math.floor(idx/gridSize)};
    if(!occupied.has(cell.x+','+cell.y)){game.food=cell;return cell;}
  }
  const free=[];
  for(let y=0;y<gridSize;y++)for(let x=0;x<gridSize;x++){
    if(!occupied.has(x+','+y))free.push({x,y});
  }
  if(!free.length){game.food=null;return null;}
  game.food=free[Math.floor(randomUnit(game.random)*free.length)];
  return game.food;
}

function baseSnake(gridSize){
  const cx=Math.floor(gridSize/2);
  const cy=Math.floor(gridSize/2);
  return [{x:cx,y:cy},{x:cx-1,y:cy},{x:cx-2,y:cy}];
}

export function createGame(options={}){
  const gridSize=options.gridSize||GRID_SIZE;
  const snake=baseSnake(gridSize);
  const game={
    gridSize,
    snake,
    direction:'right',
    queue:[],
    food:null,
    score:0,
    length:snake.length,
    speedLevel:0,
    intervalMs:BASE_INTERVAL_MS,
    status:'ready',
    random:typeof options.random==='function'?options.random:Math.random
  };
  placeFood(game);
  return game;
}

export function queueDirection(game,dir){
  if(!game||!isDir(dir))return 'rejected';
  const queue=game.queue;
  const ref=queue.length?queue[queue.length-1]:game.direction;
  if(dir===ref)return 'duplicate';
  if(dir===OPP[ref])return 'reversal';
  if(queue.length>=MAX_DIRECTION_QUEUE)return 'queue-full';
  queue.push(dir);
  return 'queued';
}

function hitsBody(game,nextHead,ate){
  const body=game.snake;
  const limit=ate?body.length:body.length-1;
  for(let i=0;i<limit;i++){
    if(body[i].x===nextHead.x&&body[i].y===nextHead.y)return true;
  }
  return false;
}

function endGame(game){
  game.status='over';
  game.queue=[];
}

export function stepGame(game,dt=Infinity){
  if(!game||game.status!=='running')return {moved:false,gameOver:false,ate:false};
  if(dt<game.intervalMs)return {moved:false,gameOver:false,ate:false};
  if(game.queue.length>0){
    const next=game.queue.shift();
    if(isDir(next))game.direction=next;
  }
  const v=VECS[game.direction]||VECS.right;
  const head=game.snake[0];
  const nextHead={x:head.x+v.x,y:head.y+v.y};
  if(nextHead.x<0||nextHead.y<0||nextHead.x>=game.gridSize||nextHead.y>=game.gridSize){
    endGame(game);
    return {moved:false,gameOver:true,ate:false};
  }
  const ate=!!game.food&&game.food.x===nextHead.x&&game.food.y===nextHead.y;
  if(hitsBody(game,nextHead,ate)){
    endGame(game);
    return {moved:false,gameOver:true,ate:false};
  }
  game.snake.unshift(nextHead);
  if(ate){
    game.score+=SCORE_PER_FOOD;
    game.speedLevel+=1;
    game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);
    placeFood(game);
  }else{
    game.snake.pop();
  }
  game.length=game.snake.length;
  return {moved:true,gameOver:false,ate};
}

export function togglePause(game){
  if(!game)return 'ready';
  if(game.status==='running'){game.status='paused';game.queue=[];}
  else if(game.status==='paused'){game.status='running';game.queue=[];}
  return game.status;
}

export function resetGame(game){
  if(!game)return createGame();
  const gridSize=game.gridSize||GRID_SIZE;
  const snake=baseSnake(gridSize);
  game.snake=snake;
  game.direction='right';
  game.queue=[];
  game.score=0;
  game.length=snake.length;
  game.speedLevel=0;
  game.intervalMs=BASE_INTERVAL_MS;
  game.status='ready';
  game.food=null;
  placeFood(game);
  return game;
}

export function getSnapshot(game){
  return {
    gridSize:game.gridSize,
    snake:game.snake.map(s=>({x:s.x,y:s.y})),
    direction:game.direction,
    queue:game.queue.slice(),
    food:game.food?{x:game.food.x,y:game.food.y}:null,
    score:game.score,
    length:game.length,
    speedLevel:game.speedLevel,
    intervalMs:game.intervalMs,
    status:game.status
  };
}
