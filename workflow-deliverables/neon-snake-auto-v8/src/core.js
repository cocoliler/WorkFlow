export const GRID_SIZE=20,BASE_INTERVAL_MS=160,INTERVAL_STEP_MS=10,MIN_INTERVAL_MS=70,SCORE_PER_FOOD=10,MAX_DIRECTION_QUEUE=2;
const D={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const O={up:'down',down:'up',left:'right',right:'left'};
const clone=(s)=>s.map((c)=>({x:c.x,y:c.y}));
const IN=(p,n)=>p.x>=0&&p.y>=0&&p.x<n&&p.y<n;
const hit=(p,s)=>s.some((c)=>c.x===p.x&&c.y===p.y);
function ri(r,n){const v=typeof r==='function'?Number(r()):Math.random();return Number.isFinite(v)&&v>=0&&v<1?Math.min(n-1,Math.floor(v*n)):0;}
function spawnFood(g){const free=[];for(let y=0;y<g.gridSize;y+=1)for(let x=0;x<g.gridSize;x+=1)if(!hit({x,y},g.snake))free.push({x,y});if(!free.length)return null;const c=free[ri(g.random,free.length)];return {x:c.x,y:c.y};}
function body(g){const m=Math.floor(g.gridSize/2);g.snake=[{x:m,y:m},{x:m-1,y:m},{x:m-2,y:m}];g.length=g.snake.length;}
export function createGame(o={}){const g={gridSize:GRID_SIZE,snake:[],direction:'right',queue:[],food:null,score:0,length:0,speedLevel:0,intervalMs:BASE_INTERVAL_MS,status:'ready',random:typeof (o&&o.random)==='function'?o.random:Math.random};body(g);g.food=spawnFood(g);return g;}
export function queueDirection(g,dir){if(!g||!(dir in D))return 'invalid';const q=Array.isArray(g.queue)?g.queue:[];const tail=q.length?q[q.length-1]:g.direction;if(dir===tail)return 'duplicate';if(O[tail]===dir)return 'reversal';if(!Array.isArray(g.queue))g.queue=[];if(g.queue.length>=MAX_DIRECTION_QUEUE)return 'queue-full';g.queue.push(dir);return 'queued';}
export function stepGame(g,elapsed=0){const r={moved:false,ate:false,gameOver:false,consumed:null,score:g.score,scoreGained:0,length:g.length,speedLevel:g.speedLevel,intervalMs:g.intervalMs,status:g.status};if(!g||g.status!=='running')return r;if(!Number.isFinite(g.intervalMs)||g.intervalMs<=0)return r;if(elapsed+1e-6<g.intervalMs)return r;
if(Array.isArray(g.queue)&&g.queue.length){const nx=g.queue.shift();if(nx in D){g.direction=nx;r.consumed=nx;}}
const h=g.snake[0],d=D[g.direction]||D.right,nx={x:h.x+d.x,y:h.y+d.y},eat=!!(g.food&&g.food.x===nx.x&&g.food.y===nx.y),tl=g.snake[g.snake.length-1];
const self=g.snake.some((c,i)=>i!==0&&c.x===nx.x&&c.y===nx.y&&(eat||c!==tl||c.x!==tl.x||c.y!==tl.y));
if(!IN(nx,g.gridSize)||self){g.queue=[];g.status='over';r.gameOver=true;r.consumed=null;r.status='over';return r;}
g.snake.unshift(nx);if(!eat)g.snake.pop();g.length=g.snake.length;r.moved=true;
if(eat){const b=g.score;g.score+=SCORE_PER_FOOD;g.speedLevel+=1;g.intervalMs=Math.max(MIN_INTERVAL_MS,BASE_INTERVAL_MS-g.speedLevel*INTERVAL_STEP_MS);g.food=spawnFood(g);r.ate=true;r.scoreGained=g.score-b;}
r.score=g.score;r.length=g.length;r.speedLevel=g.speedLevel;r.intervalMs=g.intervalMs;r.status=g.status;return r;}
export function togglePause(g){if(!g)return 'ready';if(g.status==='running')g.status='paused';else if(g.status==='paused')g.status='running';g.queue=[];return g.status;}
export function resetGame(g){if(!g)return null;body(g);g.direction='right';g.queue=[];g.score=0;g.speedLevel=0;g.intervalMs=BASE_INTERVAL_MS;g.status='ready';g.food=spawnFood(g);return snap(g);}
const snap=(g)=>({gridSize:g.gridSize,snake:clone(g.snake),direction:g.direction,queue:Array.isArray(g.queue)?g.queue.slice():[],food:g.food?{x:g.food.x,y:g.food.y}:null,score:g.score,length:g.length,speedLevel:g.speedLevel,intervalMs:g.intervalMs,status:g.status});
export function getSnapshot(g){return g?snap(g):null;}
