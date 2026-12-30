export const GRID_SIZE=20,BASE_INTERVAL_MS=160,INTERVAL_STEP_MS=10,MIN_INTERVAL_MS=70,SCORE_PER_FOOD=10,MAX_DIRECTION_QUEUE=2;
const DIRS={up:{x:0,y:-1},down:{x:0,y:1},left:{x:-1,y:0},right:{x:1,y:0}};
const OPP={up:"down",down:"up",left:"right",right:"left"};
const key=(x,y)=>x+","+y;
const copySnake=s=>s.map(p=>({x:p.x,y:p.y}));
const isDir=d=>typeof d==="string"&&Object.prototype.hasOwnProperty.call(DIRS,d);
function freeCells(snake){const used=new Set(snake.map(p=>key(p.x,p.y)));const out=[];for(let y=0;y<GRID_SIZE;y++)for(let x=0;x<GRID_SIZE;x++)if(!used.has(key(x,y)))out.push({x,y});return out;}
function spawnFood(game){const cells=freeCells(game.snake);if(!cells.length)return null;let r=game.random();if(typeof r!=="number"||!Number.isFinite(r)||r<0)r=0;const i=Math.min(cells.length-1,Math.floor(r*cells.length));return {x:cells[i].x,y:cells[i].y};}
function createGame(options={}){const o=options&&typeof options==="object"?options:{};const g={gridSize:GRID_SIZE,snake:[{x:10,y:10},{x:9,y:10},{x:8,y:10}],direction:"right",queue:[],food:null,score:0,length:3,speedLevel:1,intervalMs:BASE_INTERVAL_MS,status:"ready",random:typeof o.random==="function"?o.random:Math.random};g.food=spawnFood(g);return g;}
function queueDirection(game,dir){if(!game||typeof game!=="object")return "ignored";if(!isDir(dir))return "invalid";if(game.status!=="running")return "ignored";const q=Array.isArray(game.queue)?game.queue:(game.queue=[]);const ref=q.length?q[q.length-1]:game.direction;if(dir===ref)return "duplicate";if(OPP[ref]===dir)return "reversal";if(q.length>=MAX_DIRECTION_QUEUE)return "queue-full";q.push(dir);return "queued";}
function stepGame(game,dt=Infinity){const none={moved:false,gameOver:false};if(!game||game.status!=="running")return none;const d=typeof dt==="number"?dt:Infinity;if(!(d>=game.intervalMs))return none;const q=Array.isArray(game.queue)?game.queue:[];if(q.length){const next=q.shift();if(isDir(next))game.direction=next;}
const head=game.snake[0],v=DIRS[game.direction]||DIRS.right,nx=head.x+v.x,ny=head.y+v.y;
if(nx<0||ny<0||nx>=GRID_SIZE||ny>=GRID_SIZE){game.status="over";game.queue=[];return {moved:false,gameOver:true};}
const ate=!!game.food&&game.food.x===nx&&game.food.y===ny;
const body=ate?game.snake:game.snake.slice(0,-1);
if(body.some(p=>p.x===nx&&p.y===ny)){game.status="over";game.queue=[];return {moved:false,gameOver:true};}
game.snake.unshift({x:nx,y:ny});
if(ate){game.score+=SCORE_PER_FOOD;game.length=game.snake.length;game.speedLevel+=1;game.intervalMs=Math.max(MIN_INTERVAL_MS,game.intervalMs-INTERVAL_STEP_MS);game.food=spawnFood(game);}else{game.snake.pop();}
game.length=game.snake.length;
return {moved:true,gameOver:false};}
function togglePause(game){if(!game||typeof game!=="object")return "ignored";if(game.status==="running"){game.status="paused";game.queue=[];return "paused";}if(game.status==="paused"){game.status="running";game.queue=[];return "running";}return "ignored";}
function resetGame(game){if(!game||typeof game!=="object")return game;const fresh=createGame({random:game.random});Object.keys(fresh).forEach(k=>{game[k]=fresh[k];});return game;}
function getSnapshot(game){const g=game||{};return {gridSize:g.gridSize,snake:copySnake(Array.isArray(g.snake)?g.snake:[]),direction:g.direction,queue:Array.isArray(g.queue)?g.queue.slice():[],food:g.food?{x:g.food.x,y:g.food.y}:null,score:g.score,length:g.length,speedLevel:g.speedLevel,intervalMs:g.intervalMs,status:g.status};}
export {createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
export default {GRID_SIZE,BASE_INTERVAL_MS,INTERVAL_STEP_MS,MIN_INTERVAL_MS,SCORE_PER_FOOD,MAX_DIRECTION_QUEUE,createGame,queueDirection,stepGame,togglePause,resetGame,getSnapshot};
